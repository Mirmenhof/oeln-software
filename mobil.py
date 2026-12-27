"""Handy-Eingabe für Arbeiten (/mobil).

Eine einfache, einspaltige Seite mit grossen Knöpfen: Art → Parzelle(n) → Datum/Person/Maschine →
Angaben → Zusammenfassung → Speichern. Gespeichert wird über die bestehenden Prüf- und
Speicherfunktionen (vorgang_aus_form bzw. die Formular-Funktionen der Behandlungen und Düngungen),
nichts davon ist hier doppelt. Düngung und Pflanzenschutz werden pro Parzelle ein Eintrag
(die Tabellen kennen nur eine Parzelle), Saat/Ernte/Bodenbearbeitung/Pflege ein Eintrag für alle.
"""
import ipaddress
import json
import socket
from datetime import date

from werkzeug.datastructures import MultiDict

from extensions import db
from models import (
    Arbeitsvorgang, Duengemittel, Duengung, Kultur, Maschine, Mitarbeiter, Parzelle,
    Pflanzenschutzmittel, PsmBehandlung,
)

ARTEN = (  # (Knopf, interne Art)
    ("Düngung", "Düngung"), ("Pflanzenschutz", "Pflanzenschutz"), ("Saat", "Aussaat"),
    ("Ernte", "Ernte"), ("Bodenbearbeitung", "Bodenbearbeitung"), ("Pflege", "Pflege"),
)
_GESENDET = {}          # Eintrags-Kennung → Meldung: doppeltes Senden (Funkloch) nicht doppelt speichern


# ------------------------------------------------------------ Parzellen --

def parzellen_am(tag):
    """Bewirtschaftete Parzellen/Schläge für die Handy-Auswahl: alle, die im Jahr des Tages oder im
    kommenden Jahr gelten (auch unterjährig geteilte und erst nächstes Jahr gültige Schläge,
    Wunsch 17.12.2026). Eine geteilte Stammparzelle fehlt nur, wenn sie in beiden Jahren
    über ihre Schläge läuft. Was am Tag selbst nicht gilt, bekommt einen Hinweis (ab/bis)."""
    from datetime import date as _d
    import jahr as jahr_modul
    import parzellen as pm
    import einteilung
    jahre = (tag.year, tag.year + 1)
    von, bis = _d(tag.year, 1, 1), _d(tag.year + 1, 12, 31)
    kandidaten = pm.sortiert(Parzelle.query.filter(
        db.or_(Parzelle.gueltig_von.is_(None), Parzelle.gueltig_von <= bis),
        db.or_(Parzelle.gueltig_bis.is_(None), Parzelle.gueltig_bis >= von)).all())
    liste = []
    for p in kandidaten:
        p_jahre = [j for j in jahre
                   if (p.gueltig_von or _d.min) <= _d(j, 12, 31) and (p.gueltig_bis or _d.max) >= _d(j, 1, 1)]
        p_jahre = [j for j in p_jahre if jahr_modul.bewirtschaftet(p, j) and not pm.stammparzelle_geteilt(p, j)]
        if not p_jahre:
            continue
        heute_gueltig = p.gueltig_am(tag)
        jahr = tag.year if heute_gueltig and tag.year in p_jahre else p_jahre[0]
        hinweis = ""
        if pm.stammparzelle_geteilt(p, tag.year) and tag.year not in p_jahre:
            hinweis = f"dieses Jahr in Schläge geteilt, ganz wieder ab {p_jahre[0]}"
        elif not heute_gueltig:
            if p.gueltig_von and p.gueltig_von > tag:
                hinweis = f"gilt ab {pm.datum_de(p.gueltig_von)}"
            elif p.gueltig_bis and p.gueltig_bis < tag:
                hinweis = f"galt bis {pm.datum_de(p.gueltig_bis)}"
            else:
                hinweis = "am Datum nicht gültig"
        elif tag.year not in p_jahre:
            hinweis = f"bewirtschaftet ab {p_jahre[0]}"
        st = einteilung.stammparzelle(p)
        k = jahr_modul.kultur_text(p, jahr)
        lk, ls = kultur_sorte_am(p, tag)
        # Kultur für die Auswahl der Mittel: laufende Kultur am Tag, bei Obst, Wiesen usw. die Dauerkultur
        fk = lk or (p.aktuelle_kultur if jahr_modul.ist_dauerkultur(p) else None)
        liste.append({"id": p.id, "nr": p.nummer or "", "name": p.name, "ha": round(p.flaeche_ha or 0, 4),
                      "kultur": k["haupt"] if isinstance(k["haupt"], str) else ", ".join(k["haupt"]),
                      "laufend": (lk.name + (f" ({ls.name})" if ls else "")) if lk else "",
                      "kid": fk.id if fk else None, "stamm": st.id, "grenze": bool(p.geometrie), "hinweis": hinweis})
    return liste


