"""Bodenproben: Erfassung der Laborresultate je Parzelle und ÖLN-Kontrolle.

ÖLN-Regel (DZV Anhang 1 Ziff. 2.2 bzw. kantonale Merkblätter dazu)
-----------------------------------------------------------------
* Für den ÖLN braucht es auf den gedüngten Flächen mindestens alle 10 Jahre
  eine Bodenanalyse (Ackerbau: pH, P, K und organische Substanz/Humus; Obst und
  Beeren zusätzlich Ca und Mg) von einem anerkannten Labor.
* Keine Pflicht: Dauerweiden, extensiv genutzte Wiesen/Weiden, Streueflächen,
  Hecken und andere Flächen mit Düngeverbot.
* Eine Probe darf mehrere ähnliche, benachbarte Parzellen abdecken (max. 5 ha,
  im Obst-/Beerenbau 3 ha). Parzellen unter 1 ha können mit einer Nachbar-
  parzelle zusammengefasst werden; fehlt bei ihnen eine eigene Probe, zeigt die
  Kontrolle nur einen Hinweis.
Die Ausnahmen hier sind bewusst einfach gehalten (Nutzungsart, Intensität,
BFF-Typ) — im Zweifel gilt das Merkblatt des Kantons.

Proben und Parzellen-Historie
-----------------------------
Eine Probe hängt an der Parzellen-Version, die am Probedatum galt. Schläge und
spätere Versionen erben die Proben ihrer Vorgänger; eine Parzelle, deren
Schläge wieder zusammengeführt wurden, sieht auch die Proben dieser Schläge.
"""
import os
import uuid
from datetime import date, timedelta
from functools import wraps
from pathlib import Path

from flask import (render_template, redirect, url_for, request, flash, abort, send_from_directory)
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

import parzellen as parzellen_modul
from extensions import db
from models import (
    Bodenprobe, Parzelle, VERSORGUNGSKLASSEN, EXTRAKTIONSMETHODEN, BODENARTEN, BODEN_NAEHRSTOFFE,
)

PFLICHT_INTERVALL_JAHRE = 10
BALD_FAELLIG_TAGE = 365
KLEINE_PARZELLE_HA = 1.0
BERICHT_ENDUNGEN = {".pdf", ".jpg", ".jpeg", ".png"}

# Nutzungsarten, Intensitäten und BFF-Typen ohne Pflicht zur Bodenprobe
BEFREITE_NUTZUNGSARTEN = ("Dauergrünland", "Naturwiese", "Weide", "Hecken-, Feld- und Ufergehölze", "Streuefläche",
                          "Wald", "Übrige")   # Dauergrünland/Naturwiese/Übrige (Hof): Wunsch 17.12.2026
BEFREIT_UNTER_HA = 0.20             # Parzellen unter 20 a brauchen keine Bodenprobe (Wunsch 17.12.2026)
BEFREITE_BFF = ("extensiv genutzte Wiese", "extensive Weide", "Streuefläche",
                "Hecke, Feld- und Ufergehölz", "Uferwiese entlang von Fliessgewässern")

# Vorschlag Korrekturfaktor für die P- und K-Düngungsnorm je Versorgungsklasse
# (GRUD 2017, Ackerbau, Methoden H2O10/CO2 und AAE10). Nur Vorbelegung im
# Formular — massgebend ist der Wert auf dem Laborbericht.
KORREKTUR_VORSCHLAG = {"A": 1.4, "B": 1.2, "C": 1.0, "D": 0.6, "E": 0.0}

ZUSATZ_NAEHRSTOFFE = ("ca", "b", "mn", "cu", "zn", "fe")


def bericht_ordner():
    # OELN_UPLOAD_DIR erlaubt einen separaten Ordner (z. B. für Tests).
    basis = os.environ.get("OELN_UPLOAD_DIR") or (Path(__file__).resolve().parent / "instance" / "uploads")
    ordner = Path(basis) / "bodenproben"
    ordner.mkdir(parents=True, exist_ok=True)
    return ordner


def plus_jahre(d, jahre):
    try:
        return d.replace(year=d.year + jahre)
    except ValueError:          # 29. Februar
        return d.replace(year=d.year + jahre, day=28)


