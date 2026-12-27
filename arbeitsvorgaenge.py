"""Arbeitsvorgänge: Aussaat, Bodenbearbeitung, Ernte und Pflege.

Düngungen und Pflanzenschutz-Behandlungen haben eigene Tabellen (sie buchen
einen Lagerverbrauch, siehe lager.py) und werden hier nicht dupliziert: die
Übersicht /arbeitsvorgaenge zeigt alle sechs Arten zusammen, die Knöpfe
„Neu: Düngung“ und „Neu: Pflanzenschutz“ führen auf die bestehenden Formulare.

Wie Behandlungen und Bodenproben hängt ein Arbeitsvorgang an den Parzellen-
Versionen, die an seinem Datum gültig sind (auch Schläge). Die Parzellen-
Detailseite zeigt die Vorgänge der Parzelle, ihrer Vorgänger und ihrer Schläge.
"""
from datetime import date, timedelta

from flask import render_template, redirect, url_for, request, flash, abort
from flask_login import login_required, current_user

import parzellen as parzellen_modul
from extensions import db
from lager import format_menge
from models import (
    Arbeitsvorgang, Parzelle, Kultur, Sorte, Maschine, Mitarbeiter, PsmBehandlung, Duengung,
    ARBEITSVORGANG_ARTEN, ALLE_VORGANG_ARTEN,
)

# Vorschläge für das Feld „Arbeit“ (frei überschreibbar)
ARBEIT_VORSCHLAEGE = {
    "Aussaat": ("Drillsaat", "Einzelkornsaat", "Direktsaat", "Mulchsaat", "Pflanzung", "Untersaat", "Übersaat",
                "Breitsaat"),
    "Bodenbearbeitung": ("Pflügen", "Grubbern", "Scheibeneggen", "Eggen", "Kreiseln", "Fräsen", "Spaten",
                         "Saatbettbereitung", "Walzen", "Striegeln", "Stoppelbearbeitung"),
    "Ernte": ("Mähdrusch", "Schnitt (Heu)", "Schnitt (Emd)", "Schnitt (Silage)", "Pressen", "Häckseln",
              "Roden", "Handernte", "Pflücken"),
    "Pflege": ("Hacken", "Striegeln", "Mulchen", "Schnitt", "Walzen", "Häufeln", "Bewässern",
               "Weidepflege", "Säubern"),
}
EINHEIT_VORSCHLAEGE = {
    "Aussaat": ("kg/ha", "Körner/m²", "Einheiten/ha", "Pflanzen/ha", "kg"),
    "Ernte": ("dt/ha", "t/ha", "t", "kg", "Ballen", "m³"),
}
MENGE_LABEL = {"Aussaat": "Saatmenge", "Ernte": "Ertrag"}
ART_FARBE = {"Aussaat": "ok", "Bodenbearbeitung": "muted", "Düngung": "warn", "Ernte": "ok",
             "Pflanzenschutz": "low", "Pflege": "muted"}


# ======================================================= Parzellen-Bezug ==

def verwandte_versionen(p):
    """Die Parzellen-Version p, alle ihre Vorgänger und alle Schläge, die
    (auch über mehrere Teilungen) aus ihr entstanden sind."""
    gefunden = {}

    def zurueck(q):
        if q.id in gefunden:
            return
        gefunden[q.id] = q
        for v in q.vorgaenger:
            zurueck(v)

    def schlaege(q):
        for n in q.nachfolger:
            if n.entstehung == "Teilung" and n.id not in gefunden:
                gefunden[n.id] = n
                schlaege(n)

    zurueck(p)
    schlaege(p)
    return list(gefunden.values())


# ================================================== gemeinsame Übersicht ==

def _eintrag_vorgang(a):
    menge = None
    if a.menge is not None:
        menge = f"{format_menge(a.menge)} {a.einheit or ''}".strip()
    elif a.tiefe_cm is not None:
        menge = f"{format_menge(a.tiefe_cm)} cm tief"
    return {"datum": a.datum, "art": a.art, "parzellen": list(a.parzellen),
            "kultur": a.kultur, "sorte": a.sorte, "arbeit": a.arbeit, "menge": menge,
            "flaeche": a.flaeche_effektiv, "bemerkung": a.bemerkung,
            "url": url_for("arbeitsvorgang_detail", aid=a.id), "sort": (a.datum, 3, a.id)}


def _eintrag_duengung(d):
    einheit = (d.duengemittel.lagereinheit if d.duengemittel else "") or "kg"
    return {"datum": d.datum, "art": "Düngung", "parzellen": [d.parzelle] if d.parzelle else [],
            "kultur": d.kultur, "sorte": d.sorte, "arbeit": d.duengemittel.name if d.duengemittel else None,
            "menge": f"{format_menge(d.menge)} {einheit}", "flaeche": d.flaeche_ha, "bemerkung": d.bemerkung,
            "url": url_for("duengung_bearbeiten", did=d.id), "sort": (d.datum, 2, d.id)}


def _eintrag_behandlung(b):
    einheit = (b.psm.lagereinheit if b.psm else "") or "l"
    return {"datum": b.datum, "art": "Pflanzenschutz", "parzellen": [b.parzelle] if b.parzelle else [],
            "kultur": b.kultur, "sorte": b.sorte, "arbeit": b.psm.name if b.psm else None,
            "menge": f"{format_menge(b.menge)} {einheit}", "flaeche": b.flaeche_ha, "bemerkung": b.bemerkung,
            "url": url_for("behandlung_bearbeiten", bid=b.id), "sort": (b.datum, 1, b.id)}


def alle_eintraege(arten=ALLE_VORGANG_ARTEN, jahr=None, parzelle=None):
    """Alle Vorgänge (inkl. Düngungen und Behandlungen), neueste zuerst.
    ``parzelle``: nur Vorgänge dieser Parzelle, ihrer Vorgänger und Schläge."""
    ids = {q.id for q in verwandte_versionen(parzelle)} if parzelle is not None else None

    def zeitraum(q, spalte):
        if jahr:
            q = q.filter(spalte >= date(jahr, 1, 1), spalte <= date(jahr, 12, 31))
        return q

    eintraege = []
    eigene = [a for a in arten if a in ARBEITSVORGANG_ARTEN]
    if eigene:
        q = zeitraum(Arbeitsvorgang.query.filter(Arbeitsvorgang.art.in_(eigene)), Arbeitsvorgang.datum)
        if ids is not None:
            q = q.filter(Arbeitsvorgang.parzellen.any(Parzelle.id.in_(ids)))
        eintraege += [_eintrag_vorgang(a) for a in q.all()]
    if "Düngung" in arten:
        q = zeitraum(Duengung.query, Duengung.datum)
        if ids is not None:
            q = q.filter(Duengung.parzelle_id.in_(ids))
        eintraege += [_eintrag_duengung(d) for d in q.all()]
    if "Pflanzenschutz" in arten:
        q = zeitraum(PsmBehandlung.query, PsmBehandlung.datum)
        if ids is not None:
            q = q.filter(PsmBehandlung.parzelle_id.in_(ids))
        eintraege += [_eintrag_behandlung(b) for b in q.all()]
    return sorted(eintraege, key=lambda e: e["sort"], reverse=True)