def parzellen_am_punkt(tag, lon, lat):
    """IDs der Parzellen/Schläge des Tages, in denen der Punkt liegt (Schläge ohne eigene Grenze:
    alle Schläge der Parzelle, in deren Umriss der Punkt liegt)."""
    import kantonsflaechen
    liste = parzellen_am(tag)
    treffer = []
    for x in liste:
        p = db.session.get(Parzelle, x["id"])
        geo = p.geometrie
        if not geo and x["stamm"] != p.id:
            geo = db.session.get(Parzelle, x["stamm"]).geometrie
        try:
            if geo and kantonsflaechen.punkt_in(geo, lon, lat):
                treffer.append(x["id"])
        except Exception:
            continue
    return treffer


def kultur_sorte_am(p, tag):
    """(Kultur, Sorte) der Parzelle am Tag (laufende Hauptkultur), sonst (None, None)."""
    from arbeitsvorgaenge import kultur_perioden
    try:
        for x in kultur_perioden(p):
            if x["zwischen"] or x.get("rolle") == "Schlag" or not x.get("von"):
                continue
            if x["von"] <= tag and (x["bis"] is None or tag <= x["bis"]):
                return x["kultur"], x.get("sorte")
    except Exception:
        return None, None
    return None, None


def kultur_am(p, tag):
    """Kultur der Parzelle am Tag (laufende Hauptkultur), sonst None."""
    return kultur_sorte_am(p, tag)[0]


# ------------------------------------------------------------ Auswahl ----

def _nach_letzter_verwendung(modell, eintrag_modell, fk, benutzer_id=None):
    """Produkte/Maschinen: zuerst die «eigenen» (von diesem Benutzer verwendet, zuletzt verwendete
    zuerst), dann die von anderen verwendeten, dann der Rest alphabetisch.
    Gibt (Liste, Menge der hervorgehobenen IDs) zurück: die eigenen, oder, wenn der Benutzer
    noch nichts erfasst hat, alle schon verwendeten."""
    spalte = getattr(eintrag_modell, fk)
    def zuletzt(nur_benutzer):
        q = db.session.query(spalte, db.func.max(eintrag_modell.datum)).filter(spalte.isnot(None))
        if nur_benutzer:
            q = q.filter(eintrag_modell.mitarbeiter_id == benutzer_id)
        return dict(q.group_by(spalte).all())
    alle_zuletzt = zuletzt(False)
    eigen_zuletzt = zuletzt(True) if benutzer_id else {}
    alle = modell.query.order_by(modell.name).all()
    eigen = sorted((m for m in alle if m.id in eigen_zuletzt), key=lambda m: eigen_zuletzt[m.id], reverse=True)
    andere = sorted((m for m in alle if m.id in alle_zuletzt and m.id not in eigen_zuletzt),
                    key=lambda m: alle_zuletzt[m.id], reverse=True)
    rest = [m for m in alle if m.id not in alle_zuletzt]
    hervor = {m.id for m in eigen} if eigen else {m.id for m in andere}
    return eigen + andere + rest, hervor


def ist_blattduenger_mittel(dm):
    """Blattdünger (gleiche Regel wie eintrag_tabellen.ist_blattduenger)."""
    return dm is not None and dm.typ == "Blattdünger"


