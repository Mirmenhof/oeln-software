"""Importiert die Parzellen-Stammdaten aus parzellen-import.csv.

Nur Stammdaten (keine Düngungen, Aussaaten, Bodenbearbeitung). Jede Zeile wird
als aktuelle, aktive Parzelle (Erstanlage) mit „Gültig ab“ = GUELTIG_AB
angelegt. Intensität, BFF, geographische Fläche und Schlaggrenze bleiben leer
und werden in der Oberfläche ergänzt.

Gefahrlos mehrfach ausführbar: Abgleich über die Nummer. Gibt es bereits eine
aktuelle Parzelle mit derselben Nummer, wird die Zeile übersprungen (eigene
Änderungen in der Oberfläche bleiben erhalten). Mit --aktualisieren werden
Name, Fläche, Nutzungsart und Notizen bestehender Parzellen aus der CSV
überschrieben.

CSV: Semikolon-getrennt, UTF-8, Spalten nummer;name;flaeche_ha;nutzungsart;notizen

Aufruf:
    Windows:      .venv\\Scripts\\python import_parzellen.py [--aktualisieren] [datei.csv]
    macOS/Linux:  ./.venv/bin/python import_parzellen.py [--aktualisieren] [datei.csv]
"""
import csv
import sys
from datetime import date
from pathlib import Path

from app import create_app
from extensions import db
from models import Parzelle

GUELTIG_AB = date(2025, 1, 1)
STANDARD_DATEI = Path(__file__).resolve().parent / "parzellen-import.csv"


def lese_csv(pfad):
    with open(pfad, encoding="utf-8-sig", newline="") as f:
        zeilen = []
        for i, r in enumerate(csv.DictReader(f, delimiter=";"), start=2):
            nummer = (r.get("nummer") or "").strip()
            if not nummer:
                continue
            try:
                flaeche = round(float((r.get("flaeche_ha") or "").replace(",", ".").replace("'", "")), 4)
            except ValueError:
                raise SystemExit(f"Zeile {i}: ungültige Fläche „{r.get('flaeche_ha')}“")
            zeilen.append({
                "nummer": nummer, "name": (r.get("name") or "").strip() or nummer,
                "flaeche_ha": flaeche, "nutzungsart": (r.get("nutzungsart") or "").strip() or None,
                "bemerkung": (r.get("notizen") or "").strip() or None,
            })
    return zeilen


def importiere(zeilen, aktualisieren=False):
    angelegt = aktualisiert = uebersprungen = 0
    for z in zeilen:
        p = Parzelle.query.filter(Parzelle.gueltig_bis.is_(None), Parzelle.nummer == z["nummer"]).first()
        if p is not None:
            if aktualisieren:
                for k, v in z.items():
                    setattr(p, k, v)
                aktualisiert += 1
            else:
                uebersprungen += 1
            continue
        db.session.add(Parzelle(aktiv=True, entstehung="Erstanlage", gueltig_von=GUELTIG_AB, **z))
        angelegt += 1
    db.session.commit()
    return angelegt, aktualisiert, uebersprungen


def run(argv):
    aktualisieren = "--aktualisieren" in argv
    dateien = [a for a in argv if not a.startswith("--")]
    pfad = Path(dateien[0]) if dateien else STANDARD_DATEI
    app = create_app()
    with app.app_context():
        zeilen = lese_csv(pfad)
        angelegt, aktualisiert, uebersprungen = importiere(zeilen, aktualisieren)
        aktuelle = Parzelle.query.filter(Parzelle.gueltig_bis.is_(None)).all()
        print(f"CSV: {len(zeilen)} Parzellen, {sum(z['flaeche_ha'] for z in zeilen):.2f} ha")
        print(f"Fertig: {angelegt} angelegt, {aktualisiert} aktualisiert, {uebersprungen} bereits vorhanden übersprungen.")
        print(f"Aktuelle Parzellen in der Datenbank: {len(aktuelle)}, "
              f"{sum(p.flaeche_ha for p in aktuelle):.2f} ha bewirtschaftete Fläche.")


if __name__ == "__main__":
    run(sys.argv[1:])