def anzahl_im_jahr(jahr=None):
    jahr = jahr or date.today().year
    return len(alle_eintraege(jahr=jahr))


def vorhandene_jahre():
    jahre = set()
    for modell in (Arbeitsvorgang, Duengung, PsmBehandlung):
        jahre |= {d.year for (d,) in db.session.query(modell.datum).distinct()}
    return sorted(jahre, reverse=True)


# ================================================================ Formular ==

def _zahl(raw, feldname, minimum=0.0):
    raw = (raw or "").strip().replace(",", ".").replace("'", "")
    if raw == "":
        return None
    try:
        wert = float(raw)
    except ValueError:
        raise ValueError(f"Bitte eine gültige Zahl für „{feldname}“ angeben.")
    if minimum is not None and wert < minimum:
        raise ValueError(f"„{feldname}“ darf nicht negativ sein.")
    return wert


def _id(raw, modell, feldname):
    raw = (raw or "").strip()
    if not raw:
        return None
    obj = db.session.get(modell, int(raw)) if raw.isdigit() else None
    if obj is None:
        raise ValueError(f"Ungültige Auswahl bei „{feldname}“.")
    return obj.id


def vorgang_aus_form(form, art):
    """Liest das Formular. Gibt (werte, parzellen, fehler) zurück; bei Erfolg
    stehen die Spaltenwerte in werte["_daten"]."""
    werte = {k: (form.get(k) or "").strip() for k in form.keys()}
    werte["parzellen_ids"] = [x for x in form.getlist("parzellen") if x.isdigit()]
    werte["kultur_setzen"] = form.get("kultur_setzen") == "1"
    werte["kultur_abschliessen"] = form.get("kultur_abschliessen") == "1"
    try:
        datum = parzellen_modul._datum(form.get("datum"), "Datum")
        gewaehlt = []
        for pid in werte["parzellen_ids"]:
            p = db.session.get(Parzelle, int(pid))
            if p is None:
                raise ValueError("Unbekannte Parzelle gewählt.")
            fehler = parzellen_modul.pruefe_parzelle_am(p, datum)
            if fehler:
                raise ValueError(fehler)
            gewaehlt.append(p)
        if not gewaehlt:
            raise ValueError("Bitte mindestens eine Parzelle wählen.")
        mit_kultur = art in ("Aussaat", "Ernte")
        kultur_id = _id(form.get("kultur_id"), Kultur, "Kultur") if mit_kultur else None
        sorte_id = _id(form.get("sorte_id"), Sorte, "Sorte") if mit_kultur else None
        if sorte_id:
            sorte = db.session.get(Sorte, sorte_id)
            if kultur_id is None:
                kultur_id = sorte.kultur_id
            elif sorte.kultur_id != kultur_id:
                raise ValueError(f"Die Sorte „{sorte.name}“ gehört nicht zur gewählten Kultur.")
        if art == "Aussaat" and werte["kultur_setzen"] and not kultur_id:
            raise ValueError("Bitte die Kultur wählen, die gesät wird (oder „als aktuelle Kultur setzen“ ausschalten).")
        mit_menge = art in MENGE_LABEL
        daten = {
            "art": art, "datum": datum,
            "flaeche_ha": _zahl(form.get("flaeche_ha"), "Fläche"),
            "kultur_id": kultur_id, "sorte_id": sorte_id,
            "maschine_id": _id(form.get("maschine_id"), Maschine, "Maschine"),
            "mitarbeiter_id": _id(form.get("mitarbeiter_id"), Mitarbeiter, "Mitarbeiter"),
            "arbeit": werte.get("arbeit") or None,
            "tiefe_cm": _zahl(form.get("tiefe_cm"), "Tiefe") if art == "Bodenbearbeitung" else None,
            "menge": _zahl(form.get("menge"), MENGE_LABEL.get(art, "Menge")) if mit_menge else None,
            "einheit": (werte.get("einheit") or None) if mit_menge else None,
            "bemerkung": werte.get("bemerkung") or None,
            "zwischenkultur": art == "Aussaat" and form.get("zwischenkultur") == "1",
        }
        if daten["flaeche_ha"] is not None and daten["flaeche_ha"] <= 0:
            raise ValueError("Die Fläche muss grösser als 0 sein (oder leer = Summe der Parzellen).")
        if daten["menge"] is not None and not daten["einheit"]:
            raise ValueError(f"Bitte die Einheit für „{MENGE_LABEL[art]}“ angeben (z. B. "
                             f"{', '.join(EINHEIT_VORSCHLAEGE[art][:3])}).")
    except ValueError as e:
        return werte, None, str(e)
    werte["_daten"] = daten
    return werte, gewaehlt, None


def werte_von_vorgang(a):
    werte = {c.name: ("" if getattr(a, c.name) is None else getattr(a, c.name))
             for c in Arbeitsvorgang.__table__.columns}
    werte["datum"] = a.datum.isoformat()
    werte["parzellen_ids"] = [str(p.id) for p in a.parzellen]
    werte["kultur_setzen"] = werte["kultur_abschliessen"] = False
    return werte


def kultur_uebernehmen(vorgang, werte):
    """Aussaat: Kultur und Kulturstart bei den Parzellen setzen. Ernte:
    Kultur abschliessen (nur bei Parzellen mit dieser bzw. irgendeiner
    Kultur, wenn keine angegeben ist). Gibt eine Meldung oder None zurück."""
    if vorgang.art == "Aussaat" and werte.get("kultur_setzen") and vorgang.kultur_id:
        for p in vorgang.parzellen:
            p.aktuelle_kultur_id = vorgang.kultur_id
            p.kultur_start = vorgang.datum
        return (f"Kultur „{vorgang.kultur.name}“ ab {parzellen_modul.datum_de(vorgang.datum)} bei "
                f"{', '.join(p.nummer or p.name for p in vorgang.parzellen)} als aktuelle Kultur gesetzt.")
    if vorgang.art == "Ernte" and werte.get("kultur_abschliessen"):
        fertig, andere = [], []
        for p in vorgang.parzellen:
            if p.aktuelle_kultur_id and (vorgang.kultur_id is None or p.aktuelle_kultur_id == vorgang.kultur_id):
                p.aktuelle_kultur_id = None
                p.kultur_start = None
                fertig.append(p.nummer or p.name)
            elif p.aktuelle_kultur_id:
                andere.append(p.nummer or p.name)
        teile = []
        if fertig:
            teile.append(f"Kultur abgeschlossen bei {', '.join(fertig)}.")
        if andere:
            teile.append(f"Nicht abgeschlossen (andere aktuelle Kultur): {', '.join(andere)}.")
        return " ".join(teile) or None
    return None


