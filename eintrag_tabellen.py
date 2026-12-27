"""Tabellen für Düngungen, Pflanzenschutz (Tankmischungen) und Arbeiten – chronologisch.

Pflanzenschutz: Alle Behandlungen derselben Fläche (Parzelle/Schlag) am gleichen Datum sind
eine Behandlung („Tankmischung“) mit mehreren Mitteln. Gespeichert bleibt je Mittel ein
Eintrag (Lagerbuchung, Bearbeiten/Löschen je Mittel); gruppiert wird nur für die Anzeige
und für die Zählung „Anzahl Behandlungen“.
"""
from datetime import date

from flask import url_for

from models import Arbeitsvorgang, Duengung, Parzelle, PsmBehandlung

# Angaben, die der Import in der Bemerkung ablegt („Maschine: Feldspritze · Grund: …“)
BEMERKUNG_FELDER = ("Maschine", "Person", "Grund", "Wartefrist", "Notiz")


def bemerkung_felder(text):
    """{"Maschine": …, "Person": …, "Grund": …, "Wartefrist": …, "Notiz": …, "rest": […]}"""
    aus = {"rest": []}
    for teil in (text or "").split(" · "):
        teil = teil.strip()
        if not teil:
            continue
        schluessel, _, wert = teil.partition(":")
        if _ and schluessel.strip() in BEMERKUNG_FELDER:
            aus[schluessel.strip()] = wert.strip()
        elif not (teil.startswith("Import Parzellenblatt") or teil.startswith("Nährstoffe kg/ha")):
            aus["rest"].append(teil)
    return aus


def _person(x, felder):
    return felder.get("Person") or (x.mitarbeiter.voller_name if x.mitarbeiter else "")


def ist_blattduenger(d):
    """Blattdünger : wird mit der Pflanzenschutzspritze
    ausgebracht. Erscheint in den Tabellen in der Tankmischung UND bei den Düngungen
    (Düngungen = Übersicht, wie viel Dünger ausgebracht wurde; Wunsch 17.12.2026)."""
    dm = d.duengemittel
    return dm is not None and dm.typ == "Blattdünger"


def tankmischungen(behandlungen, neueste_zuerst=False, blattduenger=()):
    """Behandlungen je (Datum, Fläche) gruppieren. Liste von Dicts, chronologisch.
    blattduenger: Blattdünger-Düngungen, die in die Tankmischung des gleichen Tages kommen."""
    gruppen = {}
    eintraege = list(behandlungen) + list(blattduenger)
    for b in sorted(eintraege, key=lambda b: (b.datum, b.parzelle_id or 0, isinstance(b, Duengung), b.id)):
        gruppen.setdefault((b.datum, b.parzelle_id), []).append(b)
    aus = []
    for (tag, _pid), liste in gruppen.items():
        erste = liste[0]
        mittel, maschinen, personen, gruende, wartefristen, notizen = [], [], [], [], [], []
        for b in liste:
            f = bemerkung_felder(b.bemerkung)
            if isinstance(b, Duengung):
                dm = b.duengemittel
                mittel.append({"b": b, "name": dm.name if dm else "(gelöscht)", "zulassung": None, "duenger": True,
                               "dosis": b.menge_pro_ha, "menge": b.menge,
                               "einheit": (dm.lagereinheit if dm else "") or "kg",
                               "grund": f.get("Grund"), "wartefrist": None,
                               "url": url_for("duengung_bearbeiten", did=b.id)})
            else:
                einheit = (b.psm.lagereinheit if b.psm else "") or "l"
                mittel.append({"b": b, "name": b.psm.name if b.psm else "(gelöscht)",
                           "zulassung": b.psm.zulassungsnummer if b.psm else None,
                           "dosis": b.dosis_pro_ha, "menge": b.menge, "einheit": einheit,
                           "grund": f.get("Grund"), "wartefrist": f.get("Wartefrist"),
                           "url": url_for("behandlung_bearbeiten", bid=b.id)})
            for ziel, wert in ((maschinen, f.get("Maschine")), (personen, _person(b, f)),
                               (gruende, f.get("Grund")), (wartefristen, f.get("Wartefrist")),
                               (notizen, f.get("Notiz"))):
                if wert and wert not in ziel:
                    ziel.append(wert)
            for r in f["rest"]:
                if r not in notizen:
                    notizen.append(r)
        aus.append({"datum": tag, "parzelle": erste.parzelle, "kultur": erste.kultur, "sorte": erste.sorte,
                    "flaeche": erste.flaeche_ha, "mittel": mittel, "tankmischung": len(mittel) > 1,
                    "maschine": ", ".join(maschinen), "person": ", ".join(personen),
                    "grund": ", ".join(gruende), "wartefrist": ", ".join(wartefristen),
                    "notiz": " · ".join(notizen)})
    if neueste_zuerst:
        aus.reverse()
    return aus


def anzahl_behandlungen(behandlungen):
    """Anzahl Behandlungen: Tankmischung (gleiche Fläche, gleicher Tag) = eine Behandlung."""
    return len({(b.datum, b.parzelle_id) for b in behandlungen})


def _naehrstoffe_ha(d):
    import jahr as jm
    werte = {}
    for feld in ("nges", "p2o5", "k2o", "mg"):
        kg = jm._naehrstoff_kg(d, feld)
        werte[feld] = None if kg is None or not d.flaeche_ha else kg / d.flaeche_ha
    return werte