# ===================================================== Proben je Parzelle ==

def proben_fuer_parzelle(p):
    """Alle Proben, die für die Parzellen-Version ``p`` gelten (eigene, von
    Vorgängern geerbte, und von wieder zusammengeführten Schlägen), neueste
    zuerst. Jede Probe kommt nur einmal vor."""
    gefunden, besucht = {}, set()

    def sammle(q, richtung):
        if q.id in besucht:
            return
        besucht.add(q.id)
        for b in q.bodenproben:
            gefunden[b.id] = b
        if richtung == "zurueck":
            for v in q.vorgaenger:
                sammle(v, "zurueck")

    sammle(p, "zurueck")
    # Schläge, die wieder in p zusammengeführt wurden
    for s in p.nachfolger:
        if s.entstehung == "Teilung" and s.gueltig_bis is not None and p.gueltig_am(
                s.gueltig_bis + timedelta(days=1)):
            for b in s.bodenproben:
                gefunden[b.id] = b
    return sorted(gefunden.values(), key=lambda b: (b.datum, b.id), reverse=True)


def befreit_grund(p):
    import jahr as jahr_modul
    from datetime import date as _d
    if not p.aktiv:
        return "inaktiv"
    nb = jahr_modul.nicht_bewirtschaftet(p, _d.today().year)
    if nb:
        return f"nicht bewirtschaftet ({nb.grund})"
    if p.nutzungsart in BEFREITE_NUTZUNGSARTEN:
        return f"Nutzungsart {p.nutzungsart}"
    if p.intensitaet == "extensiv":
        return "extensiv genutzt"
    if p.bff in BEFREITE_BFF:
        return f"BFF {p.bff}"
    if p.flaeche_ha is not None and p.flaeche_ha < BEFREIT_UNTER_HA:
        return "kleiner als 20 a"
    return None


def oeln_status(p, heute=None):
    """Bodenproben-Status einer Parzelle für den ÖLN.

    Gibt ein dict mit status (ok | bald | abgelaufen | fehlt | hinweis |
    befreit), text, letzte (Bodenprobe oder None) und faellig (Datum)."""
    heute = heute or date.today()
    proben = proben_fuer_parzelle(p)
    letzte = proben[0] if proben else None
    grund = befreit_grund(p)
    if grund:
        return {"status": "befreit", "text": f"keine Pflicht ({grund})", "letzte": letzte, "faellig": None}
    if letzte is None:
        if (p.flaeche_ha or 0) < KLEINE_PARZELLE_HA:
            return {"status": "hinweis", "letzte": None, "faellig": None,
                    "text": "keine Probe — unter 1 ha, kann mit einer Nachbarparzelle zusammengefasst werden"}
        return {"status": "fehlt", "text": "keine Bodenprobe erfasst", "letzte": None, "faellig": None}
    faellig = plus_jahre(letzte.datum, PFLICHT_INTERVALL_JAHRE)
    if faellig < heute:
        return {"status": "abgelaufen", "letzte": letzte, "faellig": faellig,
                "text": f"älter als {PFLICHT_INTERVALL_JAHRE} Jahre (fällig seit {parzellen_modul.datum_de(faellig)})"}
    if (faellig - heute).days <= BALD_FAELLIG_TAGE:
        return {"status": "bald", "letzte": letzte, "faellig": faellig,
                "text": f"neue Probe fällig bis {parzellen_modul.datum_de(faellig)}"}
    return {"status": "ok", "letzte": letzte, "faellig": faellig,
            "text": f"gültig bis {parzellen_modul.datum_de(faellig)}"}


def oeln_kontrolle(heute=None):
    """Status aller heute gültigen Parzellen."""
    heute = heute or date.today()
    return [(p, oeln_status(p, heute)) for p in parzellen_modul.parzellen_gueltig_am(heute)]


def anzahl_probleme(heute=None):
    return sum(1 for _, s in oeln_kontrolle(heute) if s["status"] in ("fehlt", "abgelaufen"))


# ================================================================ Formular ==