# ========================================================= Kulturhistorie ==
# Aus den erfassten Vorgängen abgeleitet (kein eigenes Datenfeld), Regeln:
# * Eine Kultur beginnt mit der Aussaat und endet mit der Ernte dieser Kultur.
#   Mehrere Ernten (z. B. Schnitte): Ende = letzte Ernte vor der nächsten
#   Aussaat einer anderen Kultur. Ohne Ernte bleibt das Ende offen: „laufend“
#   bei der jüngsten Kultur der Parzelle, sonst „ohne Ernte“.
# * Anbaujahr = Jahr der (letzten) Ernte; ohne Ernte das Aussaatjahr bzw. bei
#   der laufenden Kultur das laufende Jahr. Wintergerste gesät 10/2022,
#   geerntet 07/2023 = Anbaujahr 2023. „Kultur im Jahr X“ = Kultur mit Ernte in X.
# * Zwischenkulturen (Kulturgruppe „Zwischenkultur“ oder Zwischenfutter /
#   Gründüngungsmischungen) sind eigene Perioden und dürfen Hauptkulturen
#   überlappen. Ihr Jahr ist das Aussaatjahr; Ende = Ernte, sonst Umbruch
#   (erste Bodenbearbeitung danach), sonst Aussaat der nächsten Hauptkultur.
#   Sie zählen nicht als „Kultur des Jahres“ (ÖLN-Prüfung, Fruchtfolge).
# * Kulturen ohne Aussaat (Wiesen, Obst, Treibhaus …): je Jahr erste bis letzte
#   Erfassung (Ernte, Düngung, Pflanzenschutz …) mit dieser Kultur.
# * Die aktuelle Kultur der Parzelle (Stammdaten) erscheint als laufend.

ZWISCHENKULTUREN = ("Zwischenfutter", "Gründüngungsmischungen")
NATURWIESE = "Naturwiese/-weide"
VORLAUF_TAGE = 365       # Bodenbearbeitung/Düngung bis so lange vor der Aussaat gehören zur Kultur
NACHLAUF_TAGE = 90       # … und so lange nach der Ernte (z. B. Stroh, Stoppelbearbeitung)


def ist_kunstwiese(k):
    """Mehrjährige Futterbau-Kultur (Kunstwiese, Kleegras …), nicht Natur-/Dauerwiese."""
    return (k is not None and not ist_zwischenkultur(k) and k.gruppe == "Futterbau"
            and k.name not in ("Naturwiese/-weide",))


def ist_zwischenkultur(k):
    return k is not None and (k.gruppe == "Zwischenkultur" or k.name in ZWISCHENKULTUREN)


def ist_zwischen_saat(a):
    """Aussaat einer Zwischenkultur: Kultur ist eine Zwischenkultur oder die Saat ist als
    Zwischenkultur markiert (z. B. Kunstwiese im August, Parzellenblatt „Zwischenkultur“)."""
    return ist_zwischenkultur(a.kultur) or bool(getattr(a, "zwischenkultur", False))


def ist_umbruch(b):
    """Bodenbearbeitung, die eine Zwischenkultur beendet (Walze/Striegel nach der Saat nicht)."""
    arbeit = (b.arbeit or "").lower()
    return not any(w in arbeit for w in ("walze", "striegel", "hackgerät", "hacken"))


def _kultur_eintraege(q):
    """(datum, art, kultur, sorte, objekt) aller Vorgänge mit Kultur auf dieser Parzellen-Version."""
    e = [(a.datum, a.art, a.kultur, a.sorte, a) for a in q.arbeitsvorgaenge if a.kultur is not None]
    e += [(d.datum, "Düngung", d.kultur, d.sorte, d) for d in Duengung.query.filter_by(parzelle_id=q.id)
          if d.kultur is not None]
    e += [(b.datum, "Pflanzenschutz", b.kultur, b.sorte, b) for b in PsmBehandlung.query.filter_by(parzelle_id=q.id)
          if b.kultur is not None]
    return sorted(e, key=lambda x: (x[0], x[1]))


def _zk_ende(q, tag, kultur):
    """Ende einer Zwischenkultur (Regel, 05.12.2026): Sie beginnt mit der Saat und endet mit der
    nächsten Bodenbearbeitung auf derselben Fläche – auch auf Schlägen bzw. der Parzelle nach einer
    Teilung. Wird sie genutzt (Ernte/Schnitt), zählt erst die Bodenbearbeitung nach der letzten Nutzung.
    Ohne Bodenbearbeitung: letzte Nutzung, sonst Beginn der nächsten Hauptkultur (Aussaat oder Ernte
    einer anderen Kultur, z. B. Schnitt der Kunstwiese); sonst offen. Düngungen mit der Folgekultur
    (z. B. Mist für die Rüben im Winter) beenden sie nicht.
    Walze/Striegel und Arbeiten bis 2 Tage nach der Saat (Saatbett) beenden sie nicht."""
    versionen = verwandte_versionen(q)
    vorgaenge = {a.id: a for v in versionen for a in v.arbeitsvorgaenge if a.datum > tag}
    vorgaenge = sorted(vorgaenge.values(), key=lambda a: (a.datum, a.id))
    # nächste Hauptkultur: Aussaat (nicht Zwischenkultur) oder Ernte einer anderen Kultur
    folgende = [(a.datum, a.art, a.kultur, a) for a in vorgaenge if a.kultur is not None
                and not ist_zwischenkultur(a.kultur) and (
                    (a.art == "Aussaat" and not ist_zwischen_saat(a))
                    or (a.art == "Ernte" and a.kultur is not kultur and a.kultur.name != NATURWIESE))]
    hauptsaat = folgende[0] if folgende else None
    grenze = hauptsaat[0] if hauptsaat else None
    # Nutzung = Ernte/Schnitt der Zwischenkultur (Schnitte als „Naturwiese“ bzw. „Zwischenfutter“
    # erfasst zählen dazu)
    nutzungen = [a for a in vorgaenge if a.art == "Ernte" and a.kultur is not None and (
                 a.kultur is kultur or a.kultur.name == NATURWIESE or ist_zwischenkultur(a.kultur))
                 and (grenze is None or a.datum < grenze)]
    ab = max(nutzungen[-1].datum if nutzungen else tag, tag + timedelta(days=2))
    umbruch = next((a for a in vorgaenge if a.art == "Bodenbearbeitung" and a.datum > ab and ist_umbruch(a)
                    and (grenze is None or a.datum <= grenze)), None)
    wo = lambda a: "" if q in a.parzellen else f" auf {', '.join(p.nummer or p.name for p in a.parzellen)}"
    if umbruch:
        return umbruch.datum, f"Umbruch ({umbruch.arbeit or 'Bodenbearbeitung'}{wo(umbruch)})"
    if nutzungen:
        return nutzungen[-1].datum, "Ernte"
    if hauptsaat:
        d, art, k, obj = hauptsaat
        return d, (f"Aussaat {k.name}" if art == "Aussaat" else f"Beginn {k.name} (Ernte)") + wo(obj)
    return None, None


