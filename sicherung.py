"""Sicherung und Wiederherstellung (Wunsch 25.12.2026).

- Jede Nacht ab 02:00 Uhr eine Sicherung nach instance/backups, war das Programm dann aus, beim nächsten Start.
- Einmal pro Woche geht die neueste Sicherung per Mail weg, sobald die Mail-Angaben eingetragen sind.
- Seite «Sicherung» (nur Admins): sofort sichern, herunterladen, hochladen, Daten wiederherstellen.
"""
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from flask import abort, flash, redirect, render_template, request, send_file, url_for
from flask_login import current_user

import backup_senden as bs
from extensions import db

NACHT_STUNDE = 2
MAIL_TAGE = 7
WARNUNG_TAGE = 2
MAX_UPLOAD_MB = 200
STATUS = bs.INSTANZ / "backup_status.json"
ARTEN = {"hand": "Von Hand", "vorher": "Vor Wiederherstellung", "hochgeladen": "Hochgeladen"}
_status_sperre = threading.Lock()


class SicherungsFehler(Exception):
    pass


def status_lesen():
    try:
        return json.loads(STATUS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def status_setzen(**werte):
    with _status_sperre:
        neu = STATUS.with_suffix(".neu")
        neu.write_text(json.dumps({**status_lesen(), **werte}), encoding="utf-8")
        os.replace(neu, STATUS)


def _zeit(wert):
    return datetime.fromisoformat(wert) if wert else None


# ------------------------------------------------------------ automatisch --

def eigene_sicherungen():
    """Ohne hochgeladene Dateien: die sagen nichts darüber, ob heute gesichert wurde."""
    return [(t, p) for t, p in bs.sicherungen() if not p.stem.endswith("-hochgeladen")]


def mail_senden(zip_pfad, zahlen, ok):
    jetzt = datetime.now().isoformat(timespec="seconds")
    try:
        bs.senden(bs.einstellungen(), zip_pfad, zahlen, ok)
    except Exception as e:                       # noqa: BLE001
        bs.log(f"FEHLER beim Senden: {e}")
        status_setzen(mail_versuch=jetzt, mail_fehler=str(e)[:300])
        return str(e)
    bs.log("Backup per Mail gesendet.")
    status_setzen(mail_versuch=jetzt, mail_gesendet=jetzt, mail_fehler=None)
    return None


def nachtlauf(jetzt=None):
    """Wird alle paar Minuten aufgerufen und tut nur etwas, wenn eine Sicherung oder Mail fällig ist."""
    jetzt = jetzt or datetime.now()
    status = status_lesen()
    heute = [p for t, p in eigene_sicherungen() if t.date() == jetzt.date() and "-" not in p.stem[len("oeln-backup-YYYYMMDD-"):]]
    if jetzt.hour >= NACHT_STUNDE and not heute:
        try:
            pfad, _zahlen, ok = bs.sicherung_erstellen()
        except Exception as e:                   # noqa: BLE001
            if status.get("fehler") != str(e)[:300]:
                bs.log(f"FEHLER beim Sichern: {e}")
            status_setzen(fehler=str(e)[:300])
            return
        bs.log(f"Sicherung erstellt: {pfad.name} ({pfad.stat().st_size / 1024:.0f} KB, Prüfung: {ok})")
        status_setzen(fehler=None)
        bs.alte_entfernen()
        heute = [pfad]
    gesendet, versuch = _zeit(status.get("mail_gesendet")), _zeit(status.get("mail_versuch"))
    faellig = gesendet is None or jetzt - gesendet >= timedelta(days=MAIL_TAGE)
    if heute and faellig and (versuch is None or jetzt - versuch >= timedelta(hours=12)) \
            and bs.mail_bereit(bs.einstellungen()):
        with tempfile.TemporaryDirectory() as tmp:
            zahlen, ok = bs.kennzahlen(_db_auspacken(heute[0], tmp))
        mail_senden(heute[0], zahlen, ok)


def _uhr():
    time.sleep(60)                               # zuerst das Programm fertig starten lassen
    while True:
        try:
            nachtlauf()
        except Exception as e:                   # noqa: BLE001
            bs.log(f"FEHLER in der automatischen Sicherung: {e}")
        time.sleep(600)


def warnung():
    """Text für alle Seiten (nur Admins), wenn die Sicherung nicht läuft."""
    if not _automatik_an():
        return None
    status, vorhanden = status_lesen(), eigene_sicherungen()
    if vorhanden and datetime.now() - vorhanden[0][0] > timedelta(days=WARNUNG_TAGE):
        return f"Die letzte Sicherung ist vom {vorhanden[0][0]:%d.%m.%Y}."
    if status.get("fehler"):
        return "Die letzte automatische Sicherung ist fehlgeschlagen."
    if status.get("mail_fehler"):
        return "Die Sicherung konnte nicht per Mail verschickt werden."
    return None


def _automatik_an():
    # nur auf der Synology; nie mit einer Test-Datenbank
    return os.environ.get("OELN_HINTER_PROXY") == "1" and not os.environ.get("OELN_DB_URI")


# ------------------------------------------------------- Wiederherstellung --

def _db_auspacken(zip_pfad, ordner):
    ziel = Path(ordner) / "betrieb.db"
    with zipfile.ZipFile(zip_pfad) as z, z.open("instance/betrieb.db") as quelle, open(ziel, "wb") as f:
        shutil.copyfileobj(quelle, f)
    return ziel


def pruefen(zip_pfad, ordner):
    """Datenbank der Sicherung auspacken und prüfen, bevor irgendetwas ersetzt wird."""
    try:
        with zipfile.ZipFile(zip_pfad) as z:
            if z.testzip():
                raise SicherungsFehler("Die ZIP-Datei ist beschädigt.")
        kopie = _db_auspacken(zip_pfad, ordner)
        zahlen, ok = bs.kennzahlen(kopie)
        con = sqlite3.connect(kopie)
        try:
            admins = con.execute("select count(*) from mitarbeiter where rolle = 'admin'").fetchone()[0]
            con.execute("select count(*) from parzelle").fetchone()
        finally:
            con.close()
    except (zipfile.BadZipFile, KeyError, sqlite3.DatabaseError, OSError) as e:
        raise SicherungsFehler("Das ist keine lesbare Sicherung dieser Software.") from e
    if ok != "ok":
        raise SicherungsFehler("Die Datenbank in dieser Sicherung ist beschädigt.")
    if not admins:
        raise SicherungsFehler("In dieser Sicherung gibt es kein Admin-Konto.")
    return kopie, zahlen


def _db_ersetzen(kopie):
    """Inhalt in die laufende Datenbank kopieren; SQLite sperrt sie so lange für alle anderen."""
    db.session.remove()
    db.engine.dispose()
    quelle, ziel = sqlite3.connect(kopie), sqlite3.connect(bs.DB, timeout=30)
    try:
        quelle.backup(ziel)
    finally:
        ziel.close()
        quelle.close()
    db.engine.dispose()


def _berichte_zurueck(zip_pfad):
    """Berichte aus der Sicherung zurückholen. Neuere Dateien, die nicht darin sind, bleiben liegen."""
    with zipfile.ZipFile(zip_pfad) as z:
        for info in z.infolist():
            teile = PurePosixPath(info.filename).parts
            if info.is_dir() or teile[:2] != ("instance", "uploads") or ".." in teile or "\\" in info.filename:
                continue
            ziel = bs.UPLOADS.joinpath(*teile[2:])
            ziel.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as quelle, open(ziel, "wb") as f:
                shutil.copyfileobj(quelle, f)


def wiederherstellen(zip_pfad, schema_nachfuehren):
    """Daten zurückholen. Vorher wird gesichert; geht etwas schief, kommt dieser Stand zurück."""
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as tmp2:
        kopie, zahlen = pruefen(zip_pfad, tmp)
        vorher, _z, _ok = bs.sicherung_erstellen("vorher")
        try:
            _db_ersetzen(kopie)
            schema_nachfuehren()                 # ältere Sicherung: fehlende Spalten ergänzen
            _berichte_zurueck(zip_pfad)
        except Exception as e:                   # noqa: BLE001
            bs.log(f"FEHLER beim Wiederherstellen von {zip_pfad.name}: {e}")
            _db_ersetzen(_db_auspacken(vorher, tmp2))
            raise SicherungsFehler("Das Wiederherstellen ist fehlgeschlagen. Deine Daten sind unverändert.") from e
    bs.log(f"Wiederhergestellt: {zip_pfad.name}, Stand davor: {vorher.name}")
    return vorher, zahlen


# ------------------------------------------------------------------- Seite --

def _datei(name):
    """Nur Namen aus der eigenen Liste zulassen."""
    for _t, pfad in bs.sicherungen():
        if pfad.name == name:
            return pfad
    abort(404)


def register_sicherung(app, admin_required, schema_nachfuehren):
    app.jinja_env.globals["sicherung_warnung"] = warnung

    @app.route("/sicherung")
    @admin_required
    def sicherung():
        zeilen = []
        for zeit, pfad in bs.sicherungen():
            art = pfad.stem.rsplit("-", 1)[-1]
            zeilen.append({"zeit": zeit, "name": pfad.name, "mb": pfad.stat().st_size / 1024 / 1024,
                           "art": ARTEN.get(art, "Automatisch")})
        cp, status = bs.einstellungen(), status_lesen()
        mail = {**{k: cp.get("smtp", k, fallback="") for k in ("server", "port", "benutzer", "absender")},
                "empfaenger": cp.get("backup", "empfaenger", fallback=""),
                "passwort_da": bool(cp.get("smtp", "passwort", fallback=""))}
        return render_template("sicherung.html", zeilen=zeilen, mail=mail, mail_bereit=bs.mail_bereit(cp),
                               gesendet=_zeit(status.get("mail_gesendet")), status=status)

    @app.route("/sicherung/jetzt", methods=["POST"])
    @admin_required
    def sicherung_jetzt():
        try:
            pfad, _zahlen, ok = bs.sicherung_erstellen("hand")
        except Exception as e:                   # noqa: BLE001
            bs.log(f"FEHLER beim Sichern: {e}")
            flash(f"Die Sicherung ist fehlgeschlagen: {e}", "error")
        else:
            bs.log(f"Sicherung erstellt: {pfad.name} ({pfad.stat().st_size / 1024:.0f} KB, Prüfung: {ok})")
            flash("Sicherung erstellt und geprüft.", "success")
        return redirect(url_for("sicherung"))

    @app.route("/sicherung/datei/<name>")
    @admin_required
    def sicherung_datei(name):
        return send_file(_datei(name), as_attachment=True, download_name=name)

    @app.route("/sicherung/hochladen", methods=["POST"])
    @admin_required
    def sicherung_hochladen():
        datei = request.files.get("datei")
        if not datei or not datei.filename:
            flash("Bitte zuerst eine Datei wählen.", "error")
            return redirect(url_for("sicherung"))
        if (request.content_length or 0) > MAX_UPLOAD_MB * 1024 * 1024:
            flash(f"Die Datei ist grösser als {MAX_UPLOAD_MB} MB.", "error")
            return redirect(url_for("sicherung"))
        bs.ZIELORDNER.mkdir(parents=True, exist_ok=True)
        ziel = bs.ZIELORDNER / f"oeln-backup-{datetime.now():%Y%m%d-%H%M%S}-hochgeladen.zip"
        teil = ziel.with_suffix(".teil")
        try:
            datei.save(teil)
            with tempfile.TemporaryDirectory() as tmp:
                _kopie, zahlen = pruefen(teil, tmp)
            os.replace(teil, ziel)
            flash("Sicherung hochgeladen und geprüft: " + ", ".join(f"{v} {k}" for k, v in zahlen.items())
                  + ". Sie steht jetzt in der Liste, ersetzt ist noch nichts.", "success")
        except SicherungsFehler as e:
            flash(str(e), "error")
        finally:
            teil.unlink(missing_ok=True)
        return redirect(url_for("sicherung"))

    @app.route("/sicherung/wiederherstellen", methods=["POST"])
    @admin_required
    def sicherung_wiederherstellen():
        pfad = _datei(request.form.get("name", ""))
        zeit = bs.zeit_von(pfad)
        try:
            vorher, zahlen = wiederherstellen(pfad, schema_nachfuehren)
        except Exception as e:                   # noqa: BLE001
            if not isinstance(e, SicherungsFehler):
                bs.log(f"FEHLER beim Wiederherstellen: {e}")
            flash(str(e), "error")
        else:
            flash(f"Daten der Sicherung vom {zeit:%d.%m.%Y %H:%M} sind zurück ("
                  + ", ".join(f"{v} {k}" for k, v in zahlen.items())
                  + f"). Der Stand davor liegt als {vorher.name} in der Liste.", "success")
        return redirect(url_for("sicherung"))

    @app.route("/sicherung/mail", methods=["POST"])
    @admin_required
    def sicherung_mail():
        cp = bs.einstellungen()
        for feld in ("server", "port", "benutzer", "absender"):
            cp.set("smtp", feld, request.form.get(feld, "").strip())
        cp.set("backup", "empfaenger", request.form.get("empfaenger", "").strip())
        if request.form.get("passwort"):
            cp.set("smtp", "passwort", request.form["passwort"])
        if not cp.get("smtp", "port").isdigit():
            cp.set("smtp", "port", "465")
        bs.einstellungen_speichern(cp)
        if not bs.mail_bereit(cp):
            flash("Gespeichert. Für den Versand fehlen noch Server, Passwort oder Empfänger.", "info")
            return redirect(url_for("sicherung"))
        try:
            pfad, zahlen, ok = bs.sicherung_erstellen("hand")
            fehler = mail_senden(pfad, zahlen, ok)
        except Exception as e:                   # noqa: BLE001
            fehler = str(e)
        if fehler:
            flash(f"Gespeichert, aber die Mail ging nicht weg: {fehler}", "error")
        else:
            flash("Gespeichert, die Sicherung ist unterwegs. Schau nach, ob die Mail mit der ZIP-Datei ankommt.", "success")
        return redirect(url_for("sicherung"))

    if _automatik_an():
        threading.Thread(target=_uhr, name="sicherung", daemon=True).start()