def _zahl(raw, feldname, minimum=0.0, maximum=None):
    raw = (raw or "").strip().replace(",", ".").replace("'", "")
    if raw == "":
        return None
    try:
        wert = float(raw)
    except ValueError:
        raise ValueError(f"Bitte eine gültige Zahl für „{feldname}“ angeben.")
    if minimum is not None and wert < minimum:
        raise ValueError(f"„{feldname}“ darf nicht kleiner als {minimum:g} sein.")
    if maximum is not None and wert > maximum:
        raise ValueError(f"„{feldname}“ darf nicht grösser als {maximum:g} sein.")
    return wert


def _ganzzahl(raw, feldname):
    wert = _zahl(raw, feldname)
    return None if wert is None else int(round(wert))


def probe_aus_form(form):
    """Liest das Formular. Gibt (werte, parzellen, fehler) zurück."""
    werte = {k: (form.get(k) or "").strip() for k in form.keys()}
    werte["parzellen_ids"] = [x for x in form.getlist("parzellen") if x.isdigit()]
    try:
        datum = parzellen_modul._datum(form.get("datum"), "Datum der Probenahme")
        if datum > date.today():
            raise ValueError("Das Datum der Probenahme liegt in der Zukunft.")
        ids = [int(x) for x in werte["parzellen_ids"]]
        if not ids:
            raise ValueError("Bitte mindestens eine Parzelle wählen.")
        gewaehlt = []
        for pid in ids:
            p = db.session.get(Parzelle, pid)
            if p is None:
                raise ValueError("Unbekannte Parzelle gewählt.")
            fehler = parzellen_modul.pruefe_parzelle_am(p, datum)
            if fehler:
                raise ValueError(fehler)
            gewaehlt.append(p)
        daten = {
            "datum": datum,
            "labor": werte.get("labor") or None,
            "probennummer": werte.get("probennummer") or None,
            "tiefe_von_cm": _ganzzahl(form.get("tiefe_von_cm"), "Tiefe von"),
            "tiefe_bis_cm": _ganzzahl(form.get("tiefe_bis_cm"), "Tiefe bis"),
            "bodenart": werte.get("bodenart") or None,
            "ton_prozent": _zahl(form.get("ton_prozent"), "Tongehalt", 0, 100),
            "humus_prozent": _zahl(form.get("humus_prozent"), "Humus", 0, 100),
            "ph": _zahl(form.get("ph"), "pH", 0, 14),
            "kalkbedarf": werte.get("kalkbedarf") or None,
            "bemerkung": werte.get("bemerkung") or None,
        }
        if (daten["tiefe_von_cm"] is not None and daten["tiefe_bis_cm"] is not None
                and daten["tiefe_bis_cm"] <= daten["tiefe_von_cm"]):
            raise ValueError("Die Entnahmetiefe „bis“ muss grösser sein als „von“.")
        for key, label, einheit in BODEN_NAEHRSTOFFE:
            daten[f"{key}_wert"] = _zahl(form.get(f"{key}_wert"), label)
            daten[f"{key}_einheit"] = werte.get(f"{key}_einheit") or (einheit if daten[f"{key}_wert"] is not None else None)
            methode = werte.get(f"{key}_methode") or None
            if methode and methode not in EXTRAKTIONSMETHODEN:
                raise ValueError(f"Unbekannte Methode für {label}.")
            daten[f"{key}_methode"] = methode
            klasse = (werte.get(f"{key}_klasse") or "").upper() or None
            if klasse and klasse not in VERSORGUNGSKLASSEN:
                raise ValueError(f"Versorgungsklasse für {label} muss A, B, C, D oder E sein.")
            daten[f"{key}_klasse"] = klasse
        for key in ("p", "k"):
            daten[f"{key}_korrektur"] = _zahl(form.get(f"{key}_korrektur"), f"Korrekturfaktor {key.upper()}", 0, 3)
        hat_messwert = any(daten[k] is not None for k in ("ph", "humus_prozent", "p_wert", "k_wert", "mg_wert"))
        if not hat_messwert:
            raise ValueError("Bitte mindestens einen Messwert (pH, Humus, P, K oder Mg) eintragen.")
    except ValueError as e:
        return werte, None, str(e)
    werte["_daten"] = daten
    return werte, gewaehlt, None