def _naechste_hauptsaat(q, tag, kultur):
    """Nächste Aussaat einer Hauptkultur nach tag auf derselben Fläche (alle Versionen)."""
    saaten = [a for v in verwandte_versionen(q) for a in v.arbeitsvorgaenge
              if a.art == "Aussaat" and a.datum > tag and a.kultur is not None and a.kultur is not kultur
              and not ist_zwischen_saat(a)]
    return min(saaten, key=lambda a: a.datum) if saaten else None


def _perioden_der_version(q):
    eintraege = _kultur_eintraege(q)
    aussaaten = [e for e in eintraege if e[1] == "Aussaat"]
    ernten = [e for e in eintraege if e[1] == "Ernte"]
    perioden, verbraucht = [], set()
    for i, (tag, _, kultur, sorte, a) in enumerate(aussaaten):
        if a.id in verbraucht:
            continue
        zk = ist_zwischen_saat(a)
        # gleiche Kultur am selben Tag nochmals erfasst (z. B. aus zwei Parzellenblättern) = dieselbe Saat
        for x in aussaaten[i + 1:]:
            if x[0] == tag and x[2] is kultur:
                verbraucht.add(x[4].id)
        spaeter = [x for x in aussaaten[i + 1:] if x[0] > tag]
        # Saat einer anderen Kultur auf einem anderen Teil der Fläche (beide Teilflächen zusammen nicht
        # grösser als die Parzelle, z. B. Silomais 1.94 ha + Naturwiese 0.14 ha auf 2.08 ha) ist keine Grenze
        def anderer_teil(x):
            f1, f2, ganz = a.flaeche_ha, x[4].flaeche_ha, q.flaeche_ha
            return bool(f1 and f2 and ganz) and f1 + f2 <= ganz + 0.01 and x[2] is not kultur
        # gleiche Kultur nochmals gesät, ohne Ernte dazwischen = Nachsaat derselben Periode
        for x in spaeter:
            if anderer_teil(x):
                continue
            if x[2] is not kultur or any(tag <= e[0] < x[0] and e[2] is kultur for e in ernten):
                break
            verbraucht.add(x[4].id)
        # Grenze für die Ernten: nächste Aussaat einer anderen Hauptkultur
        # (Zwischenkulturen zählen bei Hauptkulturen nicht, sie dürfen überlappen)
        # (auch dieselbe Kultur, wenn sie nach einer Ernte neu gesät wurde: Weizen nach Weizen)
        andere = [x for x in spaeter if not ist_zwischen_saat(x[4]) and not anderer_teil(x) and (
            x[2] is not kultur or any(tag <= e[0] < x[0] and e[2] is kultur for e in ernten))]
        grenze = andere[0][0] if andere else None
        # war die Parzelle dazwischen in Schläge geteilt (ruhend), gehört eine spätere Ernte nicht zu dieser Saat
        for u in q.unterbrueche:
            if u.von > tag and (grenze is None or u.von < grenze):
                grenze = u.von
        eigene = [e for e in ernten if e[2] is kultur and e[0] >= tag and (grenze is None or e[0] < grenze)]
        bis, ende = (eigene[-1][0], "Ernte") if eigene else (None, None)
        # Sommersaat (Mitte Juni bis September) von Futterbau (z. B. Kunstwiese im August), und die nächste
        # Hauptkultur auf der Fläche wird bis Ende Juni des Folgejahres gesät (z. B. Silomais im Mai)
        # = Zwischenkultur (Zwischenfutter), keine Hauptkultur
        if (not zk and date(tag.year, 6, 15) <= tag <= date(tag.year, 9, 30)
                and kultur.gruppe == "Futterbau" and kultur.name != NATURWIESE):
            naechste = _naechste_hauptsaat(q, tag, kultur)
            if naechste is not None and naechste.datum < date(tag.year + 1, 7, 1):
                zk = True
        if zk:
            bis, ende = _zk_ende(q, tag, kultur)
        perioden.append({"kultur": kultur, "sorte": sorte, "von": tag, "bis": bis, "ende": ende,
                         "zwischen": zk, "parzelle": q, "jahr": tag.year if zk else (bis.year if bis else None),
                         "quelle": "Aussaat" + ("" if ist_zwischenkultur(kultur) or not zk else
                                                (" · als Zwischenkultur markiert" if a.zwischenkultur
                                                 else " · Sommersaat vor der nächsten Hauptkultur")),
                         "url": url_for("arbeitsvorgang_detail", aid=a.id), "teilflaeche": _teilflaeche(a, q)})

    # Kulturen ohne Aussaat: je Kultur und Jahr erste bis letzte Erfassung
    gruppen = {}
    for tag, art, kultur, sorte, obj in eintraege:
        if art in ("Aussaat", "Bodenbearbeitung"):   # Bodenbearbeitung allein ergibt keine Kultur
            continue
        gedeckt = any(p["kultur"] is kultur and p["von"] - timedelta(days=VORLAUF_TAGE) <= tag
                      and (p["bis"] is None or tag <= p["bis"] + timedelta(days=NACHLAUF_TAGE))
                      for p in perioden)
        if not gedeckt:
            gruppen.setdefault((kultur.id, tag.year), []).append((tag, art, kultur, sorte))
    for (_, jahr), liste in gruppen.items():
        sorten = {s for *_, s in liste if s is not None}
        n_ernten = sum(1 for _, art, _, _ in liste if art == "Ernte")
        perioden.append({"kultur": liste[0][2], "sorte": sorten.pop() if len(sorten) == 1 else None,
                         "von": liste[0][0], "bis": liste[-1][0],
                         "ende": "letzte Ernte" if liste[-1][1] == "Ernte" else "letzte Erfassung",
                         "zwischen": ist_zwischenkultur(liste[0][2]), "parzelle": q, "jahr": jahr,
                         "quelle": f"ohne Aussaat · {len(liste)} Erfassung{'en' if len(liste) != 1 else ''}"
                                   + (f", {n_ernten} Ernte{'n' if n_ernten != 1 else ''}" if n_ernten else ""),
                         "url": url_for("arbeitsvorgaenge_liste", jahr=jahr, parzelle=q.id),
                         "ohne_aussaat": True})

    # aktuelle Kultur der Parzelle (Stammdaten)
    if q.ist_aktuell and q.aktuelle_kultur is not None:
        k = q.aktuelle_kultur
        offen = [p for p in perioden if p["kultur"] is k and not p.get("ohne_aussaat") and p["bis"] is None]
        if not offen:
            perioden.append({"kultur": k, "sorte": None, "von": q.kultur_start, "bis": None, "ende": None,
                             "zwischen": ist_zwischenkultur(k), "parzelle": q,
                             "quelle": "aktuelle Kultur der Parzelle", "url": None})

    # offene Perioden: „laufend“, wenn danach nichts mehr angebaut wurde (bei Hauptkulturen
    # zählen spätere Zwischenkulturen nicht), sonst „ohne Ernte“
    for p in perioden:
        if p["bis"] is not None:
            continue
        von = p["von"] or date.min
        spaeter = any((x["von"] or date.min) > von and (p["zwischen"] or not x["zwischen"]) for x in perioden)
        p["ende"] = "laufend" if q.ist_aktuell and not spaeter else "ohne Ernte"
    for p in perioden:
        if p.get("jahr") is None:
            if p["bis"] is not None:
                p["jahr"] = p["bis"].year
            elif p["ende"] == "laufend":
                p["jahr"] = max(date.today().year, (p["von"] or date.today()).year)
            else:
                p["jahr"] = p["von"].year if p["von"] else None
        # Regel (05.12.2026): Kunstwiese, nach dem 1. Mai angesät (z. B. nach der Ernte),
        # ist im Saatjahr nicht Hauptkultur – Hauptkultur ist dort die geerntete Kultur.
        # Die Kunstwiese zählt erst ab dem Folgejahr.
        if (p.get("quelle") == "Aussaat" and ist_kunstwiese(p["kultur"]) and p["von"]
                and p["von"] > date(p["von"].year, 5, 1) and p["jahr"] == p["von"].year):
            p["jahr"] = p["von"].year + 1
            p["regel"] = "Saat nach 1. Mai: Hauptkultur erst ab Folgejahr"
    # Herbstsaat einer Hauptkultur (ab August) ohne Ernte auf dieser Version (z. B. Ernte später
    # auf einem Schlag erfasst): zählt für das Folgejahr, nicht für das Saatjahr.
    for p in perioden:
        if (p.get("quelle") == "Aussaat" and not p["zwischen"] and p["bis"] is None and p["von"]
                and p["von"].month >= 8 and p["jahr"] == p["von"].year):
            p["jahr"] = p["von"].year + 1
    # Umgekehrt (05.12.2026): Wird im selben Jahr eine andere Hauptkultur angebaut und geerntet
    # (z. B. Silomais nach Kunstwiese), ist diese die Hauptkultur; Kunstwiese/Wiese (Futterbau) zählt
    # dort nicht – egal ob vorher (Umbruch im Frühjahr) oder nachher (Saat nach der Ernte).
    # Ebenso zählt eine Saat ohne Ernte nicht, wenn danach im Jahr eine andere Kultur geerntet wurde
    # (Neusaat nach Ausfall).
    def geerntet(x):
        return x["bis"] is not None and (x.get("ende") or "").endswith("Ernte")
    for p in perioden:
        if p["zwischen"] or p["jahr"] is None:
            continue
        andere = [x for x in perioden if x is not p and not x["zwischen"] and x["jahr"] == p["jahr"]
                  and x["kultur"].gruppe != "Futterbau" and x["kultur"] is not p["kultur"] and geerntet(x)]
        if not andere:
            continue
        if p["kultur"].gruppe == "Futterbau":
            p["regel"] = f"Hauptkultur {p['jahr']} ist {andere[0]['kultur'].name}"
            p["jahr"] = None
        elif not geerntet(p) and p["von"] and any(x["von"] and x["von"] > p["von"] for x in andere):
            p["regel"] = f"ohne Ernte, danach {andere[0]['kultur'].name}"
            p["jahr"] = None
            # abgebrochen: endet mit der Neusaat der anderen Hauptkultur (kein Hinweis „ohne Ernte“)
            neu = min((x for x in andere if x["von"] and x["von"] > p["von"]), key=lambda x: x["von"])
            if p["bis"] is None:
                p["bis"], p["ende"] = neu["von"], f"abgebrochen (Neusaat {neu['kultur'].name})"
    # Kulturstart von Hand (gespeicherte Kultur des Jahres mit Startdatum) ersetzt den Beginn
    for kj in q.kultur_jahre:
        if kj.start is None:
            continue
        for p in perioden:
            if not p["zwischen"] and p["jahr"] == kj.jahr and p["kultur"].id == kj.kultur_id:
                p["von"] = kj.start
                p["quelle"] = (p.get("quelle") or "") + " · Kulturstart von Hand"
    return perioden


