"""Schlageinteilung pro Bewirtschaftungsjahr.

Eine Parzelle (Stammparzelle, fester Umriss) kann in jedem Jahr anders eingeteilt sein:
2024 in zwei Schläge, 2025 ungeteilt, 2026 an anderer Stelle geteilt. Gespeichert wird das
mit dem bestehenden Versions-Modell:

* ungeteilt  = die Parzelle selbst gilt (kein Unterbruch),
* geteilt    = die Parzelle ruht (Unterbruch bzw. gueltig_bis), es gelten Schlag-Versionen
               (entstehung „Teilung“, Vorgänger = Parzelle) mit gueltig_von/bis.

Eine Einteilung wird für ein ganzes Jahr gesetzt (01.01.–31.12.). Sie gilt weiter, bis zum
nächsten Jahr, für das eine eigene Einteilung gespeichert ist; frühere und spätere eigene
Einteilungen bleiben unverändert. Einträge (Arbeitsvorgänge, Düngungen, Behandlungen) im
betroffenen Zeitraum werden ausdrücklich der Parzelle bzw. einem neuen Schlag zugeordnet.
"""
from datetime import date, timedelta

from extensions import db
from models import (Parzelle, ParzellenUnterbruch, PsmBehandlung, Duengung, Arbeitsvorgang,
                    KantonFlaeche, ParzellenEinteilungJahr, ParzellenKulturJahr)

TAG = timedelta(days=1)
ENDE = date.max


def _bis(d):
    return ENDE if d is None else d


def ist_schlag_von(s, eltern):
    return s.entstehung == "Teilung" and len(s.vorgaenger) == 1 and s.vorgaenger[0].id == eltern.id


def schlag_versionen(eltern):
    return [n for n in eltern.nachfolger if ist_schlag_von(n, eltern)]


def stammparzelle(p):
    """Die Parzelle, deren Einteilung p betrifft (bei einem Schlag dessen Parzelle)."""
    if p.entstehung == "Teilung" and len(p.vorgaenger) == 1:
        return p.vorgaenger[0]
    return p


# ---------------------------------------------------------------- Zustand ----

def einteilung_am(eltern, tag):
    """None = ungeteilt (die Parzelle gilt), sonst Liste der Schläge, oder [] wenn am Tag
    weder Parzelle noch Schläge gelten."""
    if eltern.gueltig_am(tag):
        return None
    from parzellen import sortiert
    return sortiert([s for s in schlag_versionen(eltern) if s.gueltig_am(tag)])


def einteilung_im_jahr(eltern, jahr):
    import jahr as jahr_modul
    return einteilung_am(eltern, jahr_modul.stichtag(jahr))


def jahre_text(p):
    """Jahre, in denen eine Version gilt: „2025“, „2024–2025“, „ab 2026“."""
    v = p.gueltig_von.year if p.gueltig_von else None
    b = p.gueltig_bis.year if p.gueltig_bis else None
    if v and b:
        return str(v) if v == b else f"{v}–{b}"
    if v:
        return f"ab {v}"
    return f"bis {b}" if b else "immer"


def ist_aufgegeben(p):
    """Wirklich historisch: die Parzelle (bzw. ihre Stammparzelle) gibt es nach dem
    Ende dieser Version nicht mehr – weder ganz noch in Schlägen (z. B. umnummeriert,
    zusammengelegt, abgegeben). Ein Schlag, der nur in bestimmten Jahren gilt, oder eine
    Parzelle, die in Schläge geteilt ist, ist nicht historisch."""
    if p.gueltig_bis is None:
        return False
    stamm = stammparzelle(p)
    familie = [stamm] + schlag_versionen(stamm)
    return not any(q.gueltig_bis is None or q.gueltig_bis > p.gueltig_bis for q in familie)


