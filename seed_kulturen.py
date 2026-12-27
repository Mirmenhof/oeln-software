"""Legt die Kulturen des Betriebs mit ihren Sorten an.

Gefahrlos mehrfach ausführbar: Kulturen werden über den Namen (ohne
Gross-/Kleinschreibung) gefunden, Sorten innerhalb ihrer Kultur ebenso.
Vorhandenes wird nicht verändert, nur Fehlendes ergänzt. Die Gruppe wird nur
bei neu angelegten Kulturen gesetzt (in der Oberfläche änderbar).

Aufruf:
    Windows:      .venv\\Scripts\\python seed_kulturen.py
    macOS/Linux:  ./.venv/bin/python seed_kulturen.py
"""
from sqlalchemy import func

from app import create_app
from extensions import db
from duengebedarf import GRUD_ACKER
from models import Kultur, Sorte

# (Kultur, Gruppe, [Sorten])
KULTUREN = [
    ("Zuckerrübe", "Hackfrüchte", ["BTS 440", "Escadia KWS", "Smart Manja"]),
    ("Winterweizen", "Getreide", ["Diavel", "Montalbano"]),
    ("Grünspargel", "Gemüse", ["Diverse", "Diverse Sorten"]),
    ("Gemüsekulturen in Gewächshäusern mit festem Fundament", "Gemüse", ["Diverse Gemüse"]),
    ("Blumenkohl", "Gemüse", ["Diverse Gemüse", "Unbenannte Sorte 37"]),
    ("Aprikose", "Obst", ["Diverse Sorten"]),
    ("Zwetschge/Pflaume", "Obst", ["Diverse Sorten"]),
    ("Pfirsich/Nektarine", "Obst", ["Diverse Sorten"]),
    ("Kirsche", "Obst", ["Diverse Sorten"]),
    ("Silomais", "Mais", ["DKC3333", "LG 30215", "LG 30222", "LG 31205"]),
    ("Wintergerste", "Getreide", ["Esprit", "Unbenannte Sorte 2"]),
    ("Naturwiese/-weide", "Futterbau", ["ohne Sorte"]),
    ("Kunstwiese intensiv", "Futterbau", ["UFA 200", "UFA Strufu"]),
    ("Gründüngungsmischungen", "Zwischenkultur", ["UFA Lepha"]),
    ("Zwischenfutter", "Futterbau", ["UFA StruFu"]),
    ("Broccoli", "Gemüse", ["Unbenannte Sorte 39"]),
    ("Winterraps", "Ölsaaten", ["V3160L", "V350OL", "VL1004"]),
]


def seed():
    k_neu = s_neu = 0
    for name, gruppe, sorten in KULTUREN:
        k = Kultur.query.filter(func.lower(Kultur.name) == name.lower()).first()
        if k is None:
            k = Kultur(name=name, gruppe=gruppe)
            norm = GRUD_ACKER.get(name)
            if norm:   # Düngungsnorm GRUD 2017 nur bei neu angelegten Kulturen
                k.norm_n, k.norm_p2o5, k.norm_k2o, k.norm_mg, k.norm_quelle = norm
            db.session.add(k)
            k_neu += 1
        vorhanden = {s.name.lower() for s in k.sorten}
        for sorte in sorten:
            if sorte.lower() not in vorhanden:
                k.sorten.append(Sorte(name=sorte, aktiv=True))
                vorhanden.add(sorte.lower())
                s_neu += 1
    db.session.commit()
    return k_neu, s_neu


def run():
    app = create_app()
    with app.app_context():
        k_neu, s_neu = seed()
        print(f"Fertig: {k_neu} Kultur(en) und {s_neu} Sorte(n) neu angelegt "
              f"(Liste: {len(KULTUREN)} Kulturen, {sum(len(s) for _, _, s in KULTUREN)} Sorten). "
              f"In der Datenbank: {Kultur.query.count()} Kulturen, {Sorte.query.count()} Sorten.")


if __name__ == "__main__":
    run()