# ============================================================== Grünland ==
# Regel (06.12.2026): Bei Grünland (Kunstwiese, Naturwiese/-weide, Zwischenfutter – Gruppe
# Futterbau) beendet ein Schnitt die Kultur nicht. Grünland auf derselben Fläche ohne Umbruch
# dazwischen ist EIN Bestand über alle Schnitte, auch wenn die Bezeichnung wechselt (Kunstwiese →
# Naturwiese, Zwischenfutter im Herbst, das als Kunstwiese weiterläuft). Der Bestand läuft von der
# Saat (bzw. dem ersten Eintrag) bis zum Umbruch (Bodenbearbeitung ausser Walze/Striegel/Mulcher,
# Saat oder Beginn einer anderen Kultur), sonst offen. Je Jahr mit Schnitten eine Zeile (für die
# Hauptkultur des Jahres), alle mit demselben Zeitraum; die Zeitlinie zeigt einen Balken mit Schnitten.

def ist_gruenland(k):
    return k is not None and k.gruppe == "Futterbau"


def _gruen(x):
    return ist_gruenland(x["kultur"]) and x.get("von") is not None and x.get("quelle") != "aktuelle Kultur der Parzelle"


def _wiesen_umbruch(b):
    return ist_umbruch(b) and "mulch" not in (b.arbeit or "").lower()


def _teilflaeche(a, q):
    """Eintrag nur auf einem Teil der Fläche (z. B. Silomais auf 1.00 von 1.55 ha, Rest bleibt Wiese)."""
    return bool(a.flaeche_ha and q.flaeche_ha and a.flaeche_ha < q.flaeche_ha * 0.95)