def status_im_jahr(p, jahr):
    """(Text, css-Klasse) für die Status-Anzeige im Bewirtschaftungsjahr."""
    import jahr as jahr_modul
    tag = jahr_modul.stichtag(jahr)
    if ist_aufgegeben(p) and not p.gueltig_am(tag):
        return "Historisch", "hist"
    if stammparzelle(p) is not p:                       # Schlag
        if p.gueltig_am(tag):
            return "Aktuell", "ok"
        return f"Schlag {jahre_text(p)} – gilt {jahr} nicht", "muted"
    e = einteilung_am(p, tag)
    if e is None:
        return "Aktuell", "ok"
    if e:
        return f"{jahr} in Schläge geteilt", "info"
    return f"gilt {jahr} nicht", "muted"


def jahre_uebersicht(eltern, jahre):
    """[(jahr, 'ungeteilt' | Liste Schläge | [])] – für die Übersicht auf der Parzellenseite."""
    return [(j, einteilung_im_jahr(eltern, j)) for j in jahre]


# ------------------------------------------------------- Zeitraum-Rechnung ---

def _inaktiv(eltern):
    iv = [[u.von, u.bis] for u in eltern.unterbrueche]
    if eltern.gueltig_bis is not None:
        iv.append([eltern.gueltig_bis + TAG, ENDE])
    return iv


def _normalisieren(iv):
    iv = sorted([list(x) for x in iv if x[0] <= x[1]])
    aus = []
    for v, b in iv:
        if aus and v <= (aus[-1][1] + TAG if aus[-1][1] != ENDE else ENDE):
            aus[-1][1] = max(aus[-1][1], b)
        else:
            aus.append([v, b])
    return aus


def _abziehen(iv, von, bis):
    aus = []
    for v, b in iv:
        if b < von or v > bis:
            aus.append([v, b])
            continue
        if v < von:
            aus.append([v, von - TAG])
        if b > bis:
            aus.append([bis + TAG, b])
    return aus


def _setze_inaktiv(eltern, iv):
    iv = _normalisieren(iv)
    offen = [x for x in iv if x[1] == ENDE]
    for u in list(eltern.unterbrueche):
        eltern.unterbrueche.remove(u)
        db.session.delete(u)
    eltern.gueltig_bis = offen[0][0] - TAG if offen else None
    for v, b in iv:
        if b != ENDE:
            eltern.unterbrueche.append(ParzellenUnterbruch(von=v, bis=b))


def standard_beginn(eltern, jahr):
    """Beginn der bestehenden Einteilung des Jahres (z. B. schon im Herbst des Vorjahrs geteilt),
    sonst der 01.01."""
    jetzt = einteilung_am(eltern, date(jahr, 12, 31))
    if jetzt:
        starts = [s.gueltig_von for s in jetzt if s.gueltig_von]
        if starts and date(jahr - 1, 1, 1) < min(starts) < date(jahr, 1, 1):
            return min(starts)
    return date(jahr, 1, 1)


def zeitraum_fuer_jahr(eltern, jahr, ab=None):
    """(von, bis) – Zeitraum, für den die Einteilung des Jahres gilt: ab 01.01. (oder ab ``ab``,
    z. B. Saat der Wintergerste im September des Vorjahrs) bis vor das nächste Jahr mit eigener
    Einteilung (bis = ENDE: unbegrenzt)."""
    von, ende_jahr = date(jahr, 1, 1), date(jahr, 12, 31)
    if ab is not None:
        if not (date(jahr - 1, 1, 1) < ab <= ende_jahr):
            raise ValueError(f"Die Einteilung {jahr} kann frühestens im Vorjahr ({jahr - 1}) und spätestens "
                             f"am 31.12.{jahr} beginnen.")
        von = ab
    if eltern.gueltig_von and eltern.gueltig_von > von:
        if eltern.gueltig_von > ende_jahr:
            raise ValueError(f"„{eltern.anzeige}“ gibt es {jahr} noch nicht (gültig ab {eltern.gueltig_von:%d.%m.%Y}).")
        von = eltern.gueltig_von
    starts = set()
    for v, b in _inaktiv(eltern):
        starts.add(v)
        if b != ENDE:
            starts.add(b + TAG)
    for s in schlag_versionen(eltern):
        if s.gueltig_von:
            starts.add(s.gueltig_von)
    for e in ParzellenEinteilungJahr.query.filter(ParzellenEinteilungJahr.parzelle_id == eltern.id,
                                                  ParzellenEinteilungJahr.jahr > jahr):
        starts.add(date(e.jahr, 1, 1))
    naechste = min((s for s in starts if s > ende_jahr), default=None)
    return von, (naechste - TAG if naechste else ENDE)