def werte_von_probe(b):
    werte = {}
    for c in Bodenprobe.__table__.columns:
        v = getattr(b, c.name)
        werte[c.name] = "" if v is None else (v.isoformat() if isinstance(v, date) else v)
    werte["parzellen_ids"] = [str(p.id) for p in b.parzellen]
    return werte


def bericht_speichern(datei, probe):
    """Speichert einen hochgeladenen Laborbericht. Gibt eine Fehlermeldung
    oder None zurück."""
    if not datei or not datei.filename:
        return None
    endung = os.path.splitext(datei.filename)[1].lower()
    if endung not in BERICHT_ENDUNGEN:
        return "Der Laborbericht muss eine PDF-, JPG- oder PNG-Datei sein."
    name = f"{uuid.uuid4().hex}{endung}"
    datei.save(bericht_ordner() / name)
    alt = probe.bericht_datei
    probe.bericht_datei = name
    probe.bericht_name = secure_filename(datei.filename) or f"laborbericht{endung}"
    if alt:
        try:
            (bericht_ordner() / alt).unlink()
        except OSError:
            pass
    return None


# ================================================================== Routen ==

def register_bodenproben_routes(app):
    app.config.setdefault("MAX_CONTENT_LENGTH", 25 * 1024 * 1024)
    app.jinja_env.globals["VERSORGUNGSKLASSEN"] = VERSORGUNGSKLASSEN
    app.jinja_env.globals["bodenprobe_status"] = oeln_status
    app.jinja_env.globals["proben_fuer_parzelle"] = proben_fuer_parzelle
    app.jinja_env.globals["plus_jahre"] = plus_jahre

    def admin_required(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_admin:
                flash("Nur Admins dürfen das.", "error")
                return redirect(url_for("bodenproben_liste"))
            return view(*args, **kwargs)
        return wrapped

    def form_kontext(**kw):
        kw.setdefault("parzellen", parzellen_modul.sortiert(Parzelle.query.all()))
        kw.setdefault("klassen", VERSORGUNGSKLASSEN)
        kw.setdefault("methoden", EXTRAKTIONSMETHODEN)
        kw.setdefault("bodenarten", BODENARTEN)
        kw.setdefault("naehrstoffe", BODEN_NAEHRSTOFFE)
        kw.setdefault("zusatz", ZUSATZ_NAEHRSTOFFE)
        kw.setdefault("korrektur_vorschlag", KORREKTUR_VORSCHLAG)
        return kw

    @app.route("/bodenproben")
    @login_required
    def bodenproben_liste():
        heute = date.today()
        q = Bodenprobe.query
        jahr = request.args.get("jahr", type=int)
        if jahr:
            q = q.filter(Bodenprobe.datum >= date(jahr, 1, 1), Bodenprobe.datum <= date(jahr, 12, 31))
        proben = q.order_by(Bodenprobe.datum.desc(), Bodenprobe.id.desc()).all()
        pid = request.args.get("parzelle", type=int)
        if pid:
            p = db.session.get(Parzelle, pid)
            ids = {b.id for b in proben_fuer_parzelle(p)} if p else set()
            proben = [b for b in proben if b.id in ids]
        klasse = (request.args.get("klasse") or "").upper()
        if klasse in VERSORGUNGSKLASSEN:
            proben = [b for b in proben if klasse in (b.p_klasse, b.k_klasse, b.mg_klasse)]
        kontrolle = oeln_kontrolle(heute)
        nur_probleme = request.args.get("nur_probleme") == "1"
        if nur_probleme:
            kontrolle = [(p, s) for p, s in kontrolle if s["status"] in ("fehlt", "abgelaufen", "bald")]
        jahre = sorted({b.datum.year for b in Bodenprobe.query.all()}, reverse=True)
        zaehler = {}
        for _, s in oeln_kontrolle(heute):
            zaehler[s["status"]] = zaehler.get(s["status"], 0) + 1
        return render_template("bodenproben_liste.html", proben=proben, kontrolle=kontrolle,
                               zaehler=zaehler, jahre=jahre, jahr=jahr, parzelle_id=pid, klasse=klasse,
                               nur_probleme=nur_probleme, heute=heute, ansicht=request.args.get("ansicht", "proben"),
                               alle_parzellen=parzellen_modul.parzellen_gueltig_am(heute))

    @app.route("/bodenproben/neu", methods=["GET", "POST"])
    @login_required
    def bodenprobe_neu():
        if request.method == "POST":
            werte, gewaehlt, fehler = probe_aus_form(request.form)
            if not fehler:
                b = Bodenprobe(**werte["_daten"])
                b.parzellen = gewaehlt
                fehler = bericht_speichern(request.files.get("bericht"), b)
            if fehler:
                db.session.rollback()
                flash(fehler, "error")
                return render_template("bodenprobe_form.html", modus="neu", werte=werte, **form_kontext())
            db.session.add(b)
            db.session.commit()
            flash(f"Bodenprobe vom {parzellen_modul.datum_de(b.datum)} wurde gespeichert.", "success")
            return redirect(url_for("bodenprobe_detail", bid=b.id))
        werte = {"datum": "", "tiefe_von_cm": 0, "tiefe_bis_cm": 20, "parzellen_ids": []}
        pid = request.args.get("parzelle", type=int)
        p = db.session.get(Parzelle, pid) if pid else None
        if p:
            werte["parzellen_ids"] = [str(p.id)]
            if p.nutzungsart in ("Dauergrünland", "Naturwiese", "Weide"):
                werte["tiefe_bis_cm"] = 10
        return render_template("bodenprobe_form.html", modus="neu", werte=werte, **form_kontext())

    @app.route("/bodenproben/<int:bid>")
    @login_required
    def bodenprobe_detail(bid):
        b = db.session.get(Bodenprobe, bid) or abort(404)
        return render_template("bodenprobe_detail.html", b=b, naehrstoffe=BODEN_NAEHRSTOFFE)

    @app.route("/bodenproben/<int:bid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def bodenprobe_bearbeiten(bid):
        b = db.session.get(Bodenprobe, bid) or abort(404)
        if request.method == "POST":
            werte, gewaehlt, fehler = probe_aus_form(request.form)
            if not fehler:
                for k, v in werte["_daten"].items():
                    setattr(b, k, v)
                b.parzellen = gewaehlt
                if request.form.get("bericht_entfernen") == "1" and b.bericht_datei:
                    try:
                        (bericht_ordner() / b.bericht_datei).unlink()
                    except OSError:
                        pass
                    b.bericht_datei = b.bericht_name = None
                fehler = bericht_speichern(request.files.get("bericht"), b)
            if fehler:
                db.session.rollback()
                flash(fehler, "error")
                return render_template("bodenprobe_form.html", modus="bearbeiten", probe=b, werte=werte,
                                       **form_kontext())
            db.session.commit()
            flash("Bodenprobe wurde aktualisiert.", "success")
            return redirect(url_for("bodenprobe_detail", bid=b.id))
        return render_template("bodenprobe_form.html", modus="bearbeiten", probe=b,
                               werte=werte_von_probe(b), **form_kontext())

    @app.route("/bodenproben/<int:bid>/loeschen", methods=["POST"])
    @admin_required
    def bodenprobe_loeschen(bid):
        b = db.session.get(Bodenprobe, bid) or abort(404)
        if b.bericht_datei:
            try:
                (bericht_ordner() / b.bericht_datei).unlink()
            except OSError:
                pass
        db.session.delete(b)
        db.session.commit()
        flash("Bodenprobe wurde gelöscht.", "success")
        return redirect(url_for("bodenproben_liste"))

    @app.route("/bodenproben/<int:bid>/bericht")
    @login_required
    def bodenprobe_bericht(bid):
        b = db.session.get(Bodenprobe, bid) or abort(404)
        if not b.bericht_datei:
            abort(404)
        return send_from_directory(bericht_ordner(), b.bericht_datei, download_name=b.bericht_name,
                                   as_attachment=False)