def _naechster_umbruch(q, ab, bis=None):
    """Erster Umbruch nach ab (und vor bis) auf der Fläche: (datum, text) oder None.
    Arbeiten nur auf einem Teil der Fläche beenden die Wiese auf dem Rest nicht."""
    treffer = []
    for v in verwandte_versionen(q):
        for a in v.arbeitsvorgaenge:
            if a.datum <= ab or (bis is not None and a.datum >= bis) or _teilflaeche(a, v):
                continue
            if a.art == "Bodenbearbeitung" and _wiesen_umbruch(a):
                treffer.append((a.datum, f"Umbruch ({a.arbeit or 'Bodenbearbeitung'})"))
            elif a.art == "Aussaat" and a.kultur is not None and not ist_gruenland(a.kultur):
                treffer.append((a.datum, f"Aussaat {a.kultur.name}"))
    return min(treffer, key=lambda t: t[0]) if treffer else None


def _schnitte(q, von, bis):
    return sorted({a.datum for a in q.arbeitsvorgaenge if a.art == "Ernte" and ist_gruenland(a.kultur)
                   and von <= a.datum and (bis is None or a.datum <= bis)})


def _versionsende(q, ab):
    """Datum, ab dem die Version q nach ab nicht mehr gilt (Ende bzw. Teilung), sonst None."""
    kandidaten = [u.von for u in q.unterbrueche if u.von > ab]
    if q.gueltig_bis is not None and q.gueltig_bis >= ab:
        kandidaten.append(q.gueltig_bis + timedelta(days=1))
    return min(kandidaten) if kandidaten else None


def _gruenland_zusammenfassen(alle):
    neu = [x for x in alle]
    versionen = {x["parzelle"].id: x["parzelle"] for x in alle}
    # Schnitte, die als Wiese erfasst sind, während auf der Fläche eine Gründüngung steht, sind deren
    # Nutzung (keine eigene Kultur)
    for x in list(neu):
        if not (x.get("ohne_aussaat") and _gruen(x)):
            continue
        zk = next((z for z in neu if z["zwischen"] and not ist_gruenland(z["kultur"]) and z["parzelle"] is x["parzelle"]
                   and z["von"] - timedelta(days=7) <= x["von"] and (z["bis"] is None or x["bis"] <= z["bis"])), None)
        if zk is not None:
            neu.remove(x)
            zk["quelle"] += f" · Nutzung als {x['kultur'].name} erfasst"
    ergebnis = [x for x in neu if not _gruen(x)]
    bestaende = []
    for q in versionen.values():
        gruen = sorted((x for x in neu if x["parzelle"] is q and _gruen(x)), key=lambda x: x["von"])
        andere = [x for x in neu if x["parzelle"] is q and not _gruen(x) and x.get("von")]
        ketten = []
        for x in gruen:
            if ketten:
                ende = max(y["bis"] or y["von"] for y in ketten[-1])
                if (_naechster_umbruch(q, ende, x["von"]) is None
                        and not any(ende < y["von"] < x["von"] and not y.get("teilflaeche") for y in andere)):
                    ketten[-1].append(x)
                    continue
            ketten.append([x])
        for k in ketten:
            bestaende.append((q, k))
    for q, k in bestaende:
        if all(y["zwischen"] for y in k):
            # reine Zwischenkultur (z. B. Zwischenfutter mit mehreren Nutzungen): eine Zeile
            z = dict(k[0])
            z["bis"] = None if any(y["bis"] is None for y in k) else max(y["bis"] for y in k)
            if len(k) > 1:
                z["quelle"] += f" · {sum(1 for y in k[1:])} weitere Erfassung(en) derselben Zwischenkultur"
            # läuft als Wiese auf einem Schlag / der Parzelle weiter (ohne Umbruch)?
            weiter = _weiter_als_wiese(q, z, bestaende)
            if weiter is None:
                ergebnis.append(z)
                continue
            k = k + [weiter]
        kw = [y["kultur"] for y in k if ist_kunstwiese(y["kultur"]) and not y["kultur"].name in ZWISCHENKULTUREN]
        nw = [y["kultur"] for y in k if y["kultur"].name == NATURWIESE]
        kultur = (kw or nw or [k[0]["kultur"]])[0]
        eigene = [y for y in k if y["parzelle"] is q]
        von = min(y["von"] for y in eigene)
        letzte = max(y["bis"] or y["von"] for y in eigene)
        umbruch = _naechster_umbruch(q, letzte)
        folgend = sorted((y for y in neu if y["parzelle"] is q and not _gruen(y) and y.get("von")
                          and y["von"] > letzte and not y["zwischen"] and not y.get("teilflaeche")), key=lambda y: y["von"])
        if folgend and (umbruch is None or folgend[0]["von"] < umbruch[0]):
            umbruch = (folgend[0]["von"], f"Beginn {folgend[0]['kultur'].name}")
        offen_aktuell = any(y["bis"] is None and y.get("ende") == "laufend" for y in eigene)
        vende = _versionsende(q, letzte)
        if umbruch and (vende is None or umbruch[0] <= vende):
            bis, ende = umbruch
        elif vende is not None:
            verwandt = {v.id for v in verwandte_versionen(q)}
            andere_v = sorted({v.nummer or v.name for v, kk in bestaende if v is not q and v.id in verwandt
                               and letzte < min(y["von"] for y in kk) <= vende + timedelta(days=400)
                               and _naechster_umbruch(v, letzte, min(y["von"] for y in kk)) is None}
                              | {y["parzelle"].nummer or y["parzelle"].name for y in k if y["parzelle"] is not q})
            bis, ende = vende, ("weiter auf " + ", ".join(andere_v)) if andere_v else "Ende dieser Fläche"
            bis = bis - timedelta(days=1)
        else:
            bis, ende = None, "laufend" if (q.ist_aktuell or offen_aktuell) else "ohne Umbruch"
        schnitte = _schnitte(q, von, bis)
        saat = next((y for y in eigene if (y.get("quelle") or "").startswith("Aussaat")), None)
        sorte = next((y["sorte"] for y in eigene if y.get("sorte")), None)
        # Jahre mit Schnitten oder anderen Einträgen (Düngung …) des Bestands
        jahre = sorted({d.year for d in schnitte} | {y["von"].year for y in eigene}
                       | {y["bis"].year for y in eigene if y["bis"] is not None})
        zeilen = []
        for j in jahre:
            n = sum(1 for d in schnitte if d.year == j)
            zeilen.append({"kultur": kultur, "sorte": sorte, "von": von, "bis": bis, "ende": ende, "zwischen": False,
                           "parzelle": q, "rolle": eigene[0].get("rolle", ""), "jahr": j,
                           "quelle": (("Aussaat" if saat else "ohne Aussaat") + f" · Grünland, {n} Schnitt{'e' if n != 1 else ''} {j}"
                                      + (f" (gesamt {len(schnitte)})" if len(jahre) > 1 else "")),
                           "url": (saat or eigene[0]).get("url"), "gruenland": True, "schnitte": schnitte,
                           "bestand": f"{q.id}-{von.isoformat()}"})
        # Hauptkultur-Regeln wie bisher: Kunstwiese nach dem 1. Mai gesät zählt erst ab dem Folgejahr;
        # wird im Jahr eine andere Kultur angebaut und geerntet, zählt das Grünland dort nicht.
        if saat and ist_kunstwiese(kultur) and von > date(von.year, 5, 1) and zeilen[0]["jahr"] == von.year:
            if len(zeilen) > 1 or ende.startswith("weiter auf"):
                zeilen[0]["jahr"], zeilen[0]["regel"] = None, "Saat nach 1. Mai: Hauptkultur erst ab Folgejahr"
            else:
                zeilen[0]["jahr"] = von.year + 1
                zeilen[0]["regel"] = "Saat nach 1. Mai: Hauptkultur erst ab Folgejahr"
        # Saatjahr ohne Schnitt zählt nicht, wenn der Bestand in späteren Jahren genutzt wird
        if (saat and len(zeilen) > 1 and zeilen[0]["jahr"] == von.year
                and not any(d.year == von.year for d in schnitte)):
            zeilen[0]["jahr"], zeilen[0]["regel"] = None, "Saatjahr ohne Schnitt"
        for z in zeilen:
            if z["jahr"] is None:
                continue
            fremd = [y for y in neu if y["parzelle"] is q and not _gruen(y) and not y["zwischen"]
                     and y.get("jahr") == z["jahr"] and y["bis"] is not None and (y.get("ende") or "").endswith("Ernte")]
            if fremd:
                z["regel"] = f"Hauptkultur {z['jahr']} ist {fremd[0]['kultur'].name}"
                z["jahr"] = None
        for z in zeilen:
            z["bestand_jahre"] = [y["jahr"] for y in zeilen if y["jahr"]]
        ergebnis += zeilen
    return ergebnis


