"""Sicherung von Daten und Programm, wöchentlich auch per Mail (Wunsch 14.12. und 25.12.2026).

Legt eine ZIP-Datei in instance/backups an: Datenbank, Berichte und das ganze Programm. Die Zeitplanung
und die Seite «Sicherung» stehen in sicherung.py; dieses Modul läuft auch einzeln:

    python backup_senden.py              (Sicherung + Mail)
    python backup_senden.py --nur-lokal  (nur Sicherung, keine Mail)

Nicht in der ZIP-Datei: der Anmeldeschlüssel (instance/secret_key) und das Mail-Passwort
(instance/backup_mail.ini). Beides wird nach einer Wiederherstellung neu angelegt bzw. eingetragen.
"""
import configparser
import os
import smtplib
import socket
import sqlite3
import ssl
import sys
import tempfile
import threading
import time
import zipfile
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

BASIS = Path(__file__).resolve().parent
INSTANZ = BASIS / "instance"
DB = INSTANZ / "betrieb.db"
UPLOADS = INSTANZ / "uploads"
ZIELORDNER = INSTANZ / "backups"
INI = INSTANZ / "backup_mail.ini"
LOG = INSTANZ / "backup.log"
MAX_ANHANG_MB = 20
SPERRE = threading.Lock()                        # nie zwei Sicherungen gleichzeitig

# gehört nicht in die Programm-Sicherung
OHNE_ORDNER = {"instance", ".venv", "venv", ".git", "__pycache__", "@eaDir", "#recycle"}
OHNE_ENDUNG = {".zip", ".pyc", ".log", ".db"}

ANLEITUNG = """ÖLN Aufzeichnungssoftware - Wiederherstellen aus dieser ZIP-Datei

A) Die Software läuft noch, nur die Daten sollen zurück
   Stammdaten > Sicherung > "Sicherung hochladen" und danach in der Liste "Wiederherstellen".

B) Die Synology wurde ersetzt oder der Ordner ist weg
   1. Auf der Synology das Paket "Container Manager" installieren.
   2. In der File Station im Ordner "docker" einen Ordner "oeln" anlegen und den ganzen Inhalt
      dieser ZIP-Datei hineinkopieren. Danach gibt es dort docker-compose.yml, app.py und
      instance/betrieb.db.
   3. Container Manager > Projekt > Erstellen: Name "oeln", Pfad /docker/oeln, die vorhandene
      docker-compose.yml verwenden, Projekt starten. Das erste Mal dauert einige Minuten.
   4. Im Browser http://ADRESSE-DER-SYNOLOGY:8050/login öffnen. Erscheint die Anmeldung, läuft
      die Software. Anmelden geht nur über die HTTPS-Adresse.
   5. Für die HTTPS-Adresse: Systemsteuerung > Anmeldeportal > Erweitert > Reverse Proxy, Ziel
      http://localhost:8050. Dazu das Zertifikat unter Sicherheit > Zertifikat.
   6. Mit dem bisherigen Benutzernamen und Passwort anmelden und unter Stammdaten > Sicherung
      das Mail-Passwort neu eintragen. Es ist aus Sicherheitsgründen nicht in dieser Datei.
"""


