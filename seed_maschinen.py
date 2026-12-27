"""Einmalig ausführen, um den Maschinenpark mit Beispielen zu befüllen. Kann gefahrlos mehrfach ausgeführt werden — bereits
vorhandene Maschinen (gleicher Name) werden übersprungen.

Aufruf:
    macOS/Linux:  ./.venv/bin/python seed_maschinen.py
    Windows:      .venv\\Scripts\\python seed_maschinen.py
"""
from app import create_app
from extensions import db
from models import Maschine

# (Name, Typ) — Typ ist None, wo in der Ursprungsliste keine Angabe stand;
# das lässt sich jederzeit über "Bearbeiten" in der Oberfläche nachtragen.
MASCHINEN = [
    ("Kreiselegge", "Anbaugerät"),
    ("Pflug", "Anbaugerät"),
    ("Kulturegge", "Anbaugerät"),
    ("Sähmaschine 2.5m", "Anbaugerät"),
    ("Düngerstreuer", "Anbaugerät"),
    ("Feldspritze", "Anbaugerät"),
    ("Hackgerät 6R", "Anbaugerät"),
    ("Mulcher", "Anbaugerät"),
    ("Walze", None),
    ("Mistzetter", None),
    ("Druckfass", None),
    ("Gebläsespritze", "Anbaugerät"),
    ("Kreiselschwader", "Anbaugerät"),
    ("Kleinballenpresse", None),
    ("Schleppschlauch", None),
    ("Einzelkornsämaschine Rüben", "Anbaugerät"),
    ("Kreiselheuer", None),
    ("Frontmähwerk mit Aufbereiter", None),
    ("Maismulchsämaschine", "Anbaugerät"),
    ("Mähbalken", "Selbstfahrer"),
    ("Sähkombination", "Anbaugerät"),
]


def run():
    app = create_app()
    with app.app_context():
        angelegt, uebersprungen = 0, 0
        for name, typ in MASCHINEN:
            if Maschine.query.filter_by(name=name).first():
                uebersprungen += 1
                continue
            db.session.add(Maschine(name=name, typ=typ))
            angelegt += 1
        db.session.commit()
        print(f"Fertig: {angelegt} Maschine(n) angelegt, {uebersprungen} bereits vorhanden übersprungen.")


if __name__ == "__main__":
    run()