def _weiter_als_wiese(q, z, bestaende):
    """Wiesen-Bestand auf einer anderen Version derselben Fläche, der ohne Umbruch an die
    Zwischenkultur z anschliesst (z. B. Zwischenfutter im Herbst → Kunstwiese auf den Schlägen)."""
    ende = z["bis"] or z["von"]
    verwandt = {v.id for v in verwandte_versionen(q)}
    for v, k in bestaende:
        if v is q or v.id not in verwandt or all(y["zwischen"] for y in k):
            continue
        start = min(y["von"] for y in k)
        if ende < start <= ende + timedelta(days=400) and _naechster_umbruch(q, ende, start) is None \
                and _naechster_umbruch(v, ende, start) is None:
            return min(k, key=lambda y: y["von"])
    return None


def kultur_perioden(p):
    """Kulturperioden der Parzelle p, ihrer Vorgänger (vor der Teilung) und ihrer
    Schläge. Sortiert nach Anbaujahr absteigend, darin nach Beginn absteigend.
    Jede Periode: jahr, kultur, sorte, von, bis, ende („Ernte“, „laufend“,
    „ohne Ernte“, …), zwischen, parzelle, rolle, quelle, url."""
    vorfahren = set()

    def zurueck(q):
        for v in q.vorgaenger:
            if v.id not in vorfahren:
                vorfahren.add(v.id)
                zurueck(v)
    zurueck(p)

    alle = []
    for q in verwandte_versionen(p):
        vor = "vor Zusammenlegung" if p.entstehung == "Zusammenlegung" else "vor Teilung"
        rolle = "" if q.id == p.id else (vor if q.id in vorfahren else "Schlag")
        for per in _perioden_der_version(q):
            per["rolle"] = rolle
            alle.append(per)
    # Saat auf einem Schlag, der danach endet (z. B. Schläge nur bis Jahresende, ab dann wieder die
    # ganze Parzelle): die Ernte derselben Kultur steht dann auf der Parzelle bzw. einer anderen
    # Version derselben Fläche. Die Periode endet mit dieser Ernte statt „ohne Ernte“.
    for per in alle:
        q = per["parzelle"]
        if (per["bis"] is not None or per["zwischen"] or not (per.get("quelle") or "").startswith("Aussaat")
                or not per["von"]):
            continue
        # Ernte auf einer anderen Version, an deren Datum diese Version nicht gilt (Schlag beendet bzw.
        # Parzelle in dem Jahr in Schläge geteilt)
        treffer = sorted((x for x in alle if x is not per and x["parzelle"] is not q and x["kultur"] is per["kultur"]
                          and (x.get("ende") or "").endswith("Ernte") and x["bis"] is not None
                          and per["von"] < x["bis"] <= per["von"] + timedelta(days=400)
                          and not q.gueltig_am(x["bis"])
                          and (x.get("ohne_aussaat") or (x["von"] and not q.gueltig_am(x["von"])))),
                         key=lambda x: x["bis"])
        if treffer:
            x = treffer[0]
            per["bis"], per["ende"], per["jahr"] = x["bis"], f"Ernte (auf {x['parzelle'].anzeige})", x["bis"].year
    alle = _gruenland_zusammenfassen(alle)
    return sorted(alle, key=lambda x: (x["jahr"] or 0, x["von"] or date.min, x["parzelle"].nummer or ""),
                  reverse=True)


def kultur_im_jahr(p, jahr, zwischenkulturen=False):
    """Kultur(en) der Parzelle p im Anbaujahr jahr = Kulturen, deren Ernte in
    diesem Jahr liegt (bzw. ohne Ernte: Aussaatjahr / laufend). Für Prüfungen,
    Fruchtfolge und Auswertungen."""
    alle = [x for x in kultur_perioden(p)
            if x["jahr"] == jahr and x["rolle"] != "Schlag" and (zwischenkulturen or not x["zwischen"])]
    haupt = [x for x in alle if not x["zwischen"]]
    eigene = [x for x in haupt if not x["rolle"]]
    # Saat auf der Parzelle vor der Teilung ohne Ernte zählt nicht, wenn der Schlag selbst eine
    # Hauptkultur hat (sie gehörte zu einem anderen Schlag)
    if eigene:
        alle = [x for x in alle if x["zwischen"] or not x["rolle"] or x["bis"] is not None]
    # Ackerfläche: Schnitte „Naturwiese“ neben einer anderen Hauptkultur zählen nicht
    if p.nutzungsart == "Ackerfläche" and any(x["kultur"].name != "Naturwiese/-weide" for x in haupt):
        alle = [x for x in alle if x["zwischen"] or x["kultur"].name != "Naturwiese/-weide"]
    return alle


