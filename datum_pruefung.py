"""Plausibilitätsprüfung für eingegebene Daten (Tippfehler wie 5202 statt 2025 abfangen).

Erlaubt sind Jahre von JAHR_MIN bis zum laufenden Jahr + JAHRE_VORAUS. Für Felder, die
weit in der Zukunft liegen dürfen (z. B. Ablauf einer PSM-Bewilligung), kann
``jahre_voraus`` grösser gewählt werden.
"""
from datetime import date

JAHR_MIN = 2000
JAHRE_VORAUS = 2


def jahr_max(jahre_voraus=JAHRE_VORAUS, heute=None):
    return (heute or date.today()).year + jahre_voraus


def pruefe_jahr(d, feldname="Datum", jahre_voraus=JAHRE_VORAUS, heute=None):
    """Gibt d zurück oder wirft ValueError, wenn das Jahr unplausibel ist. None bleibt None."""
    if d is None:
        return None
    hoechstens = jahr_max(jahre_voraus, heute)
    if not JAHR_MIN <= d.year <= hoechstens:
        raise ValueError(f"„{feldname}“: Das Jahr {d.year} ist nicht plausibel "
                         f"(erlaubt {JAHR_MIN} bis {hoechstens}). Tippfehler?")
    return d


def datum_lesen(raw, feldname="Datum", jahre_voraus=JAHRE_VORAUS):
    """ISO-Datum (JJJJ-MM-TT) lesen und Jahr prüfen. Leer -> ValueError."""
    try:
        d = date.fromisoformat((raw or "").strip())
    except ValueError:
        raise ValueError(f"Bitte ein gültiges {feldname} angeben.")
    return pruefe_jahr(d, feldname, jahre_voraus)


def register(app):
    """Für Formulare: min/max für <input type="date"> (siehe base.html / mobil.html)."""
    app.jinja_env.globals.update(DATUM_MIN=f"{JAHR_MIN}-01-01",
                                 datum_max=lambda jahre_voraus=JAHRE_VORAUS: f"{jahr_max(jahre_voraus)}-12-31")
