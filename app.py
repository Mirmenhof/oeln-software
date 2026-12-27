"""Betriebssoftware – Kernstruktur (Mitarbeiter-Login, Kulturen, Parzellen).

Lauffähiger Prototyp für den lokalen Test. Siehe README.md für Start und
für den geplanten Ausbau (Arbeitsvorgänge, Düngemittel, Pflanzenschutzmittel
inkl. BLW-Abgleich, Maschinen).
"""
import os
import secrets
from datetime import date
from functools import wraps
from pathlib import Path

from flask import (
    Flask, render_template, redirect, url_for, request, flash, abort, session, jsonify
)
from flask_login import (
    login_user, logout_user, login_required, current_user
)
from sqlalchemy import text

import arbeitsvorgaenge
import kantonsflaechen
import jahr as jahr_modul
import blv_suche
import bodenproben
import lager
import parzellen
import passkey
import sicherheitsdatenblatt
from extensions import db, login_manager
from models import (
    Mitarbeiter, Kultur, Sorte, Parzelle, Maschine, Duengemittel, Pflanzenschutzmittel,
    PsmBehandlung, Duengung,
    ROLLEN, BEWIRTSCHAFTUNGSFORMEN, MASCHINENTYPEN,
    DUENGERTYPEN, DUENGER_EINHEITEN, LAGEREINHEITEN,
    PSM_KATEGORIEN, PSM_BEWILLIGUNGSSTATUS, PSM_ADMIN_SUCHE_URL, PSM_LAGEREINHEITEN,
)

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
INSTANCE_DIR.mkdir(exist_ok=True)
SECRET_KEY_FILE = INSTANCE_DIR / "secret_key"


def _load_or_create_secret_key() -> str:
    if SECRET_KEY_FILE.exists():
        return SECRET_KEY_FILE.read_text().strip()
    key = secrets.token_hex(32)
    SECRET_KEY_FILE.write_text(key)
    return key


# Leichtgewichtige Mini-Migration für SQLite: db.create_all() legt nur fehlende
# Tabellen an, ändert aber bestehende Tabellen nicht. Wenn ein Feld zu einem
# bestehenden Modell hinzukommt, wird die Spalte hier beim Start automatisch
# nachgerüstet — ohne dass Bestandsinstallationen manuell migriert werden müssen.
COLUMN_MIGRATIONS = [
    # (Tabelle, Spalte, SQLite-Spaltentyp)
    ("parzelle", "umriss_verschmolzen", "BOOLEAN NOT NULL DEFAULT 0"),
    ("parzelle", "umriss_manuell", "BOOLEAN NOT NULL DEFAULT 0"),
    ("kanton_flaeche", "geteilt", "BOOLEAN NOT NULL DEFAULT 0"),
    ("kanton_flaeche", "teil_von_id", "INTEGER REFERENCES kanton_flaeche(id)"),
    ("maschine", "kosten_pro_stunde", "FLOAT"),
    ("pflanzenschutzmittel", "quelle", "TEXT"),
    ("pflanzenschutzmittel", "lagereinheit", "VARCHAR(10)"),
    ("duengemittel", "inventarisieren", "BOOLEAN NOT NULL DEFAULT 1"),
    ("psm_behandlung", "sorte_id", "INTEGER REFERENCES sorte(id)"),
    ("duengung", "sorte_id", "INTEGER REFERENCES sorte(id)"),
    ("parzelle", "kultur_start", "DATE"),
    ("parzelle_kultur_jahr", "start", "DATE"),
    ("psm_behandlung", "ohne_lager", "BOOLEAN NOT NULL DEFAULT 0"),
    ("duengung", "ohne_lager", "BOOLEAN NOT NULL DEFAULT 0"),
    ("arbeitsvorgang", "zwischenkultur", "BOOLEAN NOT NULL DEFAULT 0"),
    ("parzelle_kultur_jahr", "durch", "VARCHAR(120)"),
    ("kultur", "norm_n", "FLOAT"),
    ("kultur", "norm_p2o5", "FLOAT"),
    ("kultur", "norm_k2o", "FLOAT"),
    ("kultur", "norm_mg", "FLOAT"),
    ("kultur", "norm_quelle", "VARCHAR(200)"),   # muss nach den norm_-Spalten kommen (Vorbelegung)
    ("kultur", "kulturdauer_wochen", "INTEGER"),
    ("kultur", "dauerkultur", "BOOLEAN NOT NULL DEFAULT 0"),
    ("maschine", "fuer_duengung", "BOOLEAN NOT NULL DEFAULT 0"),
    ("maschine", "fuer_psm", "BOOLEAN NOT NULL DEFAULT 0"),
    ("pflanzenschutzmittel", "aktiv", "BOOLEAN NOT NULL DEFAULT 1"),
    ("pflanzenschutzmittel", "chf_pro_einheit", "FLOAT"),
    ("plan_massnahme", "mischung", "VARCHAR(40)"),
    ("pflanzenschutzmittel", "sicherheitsdatenblatt", "TEXT"),
    ("duengemittel", "sicherheitsdatenblatt", "TEXT"),
    ("lagerbewegung", "bewirtschafter_id", "INTEGER REFERENCES bewirtschafter(id)"),
    ("inventur", "bewirtschafter_id", "INTEGER REFERENCES bewirtschafter(id)"),
    ("mitarbeiter", "bewirtschafter_id", "INTEGER REFERENCES bewirtschafter(id)"),
    ("duengemittel", "aktiv", "BOOLEAN NOT NULL DEFAULT 1"),
]

# Einmalige Vorbelegung, wenn eine Spalte neu angelegt wurde (nur dann!).
COLUMN_BACKFILL = {
    # Lagereinheit der PSM aus der Konzentrations-Einheit ableiten: Mittel mit
    # kg/ha bzw. g/ha werden in kg geführt, alle übrigen in Litern.
    ("pflanzenschutzmittel", "lagereinheit"):
        "UPDATE pflanzenschutzmittel SET lagereinheit = CASE "
        "WHEN konzentration_einheit IN ('kg/ha', 'g/ha') THEN 'kg' ELSE 'l' END",
    # Hofdünger (Gülle/Mist) werden standardmässig nicht inventarisiert.
    ("duengemittel", "inventarisieren"):
        "UPDATE duengemittel SET inventarisieren = CASE "
        "WHEN typ IN ('Gülle', 'Mist') THEN 0 ELSE 1 END",
    # Düngungsnormen der Ackerkulturen aus GRUD 2017 vorbelegen (danach in den Kulturen bearbeitbar).
    ("kultur", "norm_quelle"): __import__("duengebedarf").grud_backfill_sql(),
    # Personen dem eigenen Lager zuordnen: gleicher Name
    ("mitarbeiter", "bewirtschafter_id"):
        "UPDATE mitarbeiter SET bewirtschafter_id = (SELECT b.id FROM bewirtschafter b "
        "WHERE b.name = mitarbeiter.vorname || ' ' || mitarbeiter.nachname)",
}