# --------------------------------------------------------------- Einträge ----

def _eintraege_von(p, von, bis):
    b = PsmBehandlung.query.filter(PsmBehandlung.parzelle_id == p.id, PsmBehandlung.datum >= von,
                                   PsmBehandlung.datum <= bis).all()
    d = Duengung.query.filter(Duengung.parzelle_id == p.id, Duengung.datum >= von, Duengung.datum <= bis).all()
    a = Arbeitsvorgang.query.filter(Arbeitsvorgang.parzellen.any(Parzelle.id == p.id),
                                    Arbeitsvorgang.datum >= von, Arbeitsvorgang.datum <= bis).all()
    aus = [("behandlung", x.id, x.datum, f"Pflanzenschutz {getattr(x.psm, 'name', '')}".strip(), p) for x in b]
    aus += [("duengung", x.id, x.datum, f"Düngung {getattr(x.duengemittel, 'name', '')}".strip(), p) for x in d]
    aus += [("vorgang", x.id, x.datum, f"{x.art}{' ' + x.kultur.name if x.kultur else ''}", p) for x in a]
    return aus


def betroffene_eintraege(eltern, jahr, geteilt, ab=None):
    """Einträge, die nach der neuen Einteilung des Jahres eine andere Parzelle brauchen:
    alle Einträge an Schlägen im Zeitraum, bei einer Teilung auch die der Parzelle selbst."""
    von, bis = zeitraum_fuer_jahr(eltern, jahr, ab)
    aus = []
    for s in schlag_versionen(eltern):
        if (s.gueltig_von or date.min) <= bis and _bis(s.gueltig_bis) >= von:
            aus += _eintraege_von(s, von, bis)
    if geteilt:
        aus += _eintraege_von(eltern, von, bis)
    return sorted(aus, key=lambda e: (e[2], e[0], e[1]))


def _umhaengen(art, eid, alt, neu):
    if art == "behandlung":
        x = db.session.get(PsmBehandlung, eid)
        x.parzelle_id = neu.id
    elif art == "duengung":
        x = db.session.get(Duengung, eid)
        x.parzelle_id = neu.id
    else:
        x = db.session.get(Arbeitsvorgang, eid)
        if alt in x.parzellen:
            x.parzellen.remove(alt)
        if neu not in x.parzellen:
            x.parzellen.append(neu)


# ------------------------------------------------------------ Einteilung ----

def vorjahr_teile(eltern, jahr):
    """Schläge des Vorjahrs als Vorlage (None, wenn das Vorjahr ungeteilt war)."""
    alt = einteilung_am(eltern, date(jahr - 1, 12, 31))
    if not alt:
        return None
    return [{"name": s.name, "nummer": s.nummer, "flaeche_ha": s.flaeche_ha, "geometrie": s.geometrie,
             "bemerkung": s.bemerkung, "vorlage": s} for s in alt]


def nummer_vorschlag(eltern, i):
    stamm = (eltern.nummer or "").split("-")[0] or eltern.nummer or "S"
    return f"{stamm}-{i + 1:02d}"


