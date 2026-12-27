"""Sicherheitsdatenblätter: Link pro Pflanzenschutz- und Düngemittel (Wunsch 24.12.2026).

Es wird nur der Link gespeichert, nicht die Datei. Man pflegt ihn im Formular des Produkts.
"""
from urllib.parse import quote_plus, urlsplit

from flask import request

# Blätter ohne brauchbaren Link beim Hersteller liegen als PDF im Programm.
LOKAL = "/static/sicherheitsdatenblaetter/"
# Steht im Feld, wenn das Produkt kein Sicherheitsdatenblatt braucht. Die Liste zeigt dann nicht «fehlt».
KEINES = "keines"

FEHLER = "Der Link zum Sicherheitsdatenblatt muss mit http:// oder https:// beginnen (oder «keines»)."


def aus_form():
    link = request.form.get("sicherheitsdatenblatt", "").strip()
    return KEINES if link.lower() == KEINES else link or None


def gueltig(link):
    if not link or link == KEINES:
        return True
    if link.startswith(LOKAL):
        return ".." not in link and not any(z.isspace() for z in link)
    try:
        teile = urlsplit(link)
    except ValueError:
        return False
    return teile.scheme in ("http", "https") and bool(teile.netloc) and not any(z.isspace() for z in link)


def ist_pdf(link):
    """Direkt das Datenblatt (True) oder nur die Produktseite des Herstellers (False)?"""
    return ".pdf" in link.lower()


def such_url(name):
    return "https://www.google.com/search?q=" + quote_plus(f"{name} Sicherheitsdatenblatt Schweiz")