def log(text):
    zeile = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}"
    print(zeile, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(zeile + "\n")
    except OSError:
        pass


def einstellungen():
    cp = configparser.ConfigParser(interpolation=None)      # sonst stört ein % im Passwort
    cp.read(INI, encoding="utf-8")
    for abschnitt in ("smtp", "backup"):
        if not cp.has_section(abschnitt):
            cp.add_section(abschnitt)
    # Werte aus Umgebungsvariablen haben Vorrang (z. B. beim Hoster verschlüsselt hinterlegt)
    for abschnitt, schluessel, var in (("smtp", "server", "OELN_SMTP_SERVER"), ("smtp", "port", "OELN_SMTP_PORT"),
                                       ("smtp", "benutzer", "OELN_SMTP_BENUTZER"),
                                       ("smtp", "passwort", "OELN_SMTP_PASSWORT"),
                                       ("smtp", "absender", "OELN_SMTP_ABSENDER"),
                                       ("backup", "empfaenger", "OELN_BACKUP_EMPFAENGER")):
        if os.environ.get(var):
            cp.set(abschnitt, schluessel, os.environ[var])
    return cp


def einstellungen_speichern(cp):
    neu = INI.with_suffix(".neu")
    fd = os.open(neu, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("# Mail-Einstellungen der Sicherung, bearbeitbar unter Stammdaten > Sicherung\n")
        cp.write(f)
    os.replace(neu, INI)


def mail_bereit(cp):
    return all((cp.get(a, s, fallback="") or "").strip()
               for a, s in (("smtp", "server"), ("smtp", "passwort"), ("backup", "empfaenger")))


def kennzahlen(pfad):
    con = sqlite3.connect(pfad)
    try:
        z = {}
        for name, sql in (("Parzellen", "select count(*) from parzelle"),
                          ("Arbeitsvorgänge", "select count(*) from arbeitsvorgang"),
                          ("Düngungen", "select count(*) from duengung"),
                          ("Pflanzenschutz", "select count(*) from psm_behandlung"),
                          ("Bodenproben", "select count(*) from bodenprobe")):
            try:
                z[name] = con.execute(sql).fetchone()[0]
            except sqlite3.OperationalError:
                pass
        ok = con.execute("pragma integrity_check").fetchone()[0]
        return z, ok
    finally:
        con.close()


def programmdateien():
    for ordner, unter, dateien in os.walk(BASIS):
        unter[:] = [u for u in unter if u not in OHNE_ORDNER and not u.startswith("_backup")]
        for name in dateien:
            pfad = Path(ordner) / name
            if pfad.suffix.lower() not in OHNE_ENDUNG:
                yield pfad, pfad.relative_to(BASIS).as_posix()


def sicherung_erstellen(art=""):
    """Konsistente Kopie der Datenbank (auch während das Programm läuft), Berichte und Programm als ZIP.

    Die Datei bekommt ihren Namen erst, wenn sie fertig und geprüft ist."""
    if not DB.exists():
        raise FileNotFoundError(f"Datenbank nicht gefunden: {DB}")
    ZIELORDNER.mkdir(parents=True, exist_ok=True)
    with SPERRE, tempfile.TemporaryDirectory() as tmp:
        while True:                              # nie eine vorhandene Sicherung überschreiben
            zip_pfad = ZIELORDNER / f"oeln-backup-{datetime.now():%Y%m%d-%H%M%S}{'-' + art if art else ''}.zip"
            if not zip_pfad.exists():
                break
            time.sleep(0.5)
        kopie = Path(tmp) / "betrieb.db"
        quelle, ziel = sqlite3.connect(DB), sqlite3.connect(kopie)
        try:
            quelle.backup(ziel)
        finally:
            ziel.close()
            quelle.close()
        zahlen, ok = kennzahlen(kopie)
        if ok != "ok":
            raise RuntimeError(f"Die Datenbank ist beschädigt ({ok[:200]}). Bitte melden, nichts löschen.")
        halbfertig = zip_pfad.with_suffix(".teil")
        try:
            with zipfile.ZipFile(halbfertig, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
                z.write(kopie, "instance/betrieb.db")
                z.writestr("WIEDERHERSTELLEN.txt", ANLEITUNG)
                if UPLOADS.is_dir():
                    for f in UPLOADS.rglob("*"):
                        if f.is_file():
                            z.write(f, f"instance/uploads/{f.relative_to(UPLOADS).as_posix()}")
                for pfad, name in programmdateien():
                    if name != "WIEDERHERSTELLEN.txt":
                        z.write(pfad, name)
            with zipfile.ZipFile(halbfertig) as z:
                defekt = z.testzip()
            if defekt:
                raise RuntimeError(f"Die Sicherung ist fehlerhaft ({defekt}).")
            os.replace(halbfertig, zip_pfad)
        finally:
            halbfertig.unlink(missing_ok=True)
    return zip_pfad, zahlen, ok


def zeit_von(pfad):
    """Zeitpunkt aus dem Dateinamen, sonst None (ältere Sicherungen haben keine Sekunden)."""
    teile = pfad.stem.removeprefix("oeln-backup-").split("-")
    try:
        return datetime.strptime("".join(teile[:2])[:12], "%Y%m%d%H%M")
    except ValueError:
        return None


def sicherungen():
    """Alle Sicherungen, neueste zuerst."""
    dateien = [(zeit_von(p), p) for p in ZIELORDNER.glob("oeln-backup-*.zip")]
    return sorted(((t, p) for t, p in dateien if t), key=lambda tp: (tp[0], tp[1].name), reverse=True)


def alte_entfernen(jetzt=None):
    """Alles der letzten 14 Tage behalten, danach je Woche (8 Wochen) und je Monat (12 Monate) die neueste."""
    jetzt = jetzt or datetime.now()
    wochen, monate = set(), set()
    for zeit, pfad in sicherungen():
        alter = jetzt - zeit
        woche, monat = zeit.isocalendar()[:2], (zeit.year, zeit.month)
        behalten = (alter <= timedelta(days=14)
                    or (alter <= timedelta(weeks=8) and woche not in wochen)
                    or (alter <= timedelta(days=366) and monat not in monate))
        wochen.add(woche)
        monate.add(monat)
        if not behalten:
            try:
                pfad.unlink()
            except OSError as e:
                log(f"Alte Sicherung nicht gelöscht ({pfad.name}): {e}")


def _docker_host():
    """Adresse des Geräts, auf dem der Container läuft (Standard-Gateway), sonst None."""
    try:
        with open("/proc/net/route", encoding="ascii") as f:
            for zeile in f.read().splitlines()[1:]:
                teile = zeile.split()
                if teile[1] == "00000000" and teile[2] != "00000000":
                    return socket.inet_ntoa(bytes.fromhex(teile[2])[::-1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _verbinden(server, port, timeout):
    """Zuerst normal verbinden. Läuft der Mailserver auf der gleichen Synology, führt die öffentliche Adresse aus
    dem Container oft ins Leere: dann direkt zur Synology. Das Zertifikat wird immer gegen «server» geprüft."""
    versuche = []
    for adresse in dict.fromkeys(a for a in (server, _docker_host()) if a):
        try:
            sock = socket.create_connection((adresse, port), 10)
            sock.settimeout(timeout)
            return sock
        except OSError as e:
            versuche.append(f"{adresse}: {'keine Antwort' if isinstance(e, TimeoutError) else e}")
    raise RuntimeError(f"Der Mailserver ist auf Port {port} nicht erreichbar ({'; '.join(versuche)}). Läuft er auf der "
                       "Synology, muss ihre Firewall den Container durchlassen (Quelle 172.16.0.0/255.240.0.0).")


class _Smtp(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        return _verbinden(host, port, timeout)


class _SmtpSsl(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        return self.context.wrap_socket(_verbinden(host, port, timeout), server_hostname=host)


def senden(cp, zip_pfad, zahlen, ok):
    s = cp["smtp"]
    server, port = s.get("server", "").strip(), int(s.get("port", "") or 465)
    benutzer, passwort = s.get("benutzer", "").strip(), s.get("passwort", "")
    absender = s.get("absender", "").strip() or benutzer
    empfaenger = cp["backup"].get("empfaenger", "").strip()
    if not mail_bereit(cp):
        raise RuntimeError("Mailserver, Passwort oder Empfänger fehlen.")
    msg = EmailMessage()
    msg["Subject"] = f"ÖLN Aufzeichnungssoftware – Backup {datetime.now():%d.%m.%Y}"
    msg["From"], msg["To"] = absender, empfaenger
    gross_mb = zip_pfad.stat().st_size / 1024 / 1024
    text = [f"Automatisches Backup vom {datetime.now():%d.%m.%Y %H:%M} mit Daten und Programm.", "",
            "Inhalt der Datenbank:"] + [f"  {k}: {v}" for k, v in zahlen.items()] + [
            f"  Prüfung der Datenbank: {ok}", "",
            "Wiederherstellen: siehe WIEDERHERSTELLEN.txt in der ZIP-Datei."]
    if gross_mb > MAX_ANHANG_MB:
        text += ["", f"Die Sicherung ist {gross_mb:.1f} MB gross und darum NICHT angehängt.",
                 f"Sie liegt auf der Synology unter docker/oeln/instance/backups/{zip_pfad.name}."]
    msg.set_content("\n".join(text))
    if gross_mb <= MAX_ANHANG_MB:
        msg.add_attachment(zip_pfad.read_bytes(), maintype="application", subtype="zip", filename=zip_pfad.name)
    kontext = ssl.create_default_context()
    if port == 465:
        with _SmtpSsl(server, port, context=kontext, timeout=60) as smtp:
            smtp.login(benutzer, passwort)
            smtp.send_message(msg)
    else:
        with _Smtp(server, port, timeout=60) as smtp:
            if s.get("verschluesselung", "starttls").strip().lower() != "keine":
                smtp.starttls(context=kontext)
            if benutzer:
                smtp.login(benutzer, passwort)
            smtp.send_message(msg)
    if gross_mb > MAX_ANHANG_MB:
        raise RuntimeError(f"Die Sicherung ist mit {gross_mb:.0f} MB zu gross für eine Mail und wurde nicht angehängt.")


def main(argv):
    try:
        zip_pfad, zahlen, ok = sicherung_erstellen()
    except Exception as e:                       # noqa: BLE001
        log(f"FEHLER beim Sichern: {e}")
        return 2
    log(f"Sicherung erstellt: {zip_pfad.name} ({zip_pfad.stat().st_size / 1024:.0f} KB, Prüfung: {ok})")
    alte_entfernen()
    if "--nur-lokal" in argv:
        return 0
    try:
        senden(einstellungen(), zip_pfad, zahlen, ok)
    except Exception as e:                       # noqa: BLE001
        log(f"FEHLER beim Senden: {e}")
        return 1
    log("Backup per Mail gesendet.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