def einteilung_setzen(eltern, jahr, teile, zuordnung=None, ab=None):
    """Setzt die Einteilung von ``eltern`` für ``jahr``. ``teile`` = None (ungeteilt) oder
    Liste von dicts (name, nummer, flaeche_ha, geometrie, bemerkung, optional vorlage).
    ``zuordnung``: {(art, id): index des neuen Schlags} für betroffene Einträge (bei
    ungeteilt gehen alle an die Parzelle). Gibt (neue Schläge, Hinweise) zurück; wirft
    ValueError. Committet nicht."""
    from parzellen import (schlaege_zuschneiden, geojson_flaeche_ha, UEBERNOMMENE_FELDER, datum_de)
    zuordnung = zuordnung or {}
    if eltern.entstehung == "Teilung" and len(eltern.vorgaenger) == 1:
        raise ValueError("Die Einteilung wird bei der Parzelle geändert, nicht beim Schlag.")
    von, bis = zeitraum_fuer_jahr(eltern, jahr, ab)
    geteilt = teile is not None
    hinweise = []
    if geteilt:
        if len(teile) < 2:
            raise ValueError("Eine Einteilung in Schläge braucht mindestens 2 Schläge.")
        nummern = set()
        for i, t in enumerate(teile, 1):
            if not t.get("name") or not t.get("nummer"):
                raise ValueError(f"Schlag {i}: Bitte Name und Nummer angeben.")
            if t["nummer"] in nummern:
                raise ValueError(f"Die Nummer „{t['nummer']}“ ist bei mehreren Schlägen eingetragen.")
            nummern.add(t["nummer"])
            if t.get("geometrie") and not t.get("flaeche_ha"):
                t["flaeche_ha"] = round(geojson_flaeche_ha(t["geometrie"]), 4)
            if not t.get("flaeche_ha") or t["flaeche_ha"] <= 0:
                raise ValueError(f"Schlag {i}: Bitte eine bewirtschaftete Fläche > 0 angeben.")
        hinweise += schlaege_zuschneiden(eltern, teile)
        summe = round(sum(t["flaeche_ha"] for t in teile), 4)
        if abs(summe - (eltern.flaeche_ha or 0)) > 0.0001:
            hinweise.append(f"Die Schläge ergeben zusammen {summe:.4f} ha, die Parzelle hat {eltern.flaeche_ha:.4f} ha.")
    betroffen = betroffene_eintraege(eltern, jahr, geteilt, ab)

    # 1. Parzelle selbst: im Zeitraum gültig (ungeteilt) oder ruhend (geteilt)
    iv = _abziehen(_inaktiv(eltern), von, bis)
    if geteilt:
        iv.append([von, bis])
    _setze_inaktiv(eltern, iv)

    # 2. bisherige Schläge im Zeitraum herausschneiden
    neue_kopien, weg = [], []
    for s in list(schlag_versionen(eltern)):
        sv, sb = s.gueltig_von or date.min, _bis(s.gueltig_bis)
        if sv > bis or sb < von:
            continue
        nachher = None
        if sb > bis:                                        # Teil nach dem Zeitraum bleibt
            if sv < von:
                nachher = Parzelle(**{f: getattr(s, f) for f in (
                    "name", "nummer", "aktiv", "nutzungsart", "flaeche_ha", "intensitaet", "geo_flaeche_ha", "bff",
                    "geometrie", "bewirtschaftung", "aktuelle_kultur_id", "kultur_start", "bemerkung",
                    "umriss_manuell")}, entstehung="Teilung", gueltig_von=bis + TAG,
                    gueltig_bis=s.gueltig_bis)
                nachher.vorgaenger.append(eltern)
                db.session.add(nachher)
                db.session.flush()
                for art, eid, _d, _t, _p in _eintraege_von(s, bis + TAG, sb):
                    _umhaengen(art, eid, s, nachher)
                neue_kopien.append(nachher)
            else:
                s.gueltig_von = bis + TAG
                continue
        if sv < von:
            s.gueltig_bis = von - TAG
        else:
            weg.append(s)

    # 3. neue Schläge
    neue = []
    if geteilt:
        for t in teile:
            v = t.get("vorlage")
            quelle = v if v is not None else eltern
            s = Parzelle(name=t["name"], nummer=t["nummer"], flaeche_ha=round(t["flaeche_ha"], 4),
                         geometrie=t.get("geometrie") or None, bemerkung=t.get("bemerkung") or None,
                         gueltig_von=von, gueltig_bis=None if bis == ENDE else bis, entstehung="Teilung")
            for f in UEBERNOMMENE_FELDER:
                setattr(s, f, getattr(quelle, f))
            s.aktiv = t.get("aktiv", True)          # False = nicht bewirtschaftet (z. B. abgegeben)
            if s.geometrie:
                s.geo_flaeche_ha = geojson_flaeche_ha(s.geometrie)
                s.umriss_manuell = True
            s.vorgaenger.append(eltern)
            db.session.add(s)
            neue.append(s)
        db.session.flush()

    # 4. betroffene Einträge zuordnen
    for art, eid, datum, _text, alt in betroffen:
        if geteilt:
            idx = zuordnung.get((art, eid))
            if idx is None or not (0 <= idx < len(neue)):
                raise ValueError(f"Bitte für den Eintrag vom {datum_de(datum)} einen Schlag wählen.")
            _umhaengen(art, eid, alt, neue[idx])
        else:
            _umhaengen(art, eid, alt, eltern)

    # 5. ganz ersetzte Schlag-Versionen entfernen (Bodenproben/Kantonsflächen an die Parzelle)
    db.session.flush()
    for s in weg:
        for b in list(s.bodenproben):
            if eltern not in b.parzellen:
                b.parzellen.append(eltern)
        for k in KantonFlaeche.query.filter_by(parzelle_id=s.id).all():
            k.parzelle_id = eltern.id
        if _eintraege_von(s, date.min, date.max):
            raise ValueError(f"„{s.anzeige}“ hat noch Einträge ausserhalb des Zeitraums – bitte melden.")
        s.vorgaenger.clear()
        db.session.delete(s)
    db.session.flush()
    umriss_ergaenzen(eltern)

    if not ParzellenEinteilungJahr.query.filter_by(parzelle_id=eltern.id, jahr=jahr).first():
        db.session.add(ParzellenEinteilungJahr(parzelle_id=eltern.id, jahr=jahr))
    # 6. Nummern im Zeitraum prüfen
    db.session.flush()
    for s in neue:
        for tag in {von, min(bis, date(jahr, 12, 31))}:
            andere = [q for q in Parzelle.query.filter(Parzelle.nummer == s.nummer, Parzelle.id != s.id).all()
                      if q.gueltig_am(tag)]
            if andere:
                raise ValueError(f"Die Nummer „{s.nummer}“ ist {jahr} bereits bei „{andere[0].anzeige}“ vergeben.")
    if not geteilt:
        for tag in {von, min(bis, date(jahr, 12, 31))}:
            andere = [q for q in Parzelle.query.filter(Parzelle.nummer == eltern.nummer, Parzelle.id != eltern.id).all()
                      if q.gueltig_am(tag)]
            if andere:
                raise ValueError(f"Die Nummer „{eltern.nummer}“ ist {jahr} bereits bei „{andere[0].anzeige}“ vergeben.")
    return neue, hinweise