def auswahl_daten(benutzer_id=None):
    from arbeitsvorgaenge import ARBEIT_VORSCHLAEGE, EINHEIT_VORSCHLAEGE
    dm, dm_benutzt = _nach_letzter_verwendung(Duengemittel, Duengung, "duengemittel_id", benutzer_id)
    psm, psm_benutzt = _nach_letzter_verwendung(Pflanzenschutzmittel, PsmBehandlung, "psm_id", benutzer_id)
    dm, psm = [m for m in dm if m.aktiv], [m for m in psm if m.aktiv]
    ma, ma_eigen = _nach_letzter_verwendung(Maschine, Arbeitsvorgang, "maschine_id", benutzer_id)
    kulturen = Kultur.query.order_by(Kultur.name).all()
    # nur Mittel anbieten, die für die Kultur zugelassen sind (Wunsch 26.12.2026)
    import zulassung_kulturen
    zugelassen, zugeordnet, fristen = zulassung_kulturen.tabelle(psm, kulturen)
    return {
        "arten": [a for a, _i in ARTEN],
        "mitarbeiter": [{"id": m.id, "name": m.voller_name}
                        for m in Mitarbeiter.query.filter_by(aktiv=True).order_by(Mitarbeiter.vorname).all()],
        "maschinen": [{"id": m.id, "name": m.name, "eigen": m.id in ma_eigen,
                       "duengung": bool(m.fuer_duengung), "psm": bool(m.fuer_psm)} for m in ma],
        "kulturen": [{"id": k.id, "name": k.name, "zugeordnet": k.id in zugeordnet,
                      "sorten": [{"id": s.id, "name": s.name} for s in sorted(k.sorten, key=lambda s: s.name)]
                      if hasattr(k, "sorten") else []} for k in kulturen],
        "duenger": [{"id": m.id, "name": m.name, "einheit": m.lagereinheit or "kg", "typ": m.typ,
                     "zuletzt": m.id in dm_benutzt} for m in dm],
        # Blattdünger werden mit der Spritze ausgebracht: zusätzlich Auswahl beim Pflanzenschutz
        # (Kennung «d<ID>», gespeichert als Düngung; Wunsch 17.12.2026)
        "psm": [{"id": m.id, "name": m.name, "einheit": m.lagereinheit or "l",
                 "empfohlen": (f"{m.konzentration_empfohlen:g} {m.konzentration_einheit or ''}".strip()
                               if m.konzentration_empfohlen else ""),
                 "status": m.bewilligung_status, "zuletzt": m.id in psm_benutzt, "kult": zugelassen[m.id],
                 "kult_bis": {k: t.isoformat() for k, t in fristen.get(m.id, {}).items()},
                 "nummer": bool(m.zulassungsnummer),
                 "bis": m.ablaufdatum_bewilligung.isoformat() if m.ablaufdatum_bewilligung else ""} for m in psm]
               + [{"id": f"d{m.id}", "name": m.name, "einheit": m.lagereinheit or "l", "typ": "Blattdünger",
                   "zuletzt": m.id in dm_benutzt} for m in dm if ist_blattduenger_mittel(m)],
        "arbeit": {"Saat": list(ARBEIT_VORSCHLAEGE.get("Aussaat", ())),
                   "Ernte": list(ARBEIT_VORSCHLAEGE.get("Ernte", ())),
                   "Bodenbearbeitung": list(ARBEIT_VORSCHLAEGE.get("Bodenbearbeitung", ())),
                   "Pflege": list(ARBEIT_VORSCHLAEGE.get("Pflege", ()))},
        "einheiten": {"Saat": list(EINHEIT_VORSCHLAEGE["Aussaat"]), "Ernte": list(EINHEIT_VORSCHLAEGE["Ernte"])},
    }


def letzte_eintraege(anzahl=15):
    """Zuletzt erfasste Einträge (alle Arten), neueste zuerst."""
    from flask import url_for
    import parzellen as pm
    zeilen = []
    for a in Arbeitsvorgang.query.order_by(Arbeitsvorgang.erstellt_am.desc(), Arbeitsvorgang.id.desc()).limit(anzahl):
        zeilen.append({"zeit": a.erstellt_am, "datum": pm.datum_de(a.datum), "art": "Saat" if a.art == "Aussaat" else a.art,
                       "text": " · ".join(x for x in (a.kultur.name if a.kultur else "", a.arbeit or "",
                                                       (f"{a.menge:g} {a.einheit or ''}" if a.menge is not None else "")) if x),
                       "parzellen": ", ".join(p.nummer or p.name for p in a.parzellen),
                       "person": a.mitarbeiter.voller_name if a.mitarbeiter else "",
                       "bearbeiten": url_for("arbeitsvorgang_bearbeiten", aid=a.id),
                       "loeschen": url_for("arbeitsvorgang_loeschen", aid=a.id)})
    for b in PsmBehandlung.query.order_by(PsmBehandlung.erstellt_am.desc(), PsmBehandlung.id.desc()).limit(anzahl):
        zeilen.append({"zeit": b.erstellt_am, "datum": pm.datum_de(b.datum), "art": "Pflanzenschutz",
                       "text": f"{b.psm.name} · {b.dosis_pro_ha or 0:g} {b.psm.lagereinheit or 'l'}/ha",
                       "parzellen": (b.parzelle.nummer or b.parzelle.name) if b.parzelle else "",
                       "person": b.mitarbeiter.voller_name if b.mitarbeiter else "",
                       "bearbeiten": url_for("behandlung_bearbeiten", bid=b.id),
                       "loeschen": url_for("behandlung_loeschen", bid=b.id)})
    for d in Duengung.query.order_by(Duengung.erstellt_am.desc(), Duengung.id.desc()).limit(anzahl):
        zeilen.append({"zeit": d.erstellt_am, "datum": pm.datum_de(d.datum), "art": "Düngung",
                       "text": f"{d.duengemittel.name} · {d.menge_pro_ha or 0:g} {d.duengemittel.lagereinheit or 'kg'}/ha",
                       "parzellen": (d.parzelle.nummer or d.parzelle.name) if d.parzelle else "",
                       "person": d.mitarbeiter.voller_name if d.mitarbeiter else "",
                       "bearbeiten": url_for("duengung_bearbeiten", did=d.id),
                       "loeschen": url_for("duengung_loeschen", did=d.id)})
    zeilen.sort(key=lambda z: z["zeit"] or date.min, reverse=True)
    for z in zeilen:
        z.pop("zeit")
    return zeilen[:anzahl]