def _sicherung_vor_migration(engine, fehlend):
    """Vor dem Anlegen neuer Spalten eine Kopie der Datenbank-Datei anlegen (nur echte Dateien)."""
    import sqlite3
    from datetime import datetime
    pfad = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not pfad or pfad == ":memory:" or not os.path.isfile(pfad):
        return None
    ziel = f"{pfad}.backup-{datetime.now():%Y%m%d-%H%M%S}-vor-update"
    quelle, kopie = sqlite3.connect(pfad), sqlite3.connect(ziel)
    try:
        quelle.backup(kopie)
    finally:
        kopie.close()
        quelle.close()
    print(f"Datenbank-Update ({', '.join(f'{t}.{s}' for t, s in fehlend)}): Sicherung {ziel}")
    return ziel


def _apply_column_migrations(engine):
    with engine.connect() as conn:
        fehlend = []
        for tabelle, spalte, _typ in COLUMN_MIGRATIONS:
            vorhanden = {row[1] for row in conn.execute(text(f"PRAGMA table_info({tabelle})"))}
            if vorhanden and spalte not in vorhanden:
                fehlend.append((tabelle, spalte))
    if fehlend:
        _sicherung_vor_migration(engine, fehlend)
    with engine.connect() as conn:
        for tabelle, spalte, typ in COLUMN_MIGRATIONS:
            vorhanden = {row[1] for row in conn.execute(text(f"PRAGMA table_info({tabelle})"))}
            if not vorhanden:   # Tabelle gibt es (noch) nicht -> legt create_all vollständig an
                continue
            if spalte not in vorhanden:
                conn.execute(text(f"ALTER TABLE {tabelle} ADD COLUMN {spalte} {typ}"))
                backfill = COLUMN_BACKFILL.get((tabelle, spalte))
                if callable(backfill):
                    backfill(conn)
                elif backfill:
                    conn.execute(text(backfill))
                conn.commit()


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = _load_or_create_secret_key()
    # OELN_DB_URI erlaubt eine separate Datenbank (z. B. für automatische Tests),
    # ohne die echte Betriebsdatenbank anzufassen.
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get(
        "OELN_DB_URI", f"sqlite:///{INSTANCE_DIR / 'betrieb.db'}")
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    from datetime import timedelta as _td
    app.config["REMEMBER_COOKIE_DURATION"] = _td(days=30)
    app.config["REMEMBER_COOKIE_HTTPONLY"] = True
    app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"
    # Betrieb im Internet hinter einem Reverse Proxy mit HTTPS (z. B. Synology): echte Adresse/Protokoll
    # aus den Proxy-Headern übernehmen und Cookies nur über HTTPS senden (Wunsch 14.12.2026)
    if os.environ.get("OELN_HINTER_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
        app.config["SESSION_COOKIE_SECURE"] = True
        app.config["REMEMBER_COOKIE_SECURE"] = True
        app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    db.init_app(app)
    login_manager.init_app(app)

    def schema_nachfuehren():
        parzellen.migriere_parzelle_tabelle(db.engine)
        db.create_all()
        _apply_column_migrations(db.engine)

    with app.app_context():
        schema_nachfuehren()

    register_routes(app)
    passkey.register_passkey(app)
    lager.register_lager_routes(app)
    parzellen.register_parzellen_routes(app)
    bodenproben.register_bodenproben_routes(app)
    arbeitsvorgaenge.register_arbeitsvorgaenge_routes(app)
    kantonsflaechen.register_kantonsflaechen_routes(app)
    jahr_modul.register_jahr(app)
    import einteilung
    einteilung.register_einteilung(app)
    import zeitlinie
    zeitlinie.register_zeitlinie(app)
    import bewirtschafter
    bewirtschafter.register_bewirtschafter(app)
    import mobil
    mobil.register_mobil(app)
    import eintrag_tabellen
    import datum_pruefung
    eintrag_tabellen.register(app)
    import duengebedarf
    duengebedarf.register(app)
    import auswertungen
    auswertungen.register_auswertungen(app)
    datum_pruefung.register(app)
    import planung
    planung.register_planung(app)
    import sicherung
    sicherung.register_sicherung(app, admin_required, schema_nachfuehren)
    return app


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(Mitarbeiter, int(user_id))


# ---------------------------------------------------------------- Helpers --

def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user.is_authenticated:
            return login_manager.unauthorized()
        if not current_user.is_admin:
            flash("Nur Admins haben Zugriff auf diesen Bereich.", "error")
            return redirect(url_for("dashboard"))
        return view(*args, **kwargs)
    return wrapped


def _ist_handy() -> bool:
    """Handy (nicht Tablet/PC) anhand des Browsers."""
    ua = request.headers.get("User-Agent", "")
    return "iPhone" in ua or ("Android" in ua and "Mobile" in ua) or ("Mobi" in ua and "iPad" not in ua)


def get_csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]


def csrf_protect():
    if request.method == "POST":
        token = session.get("csrf_token")
        form_token = request.form.get("csrf_token")
        if not token or not form_token or not secrets.compare_digest(token, form_token):
            abort(400, description="Sicherheitsprüfung fehlgeschlagen (CSRF). Bitte Formular neu laden.")


def lager_der_person():
    """Bewirtschafter-ID aus dem Mitarbeiter-Formular (leer = Lager des Bewirtschafters der Parzelle)."""
    from models import Bewirtschafter
    bw = db.session.get(Bewirtschafter, request.form.get("bewirtschafter_id", type=int) or 0)
    return bw.id if bw else None


def no_setup_needed_or_redirect():
    """Solange kein Konto existiert, auf die Ersteinrichtung leiten."""
    if Mitarbeiter.query.count() == 0:
        return redirect(url_for("setup"))
    return None


# ------------------------------------------------------------------ Routes --

# Schutz gegen Passwort-Raten (wichtig, sobald die Software aus dem Internet erreichbar ist):
# nach 5 Fehlversuchen pro Adresse bzw. Benutzername 15 Minuten Sperre.
_FEHLVERSUCHE = {}
LOGIN_MAX_VERSUCHE, LOGIN_SPERRE_MIN = 5, 15


def _login_schluessel(ip, name):
    return [("ip", ip or "?"), ("name", name or "?")]