def umriss_ergaenzen(eltern):
    """Eine Parzelle bleibt in allen Jahren mit ihrem festen Umriss bestehen. Hat sie selbst keinen
    (z. B. weil die Kantonsflächen an den Schlägen hängen), wird er gebildet: aus ihren eigenen
    Kantonsflächen, sonst aus den Schlägen einer Einteilung, die alle einen Umriss haben. Danach
    erhält ein einzelner Schlag ohne Umriss den Rest der Parzelle (Parzelle minus die anderen
    Schläge), wenn die Fläche passt. Gibt eine Liste der Änderungen zurück. Committet nicht."""
    from parzellen import geojson_flaeche_ha
    import geometrie_schnitt
    from kantonsflaechen import umriss_aktualisieren, vereinige_geometrien
    eltern = stammparzelle(eltern)
    geaendert = []
    gruppen = {}
    for s in schlag_versionen(eltern):
        gruppen.setdefault((s.gueltig_von, s.gueltig_bis), []).append(s)
    if not eltern.geometrie:
        if KantonFlaeche.query.filter_by(parzelle_id=eltern.id).count():
            umriss_aktualisieren(eltern, erzwingen=True)
        else:
            ganz = [g for g in gruppen.values() if len(g) > 1 and all(s.geometrie for s in g)]
            if ganz:
                eltern.geometrie = vereinige_geometrien([s.geometrie for s in ganz[0]])
                eltern.geo_flaeche_ha = round(geojson_flaeche_ha(eltern.geometrie), 4)
                eltern.umriss_manuell = True
        if eltern.geometrie:
            geaendert.append(f"{eltern.anzeige}: Umriss ergänzt")
    if eltern.geometrie:
        for g in gruppen.values():
            ohne = [s for s in g if not s.geometrie]
            if len(ohne) != 1 or len(g) < 2:
                continue
            rest, m2 = geometrie_schnitt.differenz(eltern.geometrie, *[s.geometrie for s in g if s.geometrie])
            s = ohne[0]
            if rest and s.flaeche_ha and 0.7 <= m2 / 10000 / s.flaeche_ha <= 1.3:
                s.geometrie, s.geo_flaeche_ha, s.umriss_manuell = rest, round(geojson_flaeche_ha(rest), 4), True
                geaendert.append(f"{s.anzeige} ({jahre_text(s)}): Umriss = Rest der Parzelle ({m2 / 10000:.4f} ha)")
    return geaendert