# ------------------------------------------------------------ Speichern --

def _mittel_eintraege(app, ids, tag, flaeche, mittel, psm, person, benutzer_id, bemerkung):
    """Düngungen bzw. Behandlungen für alle Parzellen und Mittel (noch nicht gespeichert).
    mittel: [(produkt_id, pro_ha)], beim Pflanzenschutz «d<ID>» = Blattdünger. Gibt (Liste, Fehler) zurück."""
    formulare = app.extensions["lager_formulare"]
    neue = []
    for pid in ids:
        p = db.session.get(Parzelle, int(pid))
        if p is None:
            return None, "Unbekannte Parzelle gewählt."
        k = kultur_am(p, tag)
        for produkt_id, pro_ha in mittel:
            als_psm = psm and not produkt_id.startswith("d")      # «d<ID>» = Blattdünger in der Mischung
            produkt_id = produkt_id[1:] if produkt_id.startswith("d") else produkt_id
            form = MultiDict({
                "datum": tag.isoformat(), ("psm_id" if als_psm else "duengemittel_id"): produkt_id,
                "parzelle_id": pid, "kultur_id": str(k.id) if k else "", "flaeche_ha": flaeche,
                ("dosis_pro_ha" if als_psm else "menge_pro_ha"): pro_ha, "menge": "",
                "bemerkung": bemerkung,
            })
            try:
                daten = formulare["behandlung" if als_psm else "duengung"](form)
            except ValueError as e:
                return None, f"{p.nummer or p.name}: {e}"
            daten["mitarbeiter_id"] = int(person) if person.isdigit() else benutzer_id
            neue.append(PsmBehandlung(**daten) if als_psm else Duengung(**daten))
    return neue, None