def _login_gesperrt(ip, name):
    import time
    jetzt = time.time()
    rest = 0
    for k in _login_schluessel(ip, name):
        versuche = [t for t in _FEHLVERSUCHE.get(k, []) if jetzt - t < LOGIN_SPERRE_MIN * 60]
        _FEHLVERSUCHE[k] = versuche
        if len(versuche) >= LOGIN_MAX_VERSUCHE:
            rest = max(rest, LOGIN_SPERRE_MIN * 60 - (jetzt - versuche[0]))
    return int(rest // 60) + 1 if rest else 0


def _login_fehlversuch(ip, name):
    import time
    for k in _login_schluessel(ip, name):
        _FEHLVERSUCHE.setdefault(k, []).append(time.time())


def register_routes(app):

    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.jinja_env.globals["sdb_ist_pdf"] = sicherheitsdatenblatt.ist_pdf
    app.jinja_env.globals["sdb_gueltig"] = sicherheitsdatenblatt.gueltig
    app.jinja_env.globals["sdb_suche"] = sicherheitsdatenblatt.such_url

    @app.before_request
    def _global_before_request():
        # Ersteinrichtung erzwingen, solange kein Mitarbeiter existiert.
        exempt = {"setup", "static"}
        if request.endpoint not in exempt and Mitarbeiter.query.count() == 0:
            return redirect(url_for("setup"))
        if request.endpoint and request.endpoint != "static":
            csrf_error = csrf_protect()
            if csrf_error:
                return csrf_error

    # -- Ersteinrichtung ----------------------------------------------------
    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if Mitarbeiter.query.count() > 0:
            return redirect(url_for("login"))
        if request.method == "POST":
            vorname = request.form.get("vorname", "").strip()
            nachname = request.form.get("nachname", "").strip()
            benutzername = request.form.get("benutzername", "").strip().lower()
            passwort = request.form.get("passwort", "")
            passwort2 = request.form.get("passwort2", "")
            fehler = validiere_konto_eingabe(vorname, nachname, benutzername, passwort, passwort2)
            if fehler:
                flash(fehler, "error")
                return render_template("setup.html", vorname=vorname, nachname=nachname, benutzername=benutzername)
            admin = Mitarbeiter(
                vorname=vorname, nachname=nachname, benutzername=benutzername, rolle="admin"
            )
            admin.set_passwort(passwort)
            db.session.add(admin)
            db.session.commit()
            flash(f"Admin-Konto für {admin.voller_name} erstellt. Bitte anmelden.", "success")
            return redirect(url_for("login"))
        return render_template("setup.html")

    # -- Login / Logout ------------------------------------------------------
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if Mitarbeiter.query.count() == 0:
            return redirect(url_for("setup"))
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))
        if request.method == "POST":
            benutzername = request.form.get("benutzername", "").strip().lower()
            passwort = request.form.get("passwort", "")
            sperre = _login_gesperrt(request.remote_addr, benutzername)
            if sperre:
                flash(f"Zu viele Fehlversuche – bitte in {sperre} Minuten nochmals versuchen.", "error")
                return render_template("login.html"), 429
            user = Mitarbeiter.query.filter_by(benutzername=benutzername).first()
            if user is None or not user.check_passwort(passwort):
                _login_fehlversuch(request.remote_addr, benutzername)
                flash("Benutzername oder Passwort ist falsch.", "error")
            elif not user.aktiv:
                flash("Dieses Konto ist deaktiviert. Bitte an eine Admin-Person wenden.", "error")
            else:
                login_user(user, remember=request.form.get("bleiben") == "1")
                flash(f"Willkommen, {user.vorname}.", "success")
                ziel = request.args.get("next") or ""
                if ziel.startswith("/") and not ziel.startswith("//") and ziel.isprintable():
                    return redirect(ziel)
                return redirect(url_for("dashboard"))
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    @login_required
    def logout():
        logout_user()
        flash("Du wurdest abgemeldet.", "success")
        return redirect(url_for("login"))

    # -- Dashboard -------------------------------------------------------
    @app.route("/")
    @login_required
    def dashboard():
        # Wunsch (25.12.2026): auf dem Handy direkt zu «Schnell erfassen». Die Übersicht bleibt über
        # «Zur vollen Ansicht» (?ansicht=voll) erreichbar, bis man wieder «Schnell erfassen» öffnet.
        if request.args.get("ansicht") == "voll":
            session["volle_ansicht"] = True
        elif _ist_handy() and not session.get("volle_ansicht"):
            return redirect(url_for("mobil"))
        import jahr as jahr_modul
        import parzellen as parzellen_modul
        bj = jahr_modul.gewaehltes_jahr()
        # bewirtschaftete Parzellen/Schläge im gewählten Jahr (ohne Stammparzellen, die geteilt sind)
        betrieb = [p for p in parzellen_modul.parzellen_gueltig_am(jahr_modul.stichtag(bj))
                   if jahr_modul.bewirtschaftet(p, bj)]
        stats = {
            "mitarbeiter": Mitarbeiter.query.filter_by(aktiv=True).count(),
            "kulturen": Kultur.query.count(),
            "parzellen": len(betrieb),
            "flaeche_ha": sum(p.flaeche_ha or 0 for p in betrieb),
            "maschinen": Maschine.query.count(),
            "duengemittel": Duengemittel.query.count(),
            "psm": Pflanzenschutzmittel.query.count(),
            "bodenproben_probleme": bodenproben.anzahl_probleme(),
            "arbeitsvorgaenge_jahr": arbeitsvorgaenge.anzahl_im_jahr(),
            "jahr": date.today().year,
        }
        import bewirtschafter
        stats["pro_bewirtschafter"] = bewirtschafter.flaechen_pro_bewirtschafter(betrieb, bj)
        # Übersichtskarte auf der Startseite (Wunsch 17.12.2026): dieselben Flächen wie in der Parzellenliste
        karte = parzellen_modul.karten_features(betrieb, jahr=bj)
        import mobil as mobil_modul
        offene = mobil_modul.offene_eintraege()
        maschinen_neu = mobil_modul.unbekannte_maschinen()
        return render_template("dashboard.html", stats=stats, karte=karte, jahr=bj, offene=offene,
                               maschinen_neu=maschinen_neu)

    # -- Mitarbeiter (nur Admin) ---------------------------------------------
    @app.route("/mitarbeiter")
    @admin_required
    def mitarbeiter_liste():
        alle = Mitarbeiter.query.order_by(Mitarbeiter.nachname, Mitarbeiter.vorname).all()
        return render_template("mitarbeiter_liste.html", mitarbeiter=alle)

    @app.route("/mitarbeiter/neu", methods=["GET", "POST"])
    @admin_required
    def mitarbeiter_neu():
        if request.method == "POST":
            vorname = request.form.get("vorname", "").strip()
            nachname = request.form.get("nachname", "").strip()
            benutzername = request.form.get("benutzername", "").strip().lower()
            rolle = request.form.get("rolle", "mitarbeiter")
            passwort = request.form.get("passwort", "")
            passwort2 = request.form.get("passwort2", "")
            fehler = validiere_konto_eingabe(vorname, nachname, benutzername, passwort, passwort2)
            if rolle not in ROLLEN:
                fehler = fehler or "Ungültige Rolle."
            if fehler:
                flash(fehler, "error")
                return render_template("mitarbeiter_form.html", modus="neu",
                                        vorname=vorname, nachname=nachname,
                                        benutzername=benutzername, rolle=rolle, rollen=ROLLEN)
            m = Mitarbeiter(vorname=vorname, nachname=nachname, benutzername=benutzername, rolle=rolle,
                            bewirtschafter_id=lager_der_person())
            m.set_passwort(passwort)
            db.session.add(m)
            db.session.commit()
            flash(f"Mitarbeiter {m.voller_name} wurde angelegt.", "success")
            return redirect(url_for("mitarbeiter_liste"))
        return render_template("mitarbeiter_form.html", modus="neu", rollen=ROLLEN)

    @app.route("/mitarbeiter/<int:mid>/bearbeiten", methods=["GET", "POST"])
    @admin_required
    def mitarbeiter_bearbeiten(mid):
        m = db.session.get(Mitarbeiter, mid) or abort(404)
        if request.method == "POST":
            vorname = request.form.get("vorname", "").strip()
            nachname = request.form.get("nachname", "").strip()
            rolle = request.form.get("rolle", m.rolle)
            aktiv = request.form.get("aktiv") == "on"
            neues_passwort = request.form.get("passwort", "")
            neues_passwort2 = request.form.get("passwort2", "")

            if not vorname or not nachname:
                flash("Vor- und Nachname dürfen nicht leer sein.", "error")
                return render_template("mitarbeiter_form.html", modus="bearbeiten", mitarbeiter=m, rollen=ROLLEN)
            if rolle not in ROLLEN:
                flash("Ungültige Rolle.", "error")
                return render_template("mitarbeiter_form.html", modus="bearbeiten", mitarbeiter=m, rollen=ROLLEN)
            if m.id == current_user.id and (rolle != "admin" or not aktiv):
                letzte_admins = Mitarbeiter.query.filter_by(rolle="admin", aktiv=True).count()
                if letzte_admins <= 1:
                    flash("Du kannst dich nicht selbst als letzten Admin degradieren oder deaktivieren.", "error")
                    return render_template("mitarbeiter_form.html", modus="bearbeiten", mitarbeiter=m, rollen=ROLLEN)
            if neues_passwort or neues_passwort2:
                if neues_passwort != neues_passwort2:
                    flash("Die neuen Passwörter stimmen nicht überein.", "error")
                    return render_template("mitarbeiter_form.html", modus="bearbeiten", mitarbeiter=m, rollen=ROLLEN)
                if len(neues_passwort) < 8:
                    flash("Das Passwort muss mindestens 8 Zeichen lang sein.", "error")
                    return render_template("mitarbeiter_form.html", modus="bearbeiten", mitarbeiter=m, rollen=ROLLEN)
                m.set_passwort(neues_passwort)

            m.vorname = vorname
            m.nachname = nachname
            m.rolle = rolle
            m.aktiv = aktiv
            if "bewirtschafter_id" in request.form:
                m.bewirtschafter_id = lager_der_person()
            db.session.commit()
            flash(f"Mitarbeiter {m.voller_name} wurde aktualisiert.", "success")
            return redirect(url_for("mitarbeiter_liste"))
        return render_template("mitarbeiter_form.html", modus="bearbeiten", mitarbeiter=m, rollen=ROLLEN)

    @app.route("/mitarbeiter/<int:mid>/loeschen", methods=["POST"])
    @admin_required
    def mitarbeiter_loeschen(mid):
        m = db.session.get(Mitarbeiter, mid) or abort(404)
        if m.id == current_user.id:
            flash("Du kannst dein eigenes Konto nicht löschen.", "error")
            return redirect(url_for("mitarbeiter_liste"))
        if m.rolle == "admin" and Mitarbeiter.query.filter_by(rolle="admin").count() <= 1:
            flash("Der letzte Admin-Account kann nicht gelöscht werden.", "error")
            return redirect(url_for("mitarbeiter_liste"))
        db.session.delete(m)
        db.session.commit()
        flash("Mitarbeiter wurde gelöscht.", "success")
        return redirect(url_for("mitarbeiter_liste"))

    # -- Kulturen (alle angemeldeten Mitarbeiter) ----------------------------
    def _kultur_normen(form):
        """Düngungsnorm-Felder (kg/ha) aus dem Formular; leer = nicht hinterlegt."""
        aus = {}
        for feld, label in (("norm_n", "N"), ("norm_p2o5", "P₂O₅"), ("norm_k2o", "K₂O"), ("norm_mg", "Mg")):
            roh = (form.get(feld) or "").strip().replace(",", ".").replace("'", "")
            if not roh:
                aus[feld] = None
                continue
            try:
                wert = float(roh)
            except ValueError:
                raise ValueError(f"Düngungsnorm {label}: „{roh}“ ist keine Zahl.")
            if wert < 0 or wert > 2000:
                raise ValueError(f"Düngungsnorm {label}: bitte einen Wert zwischen 0 und 2000 kg/ha angeben.")
            aus[feld] = wert
        aus["norm_quelle"] = (form.get("norm_quelle") or "").strip()[:200] or None
        # Kulturdauer (Wochen) und Dauerkultur – für die Zeitlinie (Wunsch 17.12.2026)
        roh = (form.get("kulturdauer_wochen") or "").strip()
        if roh:
            try:
                wochen = int(float(roh.replace(",", ".")))
            except ValueError:
                raise ValueError(f"Kulturdauer: „{roh}“ ist keine Zahl.")
            if wochen < 1 or wochen > 260:
                raise ValueError("Kulturdauer: bitte zwischen 1 und 260 Wochen angeben.")
            aus["kulturdauer_wochen"] = wochen
        else:
            aus["kulturdauer_wochen"] = None
        aus["dauerkultur"] = form.get("dauerkultur") == "1"
        return aus

    @app.route("/kulturen")
    @login_required
    def kulturen_liste():
        alle = Kultur.query.order_by(Kultur.name).all()
        return render_template("kulturen_liste.html", kulturen=alle)

    @app.route("/kulturen/neu", methods=["GET", "POST"])
    @login_required
    def kultur_neu():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            gruppe = request.form.get("gruppe", "").strip()
            bemerkung = request.form.get("bemerkung", "").strip()
            if not name:
                flash("Bitte einen Namen für die Kultur angeben.", "error")
                return render_template("kultur_form.html", modus="neu", name=name, gruppe=gruppe, bemerkung=bemerkung)
            if Kultur.query.filter_by(name=name).first():
                flash(f"Die Kultur „{name}“ existiert bereits.", "error")
                return render_template("kultur_form.html", modus="neu", name=name, gruppe=gruppe, bemerkung=bemerkung)
            try:
                normen = _kultur_normen(request.form)
            except ValueError as e:
                flash(str(e), "error")
                return render_template("kultur_form.html", modus="neu", name=name, gruppe=gruppe, bemerkung=bemerkung)
            k = Kultur(name=name, gruppe=gruppe or None, bemerkung=bemerkung or None, **normen)
            db.session.add(k)
            db.session.commit()
            flash(f"Kultur „{k.name}“ wurde angelegt. Jetzt können Sorten erfasst werden.", "success")
            return redirect(url_for("kultur_bearbeiten", kid=k.id) + "#sorten")
        return render_template("kultur_form.html", modus="neu")

    @app.route("/kulturen/<int:kid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def kultur_bearbeiten(kid):
        k = db.session.get(Kultur, kid) or abort(404)
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            gruppe = request.form.get("gruppe", "").strip()
            bemerkung = request.form.get("bemerkung", "").strip()
            if not name:
                flash("Bitte einen Namen für die Kultur angeben.", "error")
                return render_template("kultur_form.html", modus="bearbeiten", kultur=k)
            duplikat = Kultur.query.filter(Kultur.name == name, Kultur.id != kid).first()
            if duplikat:
                flash(f"Die Kultur „{name}“ existiert bereits.", "error")
                return render_template("kultur_form.html", modus="bearbeiten", kultur=k)
            try:
                normen = _kultur_normen(request.form)
            except ValueError as e:
                flash(str(e), "error")
                return render_template("kultur_form.html", modus="bearbeiten", kultur=k)
            k.name = name
            k.gruppe = gruppe or None
            k.bemerkung = bemerkung or None
            for feld, wert in normen.items():
                setattr(k, feld, wert)
            db.session.commit()
            flash(f"Kultur „{k.name}“ wurde aktualisiert.", "success")
            return redirect(url_for("kulturen_liste"))
        return render_template("kultur_form.html", modus="bearbeiten", kultur=k)

    @app.route("/kulturen/<int:kid>/loeschen", methods=["POST"])
    @admin_required
    def kultur_loeschen(kid):
        k = db.session.get(Kultur, kid) or abort(404)
        if k.parzellen:
            flash(f"„{k.name}“ ist noch {len(k.parzellen)} Parzelle(n) als aktuelle Kultur zugewiesen und kann nicht gelöscht werden.", "error")
            return redirect(url_for("kulturen_liste"))
        from models import ParzellenKulturJahr
        n_jahre = ParzellenKulturJahr.query.filter_by(kultur_id=k.id).count()
        if n_jahre:
            flash(f"„{k.name}“ ist bei {n_jahre} Parzelle(n) als Kultur eines Jahres gespeichert und kann nicht gelöscht werden.", "error")
            return redirect(url_for("kulturen_liste"))
        from models import KulturPlan
        n_plan = KulturPlan.query.filter_by(kultur_id=k.id).count()
        if n_plan:
            flash(f"„{k.name}“ ist in {n_plan} Planung(en) der Zeitlinie eingetragen und kann nicht gelöscht werden.", "error")
            return redirect(url_for("kulturen_liste"))
        n_einsaetze = (PsmBehandlung.query.filter_by(kultur_id=k.id).count()
                       + Duengung.query.filter_by(kultur_id=k.id).count())
        if n_einsaetze:
            flash(f"„{k.name}“ wird in {n_einsaetze} Behandlung(en)/Düngung(en) verwendet und kann nicht gelöscht werden.", "error")
            return redirect(url_for("kulturen_liste"))
        db.session.delete(k)
        db.session.commit()
        flash("Kultur wurde gelöscht.", "success")
        return redirect(url_for("kulturen_liste"))

    # -- Sorten (gehören zu einer Kultur) --------------------------------------
    def sorte_aus_form(kultur, sorte=None):
        name = request.form.get("sorte_name", "").strip()
        if not name:
            raise ValueError("Bitte einen Namen für die Sorte angeben.")
        for s in kultur.sorten:
            if s is not sorte and s.name.lower() == name.lower():
                raise ValueError(f"Die Sorte „{name}“ gibt es bei „{kultur.name}“ bereits.")
        return {"name": name, "bemerkung": request.form.get("sorte_bemerkung", "").strip() or None,
                "aktiv": request.form.get("sorte_aktiv") == "on"}

    @app.route("/kulturen/<int:kid>/sorten/neu", methods=["POST"])
    @login_required
    def sorte_neu(kid):
        k = db.session.get(Kultur, kid) or abort(404)
        try:
            werte = sorte_aus_form(k)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("kultur_bearbeiten", kid=kid) + "#sorten")
        k.sorten.append(Sorte(**werte))
        db.session.commit()
        flash(f"Sorte „{werte['name']}“ hinzugefügt.", "success")
        return redirect(url_for("kultur_bearbeiten", kid=kid) + "#sorten")

    @app.route("/sorten/<int:sid>/bearbeiten", methods=["POST"])
    @login_required
    def sorte_bearbeiten(sid):
        s = db.session.get(Sorte, sid) or abort(404)
        try:
            werte = sorte_aus_form(s.kultur, s)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("kultur_bearbeiten", kid=s.kultur_id) + "#sorten")
        for feld, wert in werte.items():
            setattr(s, feld, wert)
        db.session.commit()
        flash(f"Sorte „{s.name}“ gespeichert.", "success")
        return redirect(url_for("kultur_bearbeiten", kid=s.kultur_id) + "#sorten")

    @app.route("/sorten/<int:sid>/loeschen", methods=["POST"])
    @login_required
    def sorte_loeschen(sid):
        s = db.session.get(Sorte, sid) or abort(404)
        kid = s.kultur_id
        n = PsmBehandlung.query.filter_by(sorte_id=s.id).count() + Duengung.query.filter_by(sorte_id=s.id).count()
        if n:
            flash(f"Die Sorte „{s.name}“ wird in {n} Behandlung(en)/Düngung(en) verwendet — "
                  "stattdessen auf „inaktiv“ setzen.", "error")
            return redirect(url_for("kultur_bearbeiten", kid=kid) + "#sorten")
        db.session.delete(s)
        db.session.commit()
        flash("Sorte gelöscht.", "success")
        return redirect(url_for("kultur_bearbeiten", kid=kid) + "#sorten")

    # -- Parzellen: siehe parzellen.py (inkl. Karte, Teilen/Zusammenlegen) ----

    # -- Maschinen (alle angemeldeten Mitarbeiter) ---------------------------
    @app.route("/maschinen")
    @login_required
    def maschinen_liste():
        alle = Maschine.query.order_by(Maschine.name).all()
        return render_template("maschinen_liste.html", maschinen=alle)

    @app.route("/maschinen/neu", methods=["GET", "POST"])
    @login_required
    def maschine_neu():
        if request.method == "POST":
            werte, fehler = maschine_aus_form()
            if fehler:
                flash(fehler, "error")
                return render_template("maschine_form.html", modus="neu", typen=MASCHINENTYPEN, werte=werte)
            m = Maschine(**werte)
            db.session.add(m)
            db.session.commit()
            flash(f"Maschine „{m.name}“ wurde angelegt.", "success")
            return redirect(url_for("maschinen_liste"))
        return render_template("maschine_form.html", modus="neu", typen=MASCHINENTYPEN,
                               werte={"name": request.args.get("name", "")})

    @app.route("/maschinen/<int:mid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def maschine_bearbeiten(mid):
        m = db.session.get(Maschine, mid) or abort(404)
        if request.method == "POST":
            werte, fehler = maschine_aus_form(aktuelle_id=mid)
            if fehler:
                flash(fehler, "error")
                return render_template("maschine_form.html", modus="bearbeiten", maschine=m, typen=MASCHINENTYPEN, werte=werte)
            for feld, wert in werte.items():
                setattr(m, feld, wert)
            db.session.commit()
            flash(f"Maschine „{m.name}“ wurde aktualisiert.", "success")
            return redirect(url_for("maschinen_liste"))
        werte = {"name": m.name, "typ": m.typ, "kosten_pro_stunde": m.kosten_pro_stunde, "bemerkung": m.bemerkung,
                 "fuer_duengung": m.fuer_duengung, "fuer_psm": m.fuer_psm}
        return render_template("maschine_form.html", modus="bearbeiten", maschine=m, typen=MASCHINENTYPEN, werte=werte)

    @app.route("/maschinen/<int:mid>/loeschen", methods=["POST"])
    @admin_required
    def maschine_loeschen(mid):
        m = db.session.get(Maschine, mid) or abort(404)
        db.session.delete(m)
        db.session.commit()
        flash("Maschine wurde gelöscht.", "success")
        return redirect(url_for("maschinen_liste"))

    # -- Düngemittel (alle angemeldeten Mitarbeiter) -------------------------
    @app.route("/duengemittel")
    @login_required
    def duengemittel_liste():
        alle = Duengemittel.query.order_by(Duengemittel.aktiv.desc(), Duengemittel.name).all()
        return render_template("duengemittel_liste.html", duengemittel=alle,
                                bestaende=lager.aktuelle_bestaende("duenger"))

    @app.route("/duengemittel/neu", methods=["GET", "POST"])
    @login_required
    def duengemittel_neu():
        if request.method == "POST":
            werte, fehler = duengemittel_aus_form()
            if fehler:
                flash(fehler, "error")
                return render_template("duengemittel_form.html", modus="neu",
                                        typen=DUENGERTYPEN, einheiten=DUENGER_EINHEITEN,
                                        lagereinheiten=LAGEREINHEITEN, werte=werte)
            d = Duengemittel(**werte)
            db.session.add(d)
            db.session.commit()
            flash(f"Dünger „{d.name}“ wurde angelegt.", "success")
            return redirect(url_for("duengemittel_liste"))
        return render_template("duengemittel_form.html", modus="neu",
                                typen=DUENGERTYPEN, einheiten=DUENGER_EINHEITEN,
                                lagereinheiten=LAGEREINHEITEN, werte={"name": request.args.get("name", "")})

    @app.route("/duengemittel/<int:did>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def duengemittel_bearbeiten(did):
        d = db.session.get(Duengemittel, did) or abort(404)
        if request.method == "POST":
            werte, fehler = duengemittel_aus_form(aktuelle_id=did)
            if fehler:
                flash(fehler, "error")
                return render_template("duengemittel_form.html", modus="bearbeiten", duengemittel=d,
                                        typen=DUENGERTYPEN, einheiten=DUENGER_EINHEITEN,
                                        lagereinheiten=LAGEREINHEITEN, werte=werte)
            for feld, wert in werte.items():
                setattr(d, feld, wert)
            db.session.commit()
            flash(f"Dünger „{d.name}“ wurde aktualisiert.", "success")
            return redirect(url_for("duengemittel_liste"))
        werte = {spalte.name: getattr(d, spalte.name) for spalte in Duengemittel.__table__.columns}
        return render_template("duengemittel_form.html", modus="bearbeiten", duengemittel=d,
                                typen=DUENGERTYPEN, einheiten=DUENGER_EINHEITEN,
                                lagereinheiten=LAGEREINHEITEN, werte=werte)

    @app.route("/duengemittel/<int:did>/aktiv", methods=["POST"])
    @login_required
    def duengemittel_aktiv(did):
        d = db.session.get(Duengemittel, did) or abort(404)
        d.aktiv = not d.aktiv
        db.session.commit()
        flash(f"„{d.name}“ ist jetzt {'wieder aktiv' if d.aktiv else 'inaktiv und erscheint nicht mehr in der Auswahl'}.",
              "success")
        return redirect(url_for("duengemittel_liste"))

    @app.route("/duengemittel/<int:did>/loeschen", methods=["POST"])
    @admin_required
    def duengemittel_loeschen(did):
        d = db.session.get(Duengemittel, did) or abort(404)
        if lager.artikel_in_verwendung("duenger", d.id):
            flash(f"„{d.name}“ hat Lagerbuchungen oder Düngungen und kann nicht gelöscht werden. "
                  "Bitte stattdessen inaktiv setzen.", "error")
            return redirect(url_for("duengemittel_liste"))
        db.session.delete(d)
        db.session.commit()
        flash("Dünger wurde gelöscht.", "success")
        return redirect(url_for("duengemittel_liste"))

    # -- Pflanzenschutzmittel (alle angemeldeten Mitarbeiter) ----------------
    # Hinweis zum Bewilligungsstatus: Es gibt keine offizielle, live
    # abfragbare Schnittstelle des BLV/psm.admin.ch (siehe README). Der
    # Status wird deshalb manuell gepflegt, nachdem auf psm.admin.ch geprüft
    # wurde — dafür gibt es unten einen direkten Link zur Produktsuche.
    # -- Live-Namensvorschlag beim Anlegen: fragt bei jeder Eingabe direkt
    # das öffentliche BLV-Register ab (keine Zwischenspeicherung, siehe
    # blv_suche.py) und liefert beim Auswählen eines Treffers die dort
    # gefundenen Werte zum Vorausfüllen des Formulars. Ablaufdatum/Status
    # bleiben bewusst aussen vor (siehe README).
    @app.route("/pflanzenschutzmittel/api/blv-suche")
    @login_required
    def psm_blv_suche():
        suchtext = request.args.get("q", "").strip()
        if len(suchtext) < 2:
            return jsonify({"ergebnisse": [], "fehler": None})
        try:
            treffer = blv_suche.suche_produkte(suchtext)
        except blv_suche.BlvFehler as e:
            return jsonify({"ergebnisse": [], "fehler": str(e)})
        return jsonify({"ergebnisse": treffer, "fehler": None})

    @app.route("/pflanzenschutzmittel/api/blv-detail")
    @login_required
    def psm_blv_detail():
        pfad = request.args.get("pfad", "")
        try:
            daten = blv_suche.hole_produktdetails(pfad)
        except blv_suche.BlvFehler as e:
            return jsonify({"daten": None, "fehler": str(e)}), 200
        return jsonify({"daten": daten, "fehler": None})

    @app.route("/pflanzenschutzmittel/api/blv-bewilligung")
    @login_required
    def psm_blv_bewilligung():
        try:
            return jsonify({"daten": blv_suche.hole_bewilligung(request.args.get("nummer", "")), "fehler": None})
        except blv_suche.BlvFehler as e:
            return jsonify({"daten": None, "fehler": str(e)})

    @app.route("/pflanzenschutzmittel")
    @login_required
    def psm_liste():
        alle = Pflanzenschutzmittel.query.order_by(Pflanzenschutzmittel.aktiv.desc(), Pflanzenschutzmittel.name).all()
        return render_template("psm_liste.html", psm=alle, heute=date.today(),
                                psm_admin_url=PSM_ADMIN_SUCHE_URL,
                                bestaende=lager.aktuelle_bestaende("psm"))

    @app.route("/pflanzenschutzmittel/neu", methods=["GET", "POST"])
    @login_required
    def psm_neu():
        if request.method == "POST":
            werte, fehler = psm_aus_form()
            if fehler:
                flash(fehler, "error")
                return render_template("psm_form.html", modus="neu", kategorien=PSM_KATEGORIEN,
                                        status_optionen=PSM_BEWILLIGUNGSSTATUS, lagereinheiten=PSM_LAGEREINHEITEN,
                                        psm_admin_url=PSM_ADMIN_SUCHE_URL, werte=werte)
            p = Pflanzenschutzmittel(**werte)
            db.session.add(p)
            db.session.commit()
            __import__("zulassung_kulturen").nachladen(p.zulassungsnummer)
            flash(f"Pflanzenschutzmittel „{p.name}“ wurde angelegt.", "success")
            return redirect(url_for("psm_liste"))
        return render_template("psm_form.html", modus="neu", kategorien=PSM_KATEGORIEN,
                                status_optionen=PSM_BEWILLIGUNGSSTATUS, lagereinheiten=PSM_LAGEREINHEITEN,
                                psm_admin_url=PSM_ADMIN_SUCHE_URL, werte={"name": request.args.get("name", "")})

    @app.route("/pflanzenschutzmittel/<int:pid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def psm_bearbeiten(pid):
        p = db.session.get(Pflanzenschutzmittel, pid) or abort(404)
        if request.method == "POST":
            werte, fehler = psm_aus_form(aktuelle_id=pid)
            if fehler:
                flash(fehler, "error")
                return render_template("psm_form.html", modus="bearbeiten", psm=p, kategorien=PSM_KATEGORIEN,
                                        status_optionen=PSM_BEWILLIGUNGSSTATUS, lagereinheiten=PSM_LAGEREINHEITEN,
                                        psm_admin_url=PSM_ADMIN_SUCHE_URL, werte=werte)
            for feld, wert in werte.items():
                setattr(p, feld, wert)
            db.session.commit()
            __import__("zulassung_kulturen").nachladen(p.zulassungsnummer)
            flash(f"Pflanzenschutzmittel „{p.name}“ wurde aktualisiert.", "success")
            return redirect(url_for("psm_liste"))
        werte = {spalte.name: getattr(p, spalte.name) for spalte in Pflanzenschutzmittel.__table__.columns}
        return render_template("psm_form.html", modus="bearbeiten", psm=p, kategorien=PSM_KATEGORIEN,
                                status_optionen=PSM_BEWILLIGUNGSSTATUS, lagereinheiten=PSM_LAGEREINHEITEN,
                                psm_admin_url=PSM_ADMIN_SUCHE_URL, werte=werte)

    @app.route("/pflanzenschutzmittel/<int:pid>/aktiv", methods=["POST"])
    @login_required
    def psm_aktiv(pid):
        p = db.session.get(Pflanzenschutzmittel, pid) or abort(404)
        p.aktiv = not p.aktiv
        db.session.commit()
        flash(f"„{p.name}“ ist jetzt {'wieder aktiv' if p.aktiv else 'inaktiv und erscheint nicht mehr in der Auswahl'}.",
              "success")
        return redirect(url_for("psm_liste"))

    @app.route("/pflanzenschutzmittel/<int:pid>/loeschen", methods=["POST"])
    @admin_required
    def psm_loeschen(pid):
        p = db.session.get(Pflanzenschutzmittel, pid) or abort(404)
        if lager.artikel_in_verwendung("psm", p.id):
            flash(f"„{p.name}“ hat Lagerbuchungen, Behandlungen oder Planungen und kann nicht gelöscht werden. "
                  "Bitte stattdessen inaktiv setzen.", "error")
            return redirect(url_for("psm_liste"))
        db.session.delete(p)
        db.session.commit()
        flash("Pflanzenschutzmittel wurde gelöscht.", "success")
        return redirect(url_for("psm_liste"))


# ------------------------------------------------------------- Validation --

def validiere_konto_eingabe(vorname, nachname, benutzername, passwort, passwort2):
    if not vorname or not nachname:
        return "Vor- und Nachname dürfen nicht leer sein."
    if not benutzername or len(benutzername) < 3:
        return "Der Benutzername muss mindestens 3 Zeichen lang sein."
    if not benutzername.replace(".", "").replace("_", "").replace("-", "").isalnum():
        return "Der Benutzername darf nur Buchstaben, Zahlen, Punkt, Bindestrich oder Unterstrich enthalten."
    if Mitarbeiter.query.filter_by(benutzername=benutzername).first():
        return f"Der Benutzername „{benutzername}“ ist bereits vergeben."
    if len(passwort) < 8:
        return "Das Passwort muss mindestens 8 Zeichen lang sein."
    if passwort != passwort2:
        return "Die Passwörter stimmen nicht überein."
    return None


def maschine_aus_form(aktuelle_id=None):
    name = request.form.get("name", "").strip()
    typ = request.form.get("typ", "").strip() or None
    kosten_raw = request.form.get("kosten_pro_stunde", "").strip().replace(",", ".")
    bemerkung = request.form.get("bemerkung", "").strip() or None

    werte = {"name": name, "typ": typ, "kosten_pro_stunde": kosten_raw, "bemerkung": bemerkung,
             "fuer_duengung": request.form.get("fuer_duengung") == "1",
             "fuer_psm": request.form.get("fuer_psm") == "1"}

    if not name:
        return werte, "Bitte eine Bezeichnung für die Maschine angeben."
    duplikat_query = Maschine.query.filter_by(name=name)
    if aktuelle_id:
        duplikat_query = duplikat_query.filter(Maschine.id != aktuelle_id)
    if duplikat_query.first():
        return werte, f"Die Maschine „{name}“ existiert bereits."
    if typ and typ not in MASCHINENTYPEN:
        return werte, "Ungültiger Maschinentyp."

    kosten_pro_stunde = None
    if kosten_raw:
        try:
            kosten_pro_stunde = float(kosten_raw)
            if kosten_pro_stunde < 0:
                raise ValueError
        except ValueError:
            return werte, "Bitte einen gültigen Betrag (≥ 0) für die Kosten pro Stunde angeben."

    werte["kosten_pro_stunde"] = kosten_pro_stunde
    return werte, None


DUENGER_NAEHRSTOFF_FELDER = [
    "nges", "p2o5", "k2o", "mg", "ca",
    "schwefel_s", "mangan_mn", "bor_b", "selen_se", "kupfer_cu", "eisen_fe", "zink_zn", "natrium_na",
]


def duengemittel_aus_form(aktuelle_id=None):
    name = request.form.get("name", "").strip()
    typ = request.form.get("typ", "Mineralisch").strip()
    einheit = request.form.get("einheit", "%").strip()
    lagereinheit = request.form.get("lagereinheit", "").strip() or None
    dichte_raw = request.form.get("dichte", "").strip().replace(",", ".")
    chf_raw = request.form.get("chf_pro_einheit", "").strip().replace(",", ".")
    kalkwirkung_raw = request.form.get("kalkwirkung", "").strip().replace(",", ".")
    bemerkung = request.form.get("bemerkung", "").strip() or None
    quelle = request.form.get("quelle", "").strip() or None

    werte = {
        "name": name, "typ": typ, "einheit": einheit, "lagereinheit": lagereinheit,
        "bemerkung": bemerkung, "quelle": quelle,
        "sicherheitsdatenblatt": sicherheitsdatenblatt.aus_form(),
        "inventarisieren": request.form.get("inventarisieren") == "on",
    }
    for feld in DUENGER_NAEHRSTOFF_FELDER:
        werte[feld] = request.form.get(feld, "").strip().replace(",", ".")

    if not name:
        werte.update({"dichte": dichte_raw, "chf_pro_einheit": chf_raw, "kalkwirkung": kalkwirkung_raw})
        return werte, "Bitte eine Bezeichnung für den Dünger angeben."
    duplikat_query = Duengemittel.query.filter_by(name=name)
    if aktuelle_id:
        duplikat_query = duplikat_query.filter(Duengemittel.id != aktuelle_id)
    if duplikat_query.first():
        werte.update({"dichte": dichte_raw, "chf_pro_einheit": chf_raw, "kalkwirkung": kalkwirkung_raw})
        return werte, f"Der Dünger „{name}“ existiert bereits."
    if typ not in DUENGERTYPEN:
        werte.update({"dichte": dichte_raw, "chf_pro_einheit": chf_raw, "kalkwirkung": kalkwirkung_raw})
        return werte, "Ungültiger Düngertyp."
    if einheit not in DUENGER_EINHEITEN:
        werte.update({"dichte": dichte_raw, "chf_pro_einheit": chf_raw, "kalkwirkung": kalkwirkung_raw})
        return werte, "Ungültige Einheit."
    if lagereinheit and lagereinheit not in LAGEREINHEITEN:
        werte.update({"dichte": dichte_raw, "chf_pro_einheit": chf_raw, "kalkwirkung": kalkwirkung_raw})
        return werte, "Ungültige Lagereinheit."
    if not sicherheitsdatenblatt.gueltig(werte["sicherheitsdatenblatt"]):
        werte.update({"dichte": dichte_raw, "chf_pro_einheit": chf_raw, "kalkwirkung": kalkwirkung_raw})
        return werte, sicherheitsdatenblatt.FEHLER

    def als_float(raw, feldname, erlaube_leer=False):
        if raw == "":
            if erlaube_leer:
                return None
            return 0.0
        try:
            wert = float(raw)
            if wert < 0:
                raise ValueError
            return wert
        except ValueError:
            raise ValueError(f"Bitte einen gültigen, nicht-negativen Wert für „{feldname}“ angeben.")

    try:
        for feld in DUENGER_NAEHRSTOFF_FELDER:
            werte[feld] = als_float(werte[feld], feld)
        werte["dichte"] = als_float(dichte_raw, "Dichte", erlaube_leer=True)
        werte["chf_pro_einheit"] = als_float(chf_raw, "CHF pro Einheit", erlaube_leer=True) or 0.0
        werte["kalkwirkung"] = als_float(kalkwirkung_raw, "Kalkwirkung", erlaube_leer=True)
    except ValueError as e:
        werte.update({"dichte": dichte_raw, "chf_pro_einheit": chf_raw, "kalkwirkung": kalkwirkung_raw})
        return werte, str(e)

    return werte, None


PSM_TEXT_FELDER = [
    "wirkstoffe", "kulturen_indikationen",
    "abschwemmauflagen", "abdriftauflagen", "sicherheitsauflagen",
    "bemerkung", "quelle",
]
PSM_DATUM_FELDER = ["ablaufdatum_bewilligung", "bewilligung_geprueft_am"]


def psm_aus_form(aktuelle_id=None):
    name = request.form.get("name", "").strip()
    zulassungsnummer = request.form.get("zulassungsnummer", "").strip() or None
    kategorie = request.form.get("kategorie", "Unbekannt").strip()
    konzentration_einheit = request.form.get("konzentration_einheit", "").strip() or None
    bewilligung_status = request.form.get("bewilligung_status", "unbekannt").strip()
    lagereinheit = request.form.get("lagereinheit", "l").strip() or "l"

    werte = {
        "name": name, "zulassungsnummer": zulassungsnummer, "kategorie": kategorie,
        "konzentration_einheit": konzentration_einheit, "bewilligung_status": bewilligung_status,
        "lagereinheit": lagereinheit, "sicherheitsdatenblatt": sicherheitsdatenblatt.aus_form(),
    }
    for feld in PSM_TEXT_FELDER:
        werte[feld] = request.form.get(feld, "").strip() or None
    roh_zahlen = {
        "konzentration_empfohlen": request.form.get("konzentration_empfohlen", "").strip().replace(",", "."),
        "konzentration_maximal": request.form.get("konzentration_maximal", "").strip().replace(",", "."),
        "chf_pro_einheit": request.form.get("chf_pro_einheit", "").strip().replace(",", "."),
    }
    roh_daten = {feld: request.form.get(feld, "").strip() for feld in PSM_DATUM_FELDER}

    def mit_rohwerten():
        werte.update(roh_zahlen)
        werte.update(roh_daten)
        return werte

    if not name:
        return mit_rohwerten(), "Bitte eine Bezeichnung für das Pflanzenschutzmittel angeben."
    duplikat_query = Pflanzenschutzmittel.query.filter_by(name=name)
    if aktuelle_id:
        duplikat_query = duplikat_query.filter(Pflanzenschutzmittel.id != aktuelle_id)
    if duplikat_query.first():
        return mit_rohwerten(), f"Das Produkt „{name}“ existiert bereits."
    if kategorie not in PSM_KATEGORIEN:
        return mit_rohwerten(), "Ungültige Kategorie."
    if bewilligung_status not in PSM_BEWILLIGUNGSSTATUS:
        return mit_rohwerten(), "Ungültiger Bewilligungsstatus."
    if lagereinheit not in PSM_LAGEREINHEITEN:
        return mit_rohwerten(), "Ungültige Lagereinheit."
    if not sicherheitsdatenblatt.gueltig(werte["sicherheitsdatenblatt"]):
        return mit_rohwerten(), sicherheitsdatenblatt.FEHLER

    def als_float(raw, feldname):
        if raw == "":
            return None
        try:
            wert = float(raw)
            if wert < 0:
                raise ValueError
            return wert
        except ValueError:
            raise ValueError(f"Bitte einen gültigen, nicht-negativen Wert für „{feldname}“ angeben.")

    def als_datum(raw, feldname, jahre_voraus=2):
        from datum_pruefung import pruefe_jahr
        if not raw:
            return None
        try:
            d = date.fromisoformat(raw)
        except ValueError:
            raise ValueError(f"Bitte ein gültiges Datum für „{feldname}“ angeben.")
        return pruefe_jahr(d, feldname, jahre_voraus)

    try:
        werte["konzentration_empfohlen"] = als_float(roh_zahlen["konzentration_empfohlen"], "Empfohlene Konzentration")
        werte["konzentration_maximal"] = als_float(roh_zahlen["konzentration_maximal"], "Maximale Konzentration")
        werte["chf_pro_einheit"] = als_float(roh_zahlen["chf_pro_einheit"], "Preis pro Einheit")
        werte["ablaufdatum_bewilligung"] = als_datum(roh_daten["ablaufdatum_bewilligung"], "Ablaufdatum der Bewilligung", jahre_voraus=30)
        werte["bewilligung_geprueft_am"] = als_datum(roh_daten["bewilligung_geprueft_am"], "Geprüft am")
    except ValueError as e:
        return mit_rohwerten(), str(e)

    return werte, None


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    print(f"\n  ÖLN Aufzeichnungssoftware läuft auf http://127.0.0.1:{port}\n")
    host = os.environ.get("HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost"):
        # im Netzwerk erreichbar: Debug-Modus NIE (der Debugger erlaubt das Ausfuehren von Code)
        debug = False
        import mobil
        for a in mobil.lan_adressen():
            print(f"  Handy (gleiches WLAN): http://{a}:{port}/mobil\n")
    # Automatischer Neustart, wenn sich eine Programmdatei ändert (Wunsch 13.12.2026) –
    # ohne Debugger, also auch im Netzwerk unbedenklich. Abschalten mit AUTO_NEUSTART=0.
    neustart = os.environ.get("AUTO_NEUSTART", "1") == "1"
    if neustart:
        app.config["TEMPLATES_AUTO_RELOAD"] = True
        app.jinja_env.auto_reload = True
    app.run(host=host, port=port, debug=debug, use_reloader=neustart or debug,
            exclude_patterns=["*/.venv/*", "*\\.venv\\*", "*/backup*", "*\\backup*"])