def duengung_zeilen(duengungen, neueste_zuerst=False):
    aus = []
    for d in sorted(duengungen, key=lambda d: (d.datum, d.parzelle_id or 0, d.id), reverse=neueste_zuerst):
        f = bemerkung_felder(d.bemerkung)
        aus.append({"d": d, "datum": d.datum, "parzelle": d.parzelle, "kultur": d.kultur, "sorte": d.sorte,
                    "name": d.duengemittel.name if d.duengemittel else "(gelöscht)",
                    "einheit": (d.duengemittel.lagereinheit if d.duengemittel else "") or "kg",
                    "pro_ha": d.menge_pro_ha, "menge": d.menge, "flaeche": d.flaeche_ha,
                    "naehrstoffe": _naehrstoffe_ha(d), "maschine": f.get("Maschine") or "",
                    "person": _person(d, f), "notiz": " · ".join(([f["Notiz"]] if f.get("Notiz") else []) + f["rest"]),
                    "url": url_for("duengung_bearbeiten", did=d.id)})
    return aus


def arbeiten_zeilen(vorgaenge):
    from lager import format_menge
    aus = []
    for a in sorted(vorgaenge, key=lambda a: (a.datum, a.id)):
        f = bemerkung_felder(a.bemerkung)
        menge = (f"{format_menge(a.menge)} {a.einheit or ''}".strip() if a.menge is not None
                 else (f"{format_menge(a.tiefe_cm)} cm tief" if a.tiefe_cm is not None else ""))
        aus.append({"a": a, "datum": a.datum, "art": a.art, "parzellen": list(a.parzellen), "kultur": a.kultur,
                    "sorte": a.sorte, "arbeit": a.arbeit or "", "menge": menge,
                    "maschine": a.maschine.name if a.maschine else (f.get("Maschine") or ""),
                    "person": f.get("Person") or (a.mitarbeiter.voller_name if a.mitarbeiter else ""),
                    "zwischen": bool(a.zwischenkultur), "flaeche": a.flaeche_ha,
                    "url": url_for("arbeitsvorgang_detail", aid=a.id)})
    return aus


def _pro_ha_text(wert, einheit):
    from lager import format_menge
    return f"{format_menge(wert)} {einheit}/ha" if wert is not None else ""


def alle_arbeiten(vorgaenge, duengungen, behandlungen):
    """Arbeiten inkl. Düngungen und Pflanzenschutz-Behandlungen (Tankmischung = eine Zeile),
    chronologisch – für die Übersicht „Arbeiten“ auf dem Parzellenblatt."""
    aus = arbeiten_zeilen(vorgaenge)
    # Blattdünger: in der Arbeitsliste nur einmal, als Teil der Tankmischung
    blatt = [d for d in duengungen if ist_blattduenger(d)]
    duengungen = [d for d in duengungen if not ist_blattduenger(d)]
    for d in duengung_zeilen(duengungen):
        aus.append({"datum": d["datum"], "art": "Düngung", "parzellen": [d["parzelle"]] if d["parzelle"] else [],
                    "kultur": d["kultur"], "sorte": d["sorte"], "arbeit": d["name"],
                    "menge": _pro_ha_text(d["pro_ha"], d["einheit"]),
                    "maschine": d["maschine"], "person": d["person"], "zwischen": False, "url": d["url"],
                    "flaeche": d["flaeche"]})
    for g in tankmischungen(behandlungen, blattduenger=blatt):
        aus.append({"datum": g["datum"], "art": "Pflanzenschutz",
                    "parzellen": [g["parzelle"]] if g["parzelle"] else [], "kultur": g["kultur"], "sorte": g["sorte"],
                    "arbeit": " + ".join(m["name"] for m in g["mittel"]),
                    "menge": " + ".join(t for t in (_pro_ha_text(m["dosis"], m["einheit"]) for m in g["mittel"]) if t),
                    "maschine": g["maschine"], "person": g["person"], "zwischen": False, "flaeche": g["flaeche"],
                    "url": g["mittel"][0]["url"]})
    # stabile Sortierung: am gleichen Tag bleibt die Reihenfolge Arbeiten, Düngungen, Pflanzenschutz
    return sorted(aus, key=lambda e: e["datum"])


def tabellen_fuer_parzelle(p, jahr=None):
    """Arbeiten, Düngungen und Pflanzenschutz (Tankmischungen) der Parzelle, ihrer Vorgänger und
    Schläge – chronologisch (älteste zuerst). jahr=None: alle Jahre."""
    from arbeitsvorgaenge import verwandte_versionen
    ids = [q.id for q in verwandte_versionen(p)]

    if jahr:
        import jahr as jm
        von, bis = jm.kulturjahr_zeitraum(p, jahr)       # pro Kultur, nicht Kalenderjahr

    def zeitraum(q, spalte):
        if jahr:
            q = q.filter(spalte >= von, spalte <= bis)
        return q
    vorgaenge = zeitraum(Arbeitsvorgang.query.filter(Arbeitsvorgang.parzellen.any(Parzelle.id.in_(ids))),
                         Arbeitsvorgang.datum).all()
    duengungen = zeitraum(Duengung.query.filter(Duengung.parzelle_id.in_(ids)), Duengung.datum).all()
    behandlungen = zeitraum(PsmBehandlung.query.filter(PsmBehandlung.parzelle_id.in_(ids)), PsmBehandlung.datum).all()
    blatt = [d for d in duengungen if ist_blattduenger(d)]
    return {"arbeiten": alle_arbeiten(vorgaenge, duengungen, behandlungen), "duengungen": duengung_zeilen(duengungen),
            "behandlungen": tankmischungen(behandlungen, blattduenger=blatt),
            "anzahl_mittel": len(behandlungen) + len(blatt),
            "von": von if jahr else None, "bis": bis if jahr else None}


def register(app):
    app.jinja_env.globals.update(tabellen_fuer_parzelle=tabellen_fuer_parzelle)