def speichern(f, app, benutzer_id):
    """Speichert die Handy-Eingabe. Gibt (Meldung, None) oder (None, Fehler) zurück. Alles oder nichts."""
    from datetime import date as _d
    from arbeitsvorgaenge import vorgang_aus_form, kultur_uebernehmen
    from lager import sync_verbrauch_behandlung, sync_verbrauch_duengung
    import parzellen as pm
    knopf = f.get("art", "")
    art = dict(ARTEN).get(knopf)
    if not art:
        return None, "Bitte zuerst die Art der Arbeit wählen."
    ids = [x for x in f.getlist("parzellen") if x.isdigit()]
    if not ids:
        return None, "Bitte mindestens eine Parzelle wählen."
    from datum_pruefung import datum_lesen
    try:
        tag = datum_lesen(f.get("datum"), "Datum")
    except ValueError as e:
        return None, str(e)
    person = f.get("mitarbeiter_id") or str(benutzer_id)
    flaeche = (f.get("flaeche_ha") or "").strip() if len(ids) == 1 else ""
    # Maschine: aus der Liste oder frei eingetippt (Wunsch 17.12.2026). Frei eingetippte und alle
    # Maschinen bei Düngung/Pflanzenschutz (dort gibt es kein Maschinenfeld) kommen als
    # «Maschine: …» in die Bemerkung, wie beim Import; die Tabellen zeigen sie so an.
    maschine_frei = (f.get("maschine_frei") or "").strip()[:80]
    maschine_id = f.get("maschine_id", "") if not maschine_frei else ""
    maschine_text = maschine_frei
    if not maschine_text and maschine_id.isdigit() and art in ("Düngung", "Pflanzenschutz"):
        m = db.session.get(Maschine, int(maschine_id))
        maschine_text = m.name if m else ""
    bemerkung = " · ".join(x for x in ((f"Maschine: {maschine_text}" if maschine_text else ""),
                                       (f.get("bemerkung") or "").strip()) if x)

    if art in ("Düngung", "Pflanzenschutz"):
        psm = art == "Pflanzenschutz"
        # mehrere Mittel in einem Durchgang (Tankmischung): produkt_id/pro_ha wiederholt
        mittel = [(m, _zahl_text(d)) for m, d in zip(f.getlist("produkt_id"), f.getlist("pro_ha")) if m or d]
        if not mittel:
            return None, f"Bitte das {'Pflanzenschutzmittel' if psm else 'Düngemittel'} wählen."
        if len({m for m, _ in mittel}) != len(mittel):
            return None, "Ein Mittel ist doppelt in der Tankmischung."
        if any(m.startswith("frei:") for m, _ in mittel):
            return offen_speichern(knopf, art, tag, ids, flaeche, mittel, person, benutzer_id, bemerkung)
        neue, fehler = _mittel_eintraege(app, ids, tag, flaeche, mittel, psm, person, benutzer_id, bemerkung)
        if fehler:
            return None, fehler
        for x in neue:
            db.session.add(x)
        db.session.flush()
        for x in neue:
            (sync_verbrauch_behandlung if isinstance(x, PsmBehandlung) else sync_verbrauch_duengung)(x)
        plan = [x for x in f.getlist("plan") if x]
        if plan:
            # aus der Planung übernommen: auf diesen Parzellen als erledigt markieren (Wunsch 25.12.2026)
            import planung
            planung.erledigt_markieren(plan, ids, tag)
        db.session.commit()
        teile = []
        for i in range(len(mittel)):
            liste = neue[i::len(mittel)]
            x = liste[0]
            ist_psm = isinstance(x, PsmBehandlung)
            produkt = x.psm.name if ist_psm else x.duengemittel.name
            einheit = (x.psm.lagereinheit or "l") if ist_psm else (x.duengemittel.lagereinheit or "kg")
            teile.append(f"{produkt} total {sum(y.menge for y in liste):,.2f}".replace(",", "'") + f" {einheit}")
        art_text = "Tankmischung" if psm and len(mittel) > 1 else knopf
        return f"{art_text} gespeichert auf {len(ids)} Parzelle(n): {'; '.join(teile)}.", None

    form = MultiDict([("datum", tag.isoformat()), ("flaeche_ha", flaeche), ("mitarbeiter_id", person),
                      ("maschine_id", maschine_id), ("arbeit", f.get("arbeit", "")),
                      ("bemerkung", bemerkung)] + [("parzellen", x) for x in ids])
    if art in ("Aussaat", "Ernte"):
        form.update({"kultur_id": f.get("kultur_id", ""), "sorte_id": f.get("sorte_id", ""),
                     "menge": f.get("menge", ""), "einheit": f.get("einheit", "")})
    if art == "Ernte" and not f.get("kultur_id"):
        # Ernte: Kultur und Sorte aus der Saat (laufende Kultur der Parzellen am Tag), Wunsch 17.12.2026
        paare = {kultur_sorte_am(db.session.get(Parzelle, int(x)), tag) for x in ids}
        kulturen = {k for k, _s in paare if k is not None}
        if len(kulturen) == 1:
            form["kultur_id"] = str(next(iter(kulturen)).id)
            sorten = {s for _k, s in paare}
            if len(sorten) == 1 and next(iter(sorten)) is not None:
                form["sorte_id"] = str(next(iter(sorten)).id)
    if art == "Aussaat":
        form["kultur_setzen"] = "1"
    if art == "Ernte" and f.get("kultur_abschliessen") == "1":
        form["kultur_abschliessen"] = "1"
    if art == "Bodenbearbeitung":
        form["tiefe_cm"] = f.get("tiefe_cm", "")
    werte, gewaehlt, fehler = vorgang_aus_form(form, art)
    if fehler:
        return None, fehler
    # Maschine bringt im gleichen Durchgang Dünger bzw. Pflanzenschutz aus (Wunsch 24.12.2026):
    # zusätzlich Düngung/Behandlung auf den gleichen Parzellen speichern
    zusatz = []
    m = db.session.get(Maschine, int(maschine_id)) if maschine_id.isdigit() else None
    for feld, erlaubt, als_psm, wort in (("zusatz_duenger", m is not None and m.fuer_duengung, False, "Dünger"),
                                         ("zusatz_psm", m is not None and m.fuer_psm, True, "Pflanzenschutzmittel")):
        pid_mittel = (f.get(f"{feld}_id") or "").strip()
        if not (erlaubt and pid_mittel):
            continue
        pro_ha = _zahl_text(f.get(f"{feld}_proha"))
        if not pro_ha:
            return None, f"Bitte die Menge pro ha für den {wort} angeben."
        bem = " · ".join(x for x in (f"Maschine: {m.name}", f"mit {knopf}", (f.get("bemerkung") or "").strip()) if x)
        neue, fehler = _mittel_eintraege(app, ids, tag, flaeche, [(pid_mittel, pro_ha)], als_psm, person,
                                         benutzer_id, bem)
        if fehler:
            return None, fehler
        zusatz += neue
    a = Arbeitsvorgang(**werte["_daten"])
    a.parzellen = gewaehlt
    db.session.add(a)
    for x in zusatz:
        db.session.add(x)
    db.session.flush()
    for x in zusatz:
        (sync_verbrauch_behandlung if isinstance(x, PsmBehandlung) else sync_verbrauch_duengung)(x)
    meldung = kultur_uebernehmen(a, werte)
    db.session.commit()
    dazu = ""
    if zusatz:
        namen = list(dict.fromkeys((x.psm.name if isinstance(x, PsmBehandlung) else x.duengemittel.name) for x in zusatz))
        dazu = f" Dazu gespeichert: {', '.join(namen)}."
    return (f"{knopf} vom {pm.datum_de(a.datum)} gespeichert ({', '.join(p.nummer or p.name for p in gewaehlt)})."
            + dazu + (f" {meldung}" if meldung else "")), None