# ================================================================= Seite ====

def register_einteilung(app):
    from flask import render_template, redirect, url_for, request, flash, abort
    from flask_login import login_required
    from parzellen import (karten_features, geojson_normalisieren, geojson_flaeche_ha, _zahl, sortiert)

    def _formular_teile(f, anzahl):
        return [{"name": (f.get(f"name_{i}") or "").strip(), "nummer": (f.get(f"nummer_{i}") or "").strip(),
                 "flaeche_ha": (f.get(f"flaeche_{i}") or "").strip(), "geometrie": f.get(f"geometrie_{i}") or "",
                 "bemerkung": (f.get(f"bemerkung_{i}") or "").strip(),
                 "kultur_id": f.get(f"kultur_{i}", type=int),
                 "bewirtschafter_id": f.get(f"bewirtschafter_{i}", type=int)} for i in range(anzahl)]

    def _vorlage(p, jahr, anzahl=None):
        jetzt = einteilung_am(p, date(jahr, 7, 1))
        quelle = jetzt or einteilung_am(p, date(jahr - 1, 12, 31)) or []
        from jahr import kultur_des_jahres
        teile = [{"name": s.name, "nummer": s.nummer, "flaeche_ha": s.flaeche_ha, "geometrie": s.geometrie or "",
                  "bemerkung": s.bemerkung or "",
                  "kultur_id": (kultur_des_jahres(s, jahr) or kultur_des_jahres(s, jahr - 1) or
                                type("x", (), {"kultur_id": None})).kultur_id,
                  "bewirtschafter_id": next((x.bewirtschafter_id for x in s.bewirtschafter_jahre if x.jahr == jahr),
                                            None)} for s in quelle]
        anzahl = anzahl or max(2, len(teile))
        while len(teile) < anzahl:
            i = len(teile)
            teile.append({"name": f"{p.name} - {i + 1}", "nummer": nummer_vorschlag(p, i), "flaeche_ha": "",
                          "geometrie": "", "bemerkung": "", "kultur_id": None, "bewirtschafter_id": None})
        return teile[:anzahl]

    def _schnitt_vorschau(p, linien_text, alt):
        """Teilt den festen Umriss entlang der gezeichneten Schnittlinien → Vorlage für die Schläge."""
        import json
        import geometrie_schnitt
        try:
            linien = [l for l in json.loads(linien_text or "[]") if len(l) >= 2]
        except ValueError:
            linien = []
        if not p.geometrie:
            flash("Die Parzelle hat keinen Umriss – Schnittlinien gehen nur mit Umriss.", "error")
            return {}
        if not linien:                      # alle Linien gelöscht → Grenzen der Schläge leeren
            return {"teile": [dict(t, geometrie="", flaeche_ha="") for t in alt]}
        stuecke = geometrie_schnitt.teilen_mit_linien(p.geometrie, linien)
        if len(stuecke) < 2:
            flash("Die Linien schneiden die Parzelle nicht ganz durch – bitte über den Rand hinaus zeichnen.",
                  "warning")
            return {}
        geo_ha = [geojson_flaeche_ha(g) for g, _m2 in stuecke]
        # bewirtschaftete Fläche der Parzelle im Verhältnis der Teilflächen verteilen
        soll, summe = p.flaeche_ha or sum(geo_ha), sum(geo_ha)
        ha = [round(x * soll / summe, 4) for x in geo_ha]
        gross = ha.index(max(ha))
        ha[gross] = round(ha[gross] + round(soll, 4) - round(sum(ha), 4), 4)
        teile = []
        for i, (g, _m2) in enumerate(stuecke):
            v = alt[i] if i < len(alt) else {}
            teile.append({"name": v.get("name") or f"{p.name} - {i + 1}",
                          "nummer": v.get("nummer") or nummer_vorschlag(p, i),
                          "flaeche_ha": f"{ha[i]:.4f}", "geometrie": g, "bemerkung": v.get("bemerkung") or "",
                          "kultur_id": v.get("kultur_id"), "bewirtschafter_id": v.get("bewirtschafter_id")})
        return {"teile": teile, "anzahl": len(teile), "modus": "neu"}

    @app.route("/parzellen/<int:pid>/einteilung/<int:jahr>", methods=["GET", "POST"])
    @login_required
    def parzelle_einteilung(pid, jahr):
        p = db.session.get(Parzelle, pid) or abort(404)
        p = stammparzelle(p)
        jetzt = einteilung_im_jahr(p, jahr)
        f = request.form
        modus = f.get("modus") or request.args.get("modus") or ("neu" if jetzt else "ungeteilt")
        anzahl = max(2, min(20, int(f.get("anzahl") or request.args.get("anzahl") or 0) or max(2, len(jetzt or []))))
        teile_roh = _formular_teile(f, anzahl) if request.method == "POST" and f.get("name_0") is not None \
            else _vorlage(p, jahr, anzahl)
        # Beginn der Einteilung (Wunsch 13.12.2026: Gerste im September 2026 gesät → schon 2026 teilen)
        ab_fehler = None
        try:
            ab = date.fromisoformat(f.get("ab")) if f.get("ab") else standard_beginn(p, jahr)
            zeitraum = zeitraum_fuer_jahr(p, jahr, ab)
        except ValueError as e:
            ab_fehler, ab = str(e), standard_beginn(p, jahr)
            zeitraum = zeitraum_fuer_jahr(p, jahr, ab)
        kontext = dict(p=p, jahr=jahr, jetzt=jetzt, modus=modus, anzahl=anzahl, teile=teile_roh, ab=ab,
                       vorjahr=einteilung_am(p, date(jahr - 1, 12, 31)), karte=karten_features([p]),
                       zeitraum=zeitraum, ende=ENDE, betroffen=None, zuordnung={},
                       linien=f.get("linien") or "", erweitert=bool(f.get("erweitert")))
        if f.get("aktion") == "schnitt":
            kontext.update(_schnitt_vorschau(p, f.get("linien"), teile_roh))
            return render_template("parzelle_einteilung.html", **kontext)
        if request.method == "GET" or f.get("aktion") in ("anzahl", "beginn"):
            return render_template("parzelle_einteilung.html", **kontext)
        if ab_fehler:
            flash(ab_fehler, "error")
            return render_template("parzelle_einteilung.html", **kontext)
        try:
            if modus == "ungeteilt":
                teile = None
            elif modus == "vorjahr":
                teile = vorjahr_teile(p, jahr)
            else:
                teile = []
                for i, t in enumerate(teile_roh, 1):
                    geo = geojson_normalisieren(t["geometrie"])
                    teile.append({"name": t["name"], "nummer": t["nummer"],
                                  "flaeche_ha": _zahl(t["flaeche_ha"], f"Fläche Schlag {i}") or
                                  (geojson_flaeche_ha(geo) if geo else None),
                                  "geometrie": geo, "bemerkung": t["bemerkung"], "kultur_id": t.get("kultur_id"),
                                  "bewirtschafter_id": t.get("bewirtschafter_id")})
            geteilt = teile is not None
            betroffen = betroffene_eintraege(p, jahr, geteilt, ab)
            zuordnung = {}
            for art, eid, _d, _t, alt in betroffen:
                wert = f.get(f"z_{art}_{eid}")
                if wert not in (None, ""):
                    zuordnung[(art, eid)] = int(wert)
                elif geteilt:     # Vorschlag: Schlag mit gleicher Nummer, sonst der erste
                    zuordnung[(art, eid)] = next((i for i, t in enumerate(teile) if t["nummer"] == alt.nummer), 0)
            if betroffen and f.get("bestaetigt") != "1":
                kontext.update(betroffen=betroffen, zuordnung=zuordnung, neue_namen=[
                    f"{t['nummer']} {t['name']}" for t in (teile or [])])
                return render_template("parzelle_einteilung.html", **kontext)
            neue, hinweise = einteilung_setzen(p, jahr, teile, zuordnung, ab)
            from models import Bewirtschafter
            import bewirtschafter as bw_modul
            for t, s in zip(teile or [], neue):
                if t.get("bewirtschafter_id"):
                    bw_modul.setzen(s, jahr, db.session.get(Bewirtschafter, t["bewirtschafter_id"]))
                if t.get("kultur_id"):
                    db.session.add(ParzellenKulturJahr(parzelle_id=s.id, jahr=jahr, kultur_id=t["kultur_id"],
                                                       quelle="Einteilung"))
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "error")
            return render_template("parzelle_einteilung.html", **kontext)
        db.session.commit()
        for h in hinweise:
            flash(h, "warning")
        bis = kontext["zeitraum"][1]
        gilt = f"{jahr}" if bis.year == jahr else (f"{jahr}–{bis.year}" if bis != ENDE else f"ab {jahr}")
        if kontext["zeitraum"][0] != date(jahr, 1, 1):
            gilt += f" (ab {kontext['zeitraum'][0]:%d.%m.%Y})"
        flash(f"Einteilung {gilt} gespeichert: " + (", ".join(s.anzeige for s in neue) if neue else "ungeteilt") + ".",
              "success")
        import jahr as jahr_modul
        from flask import session
        session["jahr"] = jahr
        return redirect(url_for("parzelle_detail", pid=p.id) + "#einteilung")

    app.jinja_env.globals.update(einteilung_im_jahr=einteilung_im_jahr, stammparzelle=stammparzelle,
                                 hat_einteilungen=lambda p: bool(schlag_versionen(p)),
                                 status_im_jahr=status_im_jahr, ist_aufgegeben=ist_aufgegeben,
                                 jahre_text=jahre_text)