# ================================================================== Routen ==

def register_arbeitsvorgaenge_routes(app):
    app.jinja_env.globals["ALLE_VORGANG_ARTEN"] = ALLE_VORGANG_ARTEN
    app.jinja_env.globals["VORGANG_ART_FARBE"] = ART_FARBE
    app.jinja_env.globals["vorgaenge_fuer_parzelle"] = lambda p: alle_eintraege(parzelle=p)
    app.jinja_env.globals["kultur_perioden"] = kultur_perioden

    def neu_url(art):
        if art == "Düngung":
            return url_for("duengung_neu")
        if art == "Pflanzenschutz":
            return url_for("behandlung_neu")
        return url_for("arbeitsvorgang_neu", art=art)
    app.jinja_env.globals["vorgang_neu_url"] = neu_url

    def form_kontext(art, **kw):
        kw.update(
            art=art,
            parzellen=parzellen_modul.sortiert(Parzelle.query.all()),
            kulturen=Kultur.query.order_by(Kultur.name).all(),
            maschinen=_eigene_zuerst(Maschine, Arbeitsvorgang, "maschine_id"),
            mitarbeiter=Mitarbeiter.query.filter_by(aktiv=True).order_by(Mitarbeiter.vorname).all(),
            vorschlaege=ARBEIT_VORSCHLAEGE.get(art, ()),
            einheiten=EINHEIT_VORSCHLAEGE.get(art, ()),
            menge_label=MENGE_LABEL.get(art),
        )
        return kw

    @app.route("/arbeitsvorgaenge")
    @login_required
    def arbeitsvorgaenge_liste():
        gewaehlt = [a for a in request.args.getlist("art") if a in ALLE_VORGANG_ARTEN] or list(ALLE_VORGANG_ARTEN)
        import jahr as jahr_modul
        # ohne Angabe: das gewählte Bewirtschaftungsjahr; „Alle Jahre“ schickt jahr=""
        jahr = request.args.get("jahr", type=int) if "jahr" in request.args else jahr_modul.gewaehltes_jahr()
        pid = request.args.get("parzelle", type=int)
        p = db.session.get(Parzelle, pid) if pid else None
        eintraege = alle_eintraege(gewaehlt, jahr, p)
        jahre = sorted(set(vorhandene_jahre()) | ({jahr} if jahr else set()), reverse=True)
        return render_template("arbeitsvorgaenge_liste.html", eintraege=eintraege, gewaehlt=gewaehlt,
                               jahr=jahr, jahre=jahre, parzelle_id=pid,
                               alle_parzellen=parzellen_modul.sortiert(Parzelle.query.all()))

    @app.route("/arbeitsvorgaenge/neu/<art>", methods=["GET", "POST"])
    @login_required
    def arbeitsvorgang_neu(art):
        if art in ("Düngung", "Pflanzenschutz"):
            return redirect(neu_url(art))
        if art not in ARBEITSVORGANG_ARTEN:
            abort(404)
        if request.method == "POST":
            werte, gewaehlt, fehler = vorgang_aus_form(request.form, art)
            if fehler:
                flash(fehler, "error")
                return render_template("arbeitsvorgang_form.html", modus="neu", werte=werte, **form_kontext(art))
            a = Arbeitsvorgang(**werte["_daten"])
            a.parzellen = gewaehlt
            db.session.add(a)
            db.session.flush()
            meldung = kultur_uebernehmen(a, werte)
            db.session.commit()
            flash(f"{art} vom {parzellen_modul.datum_de(a.datum)} gespeichert." + (f" {meldung}" if meldung else ""),
                  "success")
            return redirect(url_for("arbeitsvorgang_detail", aid=a.id))
        werte = {"datum": date.today().isoformat(), "parzellen_ids": [], "kultur_setzen": art == "Aussaat",
                 "kultur_abschliessen": False, "mitarbeiter_id": current_user.id}
        pid = request.args.get("parzelle", type=int)
        if pid and db.session.get(Parzelle, pid):
            werte["parzellen_ids"] = [str(pid)]
        if art in EINHEIT_VORSCHLAEGE:
            werte["einheit"] = EINHEIT_VORSCHLAEGE[art][0]
        return render_template("arbeitsvorgang_form.html", modus="neu", werte=werte, **form_kontext(art))

    @app.route("/arbeitsvorgaenge/<int:aid>")
    @login_required
    def arbeitsvorgang_detail(aid):
        a = db.session.get(Arbeitsvorgang, aid) or abort(404)
        return render_template("arbeitsvorgang_detail.html", a=a, menge_label=MENGE_LABEL.get(a.art))

    @app.route("/arbeitsvorgaenge/<int:aid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def arbeitsvorgang_bearbeiten(aid):
        a = db.session.get(Arbeitsvorgang, aid) or abort(404)
        if request.method == "POST":
            werte, gewaehlt, fehler = vorgang_aus_form(request.form, a.art)
            if fehler:
                flash(fehler, "error")
                return render_template("arbeitsvorgang_form.html", modus="bearbeiten", vorgang=a, werte=werte,
                                       **form_kontext(a.art))
            for k, v in werte["_daten"].items():
                setattr(a, k, v)
            a.parzellen = gewaehlt
            db.session.flush()
            meldung = kultur_uebernehmen(a, werte)
            db.session.commit()
            flash(f"{a.art} aktualisiert." + (f" {meldung}" if meldung else ""), "success")
            return redirect(url_for("arbeitsvorgang_detail", aid=a.id))
        return render_template("arbeitsvorgang_form.html", modus="bearbeiten", vorgang=a,
                               werte=werte_von_vorgang(a), **form_kontext(a.art))

    @app.route("/arbeitsvorgaenge/<int:aid>/loeschen", methods=["POST"])
    @login_required
    def arbeitsvorgang_loeschen(aid):
        a = db.session.get(Arbeitsvorgang, aid) or abort(404)
        art = a.art
        db.session.delete(a)
        db.session.commit()
        flash(f"{art} gelöscht. Die aktuelle Kultur der Parzellen wurde dabei nicht verändert.", "success")
        zurueck = request.form.get("zurueck") or ""
        return redirect(zurueck if zurueck.startswith("/mobil") else url_for("arbeitsvorgaenge_liste"))


def _eigene_zuerst(modell, eintrag_modell, fk):
    """Auswahlliste: vom angemeldeten Benutzer verwendete Einträge zuerst (siehe mobil)."""
    from flask_login import current_user
    from mobil import _nach_letzter_verwendung
    uid = current_user.id if getattr(current_user, "is_authenticated", False) else None
    return _nach_letzter_verwendung(modell, eintrag_modell, fk, uid)[0]