def _zahl_text(t):
    """«1l», «0,5 kg/ha» → «1», «0.5» (Einheit hinter der Zahl ist erlaubt); sonst unverändert."""
    import re
    roh = (t or "").replace("'", "").replace(" ", "").replace(",", ".")
    m = re.match(r"^-?(\d+(\.\d*)?|\.\d+)", roh)
    return m.group(0) if m else (t or "")


def offen_speichern(knopf, art, tag, ids, flaeche, mittel, person, benutzer_id, bemerkung):
    """Mittel fehlt in den Stammdaten: Eintrag als «offen» ablegen, am PC fertig erfassen."""
    from models import MobilOffen
    psm = art == "Pflanzenschutz"
    modell = Pflanzenschutzmittel if psm else Duengemittel
    liste = []
    for produkt_id, pro_ha in mittel:
        if not (pro_ha or "").strip():
            return None, "Bitte die Menge pro ha angeben."
        try:
            float(pro_ha.replace(",", ".").replace("'", ""))
        except ValueError:
            return None, f"Menge pro ha «{pro_ha}» ist keine Zahl."
        if produkt_id.startswith("frei:"):
            name = produkt_id[5:].strip()[:120]
            if not name:
                return None, "Bitte den Namen des Mittels eintippen."
            liste.append({"id": None, "name": name, "pro_ha": pro_ha})
        elif psm and produkt_id.startswith("d") and produkt_id[1:].isdigit():
            m = db.session.get(Duengemittel, int(produkt_id[1:]))
            if m is None:
                return None, "Unbekanntes Mittel gewählt."
            liste.append({"id": m.id, "name": m.name, "pro_ha": pro_ha, "duenger": True})
        else:
            m = db.session.get(modell, int(produkt_id)) if produkt_id.isdigit() else None
            if m is None:
                return None, "Unbekanntes Mittel gewählt."
            liste.append({"id": m.id, "name": m.name, "pro_ha": pro_ha})
    for pid in ids:
        if db.session.get(Parzelle, int(pid)) is None:
            return None, "Unbekannte Parzelle gewählt."
    o = MobilOffen(art=art, datum=tag, parzellen_ids=",".join(ids), flaeche_ha=flaeche or None,
                   mittel_json=json.dumps(liste, ensure_ascii=False), bemerkung=bemerkung or None,
                   mitarbeiter_id=int(person) if str(person).isdigit() else benutzer_id)
    db.session.add(o)
    db.session.commit()
    neu = ", ".join(m["name"] for m in liste if m["id"] is None)
    return (f"{knopf} als offener Eintrag gespeichert ({len(ids)} Parzelle(n)). «{neu}» ist noch nicht "
            f"in den Stammdaten: bitte am PC auf der Übersicht fertig erfassen."), None


def unbekannte_maschinen(tage=400):
    """Frei eingetippte Maschinennamen (Bemerkung «Maschine: …»), die es in den Stammdaten nicht gibt:
    [(Name, [Einträge mit Datum, Art, Parzelle, Link])]."""
    from datetime import timedelta
    from flask import url_for
    from eintrag_tabellen import bemerkung_felder
    def norm(t):     # «maismulchsaemaschine» = «Maismulchsämaschine» (Umlaute, Gross/Klein, Leerzeichen)
        t = (t or "").strip().lower()
        for x, y in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), (" ", ""), ("-", "")):
            t = t.replace(x, y)
        return t
    bekannt = {norm(m.name) for m in Maschine.query.all()}
    ab = date.today() - timedelta(days=tage)
    namen = {}
    for modell in (Arbeitsvorgang, Duengung, PsmBehandlung):
        q = modell.query.filter(modell.datum >= ab, modell.bemerkung.like("%Maschine:%"))
        if modell is Arbeitsvorgang:
            q = q.filter(Arbeitsvorgang.maschine_id.is_(None))
        for x in q.all():
            n = (bemerkung_felder(x.bemerkung).get("Maschine") or "").strip()
            if n and norm(n) not in bekannt:
                # die Einträge selbst mitgeben, damit man sie von der Übersicht aus findet (Wunsch 20.12.2026)
                if modell is Arbeitsvorgang:
                    art, url = x.art or "Arbeit", url_for("arbeitsvorgang_bearbeiten", aid=x.id)
                    parz = ", ".join(p.anzeige for p in x.parzellen)
                elif modell is Duengung:
                    art, url = "Düngung", url_for("duengung_bearbeiten", did=x.id)
                    parz = x.parzelle.anzeige if x.parzelle else ""
                else:
                    art, url = "Pflanzenschutz", url_for("behandlung_bearbeiten", bid=x.id)
                    parz = x.parzelle.anzeige if x.parzelle else ""
                namen.setdefault(n, []).append({"datum": x.datum, "art": art, "parzelle": parz, "url": url})
    return [(n, sorted(e, key=lambda z: z["datum"])) for n, e in sorted(namen.items())]


def offene_eintraege():
    """Offene Handy-Einträge für die Übersicht, mit allem für die Links zum Fertig-Erfassen."""
    from models import MobilOffen
    import parzellen as pm
    zeilen = []
    for o in MobilOffen.query.filter_by(erledigt=False).order_by(MobilOffen.datum, MobilOffen.id).all():
        psm = o.art == "Pflanzenschutz"
        modell = Pflanzenschutzmittel if psm else Duengemittel
        mittel = []
        for m in json.loads(o.mittel_json or "[]"):
            mod = Duengemittel if m.get("duenger") else modell
            vorhanden = db.session.get(mod, m["id"]) if m.get("id") else \
                mod.query.filter(db.func.lower(mod.name) == m["name"].lower()).first()
            mittel.append({"name": m["name"], "pro_ha": m["pro_ha"], "neu": not m.get("id"),
                           "id": vorhanden.id if vorhanden else None, "duenger": bool(m.get("duenger"))})
        parzellen = []
        for pid in (o.parzellen_ids or "").split(","):
            p = db.session.get(Parzelle, int(pid)) if pid.isdigit() else None
            if p is not None:
                k = kultur_am(p, o.datum)
                parzellen.append({"id": p.id, "text": f"{p.nummer or ''} {p.name}".strip(),
                                  "kultur_id": k.id if k else ""})
        zeilen.append({"o": o, "psm": psm, "datum": pm.datum_de(o.datum), "mittel": mittel,
                       "parzellen": parzellen, "person": o.mitarbeiter.voller_name if o.mitarbeiter else ""})
    return zeilen


# ------------------------------------------------------------ Netzwerk ---

def lan_adressen():
    """Private IPv4-Adressen dieses Rechners (für die Handy-Adresse)."""
    gefunden = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))           # sendet nichts, wählt nur die Schnittstelle
        gefunden.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            gefunden.append(info[4][0])
    except OSError:
        pass
    ok = []
    for a in gefunden:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.is_private and not ip.is_loopback and not ip.is_link_local and a not in ok:
            ok.append(a)
    return ok


# ------------------------------------------------------------ Routen -----

def register_mobil(app):
    import os
    from flask import render_template, request, jsonify, send_from_directory, url_for, current_app
    from flask_login import login_required, current_user

    @app.route("/mobil")
    @login_required
    def mobil():
        from flask import session
        session.pop("volle_ansicht", None)      # nächster Aufruf der Startseite auf dem Handy: wieder hierher
        heute = date.today()
        return render_template("mobil.html", heute=heute.isoformat(),
                               daten=auswahl_daten(current_user.id), parzellen=parzellen_am(heute),
                               letzte=letzte_eintraege(), ich=current_user.id)

    @app.route("/mobil/parzellen")
    @login_required
    def mobil_parzellen():
        try:
            tag = date.fromisoformat(request.args.get("datum", ""))
        except ValueError:
            tag = date.today()
        mit_karte = request.args.get("karte") == "1"
        antwort = {"parzellen": parzellen_am(tag)}
        if mit_karte:
            import parzellen as pm
            ps = [db.session.get(Parzelle, x["id"]) for x in antwort["parzellen"]]
            antwort["karte"] = pm.karten_features(ps)
        return jsonify(antwort)

    @app.route("/mobil/wo")
    @login_required
    def mobil_wo():
        try:
            tag = date.fromisoformat(request.args.get("datum", ""))
        except ValueError:
            tag = date.today()
        lat, lon = request.args.get("lat", type=float), request.args.get("lon", type=float)
        if lat is None or lon is None:
            return jsonify({"ids": []})
        return jsonify({"ids": parzellen_am_punkt(tag, lon, lat)})

    @app.route("/mobil/letzte")
    @login_required
    def mobil_letzte():
        return jsonify({"letzte": letzte_eintraege()})

    @app.route("/mobil/speichern", methods=["POST"])
    @login_required
    def mobil_speichern():
        uid = (request.form.get("uid") or "")[:64]
        if uid and uid in _GESENDET:
            return jsonify({"ok": True, "meldung": _GESENDET[uid], "doppelt": True})
        try:
            meldung, fehler = speichern(request.form, current_app._get_current_object(), current_user.id)
        except Exception as e:                     # nie halb speichern
            db.session.rollback()
            return jsonify({"ok": False, "fehler": f"Nicht gespeichert: {e}"}), 400
        if fehler:
            db.session.rollback()
            return jsonify({"ok": False, "fehler": fehler}), 400
        if uid:
            _GESENDET[uid] = meldung
        return jsonify({"ok": True, "meldung": meldung})

    @app.route("/mobil/geplant")
    @login_required
    def mobil_geplant():
        """Geplante Düngungen/Behandlungen der gewählten Parzellen (Wunsch 25.12.2026)."""
        import planung
        from datum_pruefung import datum_lesen
        try:
            tag = datum_lesen(request.args.get("datum"), "Datum")
        except ValueError:
            tag = date.today()
        art = request.args.get("art", "")
        ids = [int(x) for x in request.args.getlist("p") if x.isdigit()][:60]
        if art not in ("Düngung", "Pflanzenschutz") or not ids:
            return jsonify({"geplant": []})
        return jsonify({"geplant": planung.offen_fuer_erfassen(ids, tag, art)})

    @app.route("/mobil/offen/<int:oid>/erledigt", methods=["POST"])
    @login_required
    def mobil_offen_erledigt(oid):
        from flask import redirect, flash
        from models import MobilOffen
        o = db.session.get(MobilOffen, oid)
        if o is not None:
            o.erledigt = True
            db.session.commit()
            flash("Offener Handy-Eintrag als erledigt markiert.", "success")
        return redirect(url_for("dashboard"))

    @app.route("/mobil/einrichten")
    @login_required
    def mobil_einrichten():
        port = int(os.environ.get("PORT", 5000))
        host = os.environ.get("HOST", "127.0.0.1")
        adressen = [f"http://{a}:{port}/mobil" for a in lan_adressen()]
        return render_template("mobil_einrichten.html", adressen=adressen, im_netz=host not in ("127.0.0.1", "localhost"))

    @app.route("/mobil/manifest.webmanifest")
    def mobil_manifest():
        m = {"name": "Aufzeichnungssoftware – Arbeiten erfassen", "short_name": "Arbeiten",
             "start_url": url_for("mobil"), "scope": "/", "display": "standalone",
             "background_color": "#f2f7fc", "theme_color": "#134e86", "lang": "de",
             "icons": [{"src": url_for("static", filename="icon-192.png"), "sizes": "192x192", "type": "image/png"},
                       {"src": url_for("static", filename="icon-512.png"), "sizes": "512x512", "type": "image/png",
                        "purpose": "any maskable"}]}
        return app.response_class(json.dumps(m, ensure_ascii=False), mimetype="application/manifest+json")
