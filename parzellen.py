"""Parzellen: Stammdaten, Schlaggrenzen (Karte) und Historie (Teilen/Zusammenlegen).

Versionierung
-------------
Jede Parzelle ist eine *Version* mit Gültigkeitszeitraum gueltig_von ..
gueltig_bis (inklusive; leer = unbegrenzt). Status „Aktuell“ = gueltig_bis leer.

* Teilen am Datum D: Ausgangsparzelle bekommt gueltig_bis = D − 1 (historisch),
  die Teile entstehen als neue aktuelle Parzellen mit gueltig_von = D und
  entstehung = „Teilung“.
* Zusammenlegen am Datum D: alle Quellen werden historisch (bis D − 1), die neue
  Parzelle gilt ab D, entstehung = „Zusammenlegung“.
* Vorgänger/Nachfolger werden in parzelle_herkunft verknüpft.
* Schläge: Die Teile einer Teilung heissen Schläge. Beim Teilen wird die
  Parzelle inaktiv, die Schläge sind aktiv. Werden die Schläge später wieder
  zusammengeführt (schlaege_zusammenfuehren), wird *dieselbe* Parzelle wieder
  aktiv und gültig; die Zeit dazwischen wird als ParzellenUnterbruch vermerkt,
  die Schläge werden historisch und inaktiv.

Behandlungen und Düngungen zeigen auf die Version, die an ihrem Datum gültig
war. Darum wird beim Erfassen geprüft, dass das Datum im Gültigkeitszeitraum
liegt, und beim Teilen/Zusammenlegen, dass keine späteren Einträge auf der
Ausgangsparzelle hängen.

Flächenberechnung
-----------------
Schlaggrenzen werden als GeoJSON in WGS84 (lon/lat) gespeichert. Für die
Fläche werden die Punkte mit den Näherungsformeln von swisstopo nach LV95
(Schweizer Landeskoordinaten, Meter) umgerechnet und die Fläche mit der
Gaussschen Trapezformel bestimmt. Genauigkeit für landwirtschaftliche Parzellen
in der Schweiz: besser als 0.1 %. Die gleiche Rechnung läuft im Browser
(static/parzellen_karte.js), damit die Anzeige beim Zeichnen übereinstimmt.
"""
import json
import re
from datetime import date, timedelta
from functools import wraps

from flask import render_template, redirect, url_for, request, flash, abort
from flask_login import login_required, current_user
from sqlalchemy import and_, exists, not_, or_, text
from sqlalchemy.schema import CreateTable

from extensions import db
from models import (
    Parzelle, ParzellenUnterbruch, Kultur, PsmBehandlung, Duengung, Arbeitsvorgang,
    NUTZUNGSARTEN, INTENSITAETEN, BFF_TYPEN, BEWIRTSCHAFTUNGSFORMEN,
)

FLAECHEN_TOLERANZ_HA = 0.00005   # Rundung auf 4 Nachkommastellen


# ================================================================ Migration ==

def migriere_parzelle_tabelle(engine):
    """Baut die alte Tabelle ``parzelle`` (Name eindeutig, ohne Historie) auf das
    neue Schema um. Läuft vor db.create_all(); bestehende Zeilen bleiben mit
    gleicher id erhalten, damit Verweise aus Behandlungen/Düngungen gültig
    bleiben. SQLite kann eine UNIQUE-Bedingung nicht entfernen, daher das von
    SQLite empfohlene Verfahren: neue Tabelle anlegen, kopieren, alte löschen,
    neue umbenennen (bei ausgeschalteten Fremdschlüsselprüfungen).
    """
    with engine.connect() as conn:
        tabellen = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
        if "parzelle" not in tabellen:
            return False
        spalten = {r[1] for r in conn.execute(text("PRAGMA table_info(parzelle)"))}
        if "entstehung" in spalten:
            return False
        ddl = str(CreateTable(Parzelle.__table__).compile(dialect=engine.dialect))
        ddl = re.sub(r"CREATE TABLE parzelle\b", "CREATE TABLE parzelle_neu", ddl, count=1)
        conn.execute(text("PRAGMA foreign_keys=OFF"))
        conn.execute(text("DROP TABLE IF EXISTS parzelle_neu"))
        conn.execute(text(ddl))
        conn.execute(text(
            "INSERT INTO parzelle_neu (id, name, nummer, aktiv, flaeche_ha, bewirtschaftung, "
            "aktuelle_kultur_id, bemerkung, erstellt_am, entstehung) "
            "SELECT id, name, '', 1, flaeche_ha, bewirtschaftung, aktuelle_kultur_id, bemerkung, "
            "erstellt_am, 'Erstanlage' FROM parzelle"))
        conn.execute(text("DROP TABLE parzelle"))
        conn.execute(text("ALTER TABLE parzelle_neu RENAME TO parzelle"))
        conn.commit()
    return True


# ==================================================================== Geo ====

def wgs84_zu_lv95(lon, lat):
    """Näherungsformel swisstopo (Genauigkeit ~1 m) WGS84 → LV95 (E, N in m)."""
    phi = (lat * 3600 - 169028.66) / 10000
    lam = (lon * 3600 - 26782.5) / 10000
    e = (2600072.37 + 211455.93 * lam - 10938.51 * lam * phi
         - 0.36 * lam * phi ** 2 - 44.54 * lam ** 3)
    n = (1200147.07 + 308807.95 * phi + 3745.25 * lam ** 2 + 76.63 * phi ** 2
         - 194.56 * lam ** 2 * phi + 119.79 * phi ** 3)
    return e, n


def _ring_flaeche_m2(ring):
    pts = [wgs84_zu_lv95(p[0], p[1]) for p in ring]
    if len(pts) < 3:
        return 0.0
    s = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2


def _polygone(geo):
    """Liefert alle Polygone (Liste von Ringen) aus einem GeoJSON-Objekt."""
    t = geo.get("type")
    if t == "FeatureCollection":
        for f in geo.get("features", []):
            yield from _polygone(f)
    elif t == "Feature":
        yield from _polygone(geo.get("geometry") or {})
    elif t == "GeometryCollection":
        for g in geo.get("geometries", []):
            yield from _polygone(g)
    elif t == "Polygon":
        yield geo["coordinates"]
    elif t == "MultiPolygon":
        yield from geo["coordinates"]


def geojson_flaeche_ha(geo):
    """Fläche in ha (4 Nachkommastellen) eines GeoJSON-Objekts oder -Strings."""
    if not geo:
        return None
    if isinstance(geo, str):
        geo = json.loads(geo)
    m2 = 0.0
    for poly in _polygone(geo):
        if not poly:
            continue
        m2 += _ring_flaeche_m2(poly[0])
        for loch in poly[1:]:
            m2 -= _ring_flaeche_m2(loch)
    return round(m2 / 10000, 4)


def geojson_normalisieren(raw):
    """Prüft einen GeoJSON-String aus dem Formular und gibt eine kompakte
    Geometrie (Polygon/MultiPolygon) zurück — oder None, wenn leer."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        geo = json.loads(raw)
    except ValueError:
        raise ValueError("Die Schlaggrenze konnte nicht gelesen werden (ungültiges GeoJSON).")
    polys = [p for p in _polygone(geo) if p and len(p[0]) >= 4]
    if not polys:
        return None
    for poly in polys:
        for ring in poly:
            for pt in ring:
                if (not isinstance(pt, (list, tuple)) or len(pt) < 2
                        or not -180 <= float(pt[0]) <= 180 or not -90 <= float(pt[1]) <= 90):
                    raise ValueError("Die Schlaggrenze enthält ungültige Koordinaten.")
    geom = ({"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1
            else {"type": "MultiPolygon", "coordinates": polys})
    return json.dumps(geom, separators=(",", ":"))


# ============================================================ Gültigkeit ====

def filter_gueltig_am(query, tag):
    im_unterbruch = exists().where(and_(ParzellenUnterbruch.parzelle_id == Parzelle.id,
                                        ParzellenUnterbruch.von <= tag,
                                        ParzellenUnterbruch.bis >= tag))
    return query.filter(or_(Parzelle.gueltig_von.is_(None), Parzelle.gueltig_von <= tag),
                        or_(Parzelle.gueltig_bis.is_(None), Parzelle.gueltig_bis >= tag),
                        not_(im_unterbruch))


def _nummer_key(p):
    teile = re.split(r"(\d+)", p.nummer or "")
    return ([(0, int(t)) if t.isdigit() else (1, t.lower()) for t in teile if t != ""],
            p.name.lower(), p.gueltig_von or date.min)


def sortiert(parzellen):
    return sorted(parzellen, key=_nummer_key)


def parzellen_gueltig_am(tag):
    return sortiert(filter_gueltig_am(Parzelle.query, tag).all())


def datum_de(d):
    return d.strftime("%d.%m.%Y") if d else "–"


def zeitraum_text(p):
    if p.gueltig_von and p.gueltig_bis:
        return f"{datum_de(p.gueltig_von)} – {datum_de(p.gueltig_bis)}"
    if p.gueltig_von:
        return f"ab {datum_de(p.gueltig_von)}"
    if p.gueltig_bis:
        return f"bis {datum_de(p.gueltig_bis)}"
    return "unbegrenzt"


def _versionen_am(p, tag, besucht=None):
    """Sucht ausgehend von p entlang Vorgängern/Nachfolgern die Versionen, die
    am Tag gültig sind (für hilfreiche Fehlermeldungen)."""
    besucht = besucht if besucht is not None else set()
    if p.id in besucht:
        return []
    besucht.add(p.id)
    if p.gueltig_am(tag):
        return [p]
    if (p.gueltig_bis and tag > p.gueltig_bis) or p.im_unterbruch(tag):
        weiter = list(p.nachfolger) + list(p.vorgaenger)   # z. B. Schläge wieder zusammengeführt
    else:
        weiter = list(p.vorgaenger)
    treffer = []
    for q in weiter:
        treffer += _versionen_am(q, tag, besucht)
    return treffer


def pruefe_parzelle_am(p, tag):
    """None, wenn die Parzelle am Tag gültig ist — sonst eine Fehlermeldung."""
    if p.gueltig_am(tag):
        return None
    msg = (f"Die Parzelle „{p.anzeige}“ ist am {datum_de(tag)} nicht gültig "
           f"(gültig {zeitraum_text(p)}).")
    alternativen = _versionen_am(p, tag)
    if alternativen:
        msg += " An diesem Datum gilt: " + ", ".join(f"„{a.anzeige}“" for a in alternativen) + "."
    return msg


def einsaetze(p, ab=None, vor=None):
    """Behandlungen + Düngungen dieser Parzellen-Version (optional ab/vor Datum)."""
    bq = PsmBehandlung.query.filter_by(parzelle_id=p.id)
    dq = Duengung.query.filter_by(parzelle_id=p.id)
    if ab is not None:
        bq, dq = bq.filter(PsmBehandlung.datum >= ab), dq.filter(Duengung.datum >= ab)
    if vor is not None:
        bq, dq = bq.filter(PsmBehandlung.datum < vor), dq.filter(Duengung.datum < vor)
    return bq.all(), dq.all()


def arbeitsvorgaenge_von(p, ab=None, vor=None):
    """Arbeitsvorgänge (Aussaat, Bodenbearbeitung, Ernte, Pflege) dieser Parzellen-Version."""
    q = Arbeitsvorgang.query.filter(Arbeitsvorgang.parzellen.any(Parzelle.id == p.id))
    if ab is not None:
        q = q.filter(Arbeitsvorgang.datum >= ab)
    if vor is not None:
        q = q.filter(Arbeitsvorgang.datum < vor)
    return q.all()


def _einsatz_sperre(p, ab=None, vor=None):
    b, d = einsaetze(p, ab=ab, vor=vor)
    a = arbeitsvorgaenge_von(p, ab=ab, vor=vor)
    if not b and not d and not a:
        return None
    teile = []
    if b:
        teile.append(f"{len(b)} Behandlung(en)")
    if d:
        teile.append(f"{len(d)} Düngung(en)")
    if a:
        teile.append(f"{len(a)} Arbeitsvorgang/-vorgänge")
    daten = sorted({x.datum for x in b + d + a})
    return (f"„{p.anzeige}“ hat {' und '.join(teile)} "
            f"({', '.join(datum_de(x) for x in daten[:5])}{' …' if len(daten) > 5 else ''})")


def nummer_frei(nummer, ausser_ids=()):
    """Nummer darf unter den aktuellen Parzellen nur einmal vorkommen."""
    q = Parzelle.query.filter(Parzelle.gueltig_bis.is_(None), Parzelle.nummer == nummer)
    if ausser_ids:
        q = q.filter(Parzelle.id.notin_(list(ausser_ids)))
    return q.first() is None


UEBERNOMMENE_FELDER = ("aktiv", "nutzungsart", "intensitaet", "bff", "bewirtschaftung", "aktuelle_kultur_id",
                      "kultur_start")


# ================================================================ Teilen ====

def parzelle_teilen(eltern, datum, teile):
    """Teilt ``eltern`` am ``datum`` in die ``teile`` (Liste von dicts mit name,
    nummer, flaeche_ha, optional geometrie, geo_flaeche_ha, bemerkung).
    Gibt (neue_parzellen, warnungen) zurück; wirft ValueError bei Fehlern.
    Committet nicht."""
    if not eltern.ist_aktuell:
        raise ValueError("Nur aktuelle Parzellen können geteilt werden.")
    if eltern.gueltig_von and datum <= eltern.gueltig_von:
        raise ValueError(f"Das Teilungsdatum muss nach dem Gültigkeitsbeginn "
                         f"({datum_de(eltern.gueltig_von)}) liegen.")
    if len(teile) < 2:
        raise ValueError("Eine Teilung braucht mindestens 2 Teile.")
    nummern = set()
    for i, t in enumerate(teile, 1):
        if not t.get("name") or not t.get("nummer"):
            raise ValueError(f"Teil {i}: Bitte Name und Nummer angeben.")
        if not t.get("flaeche_ha") or t["flaeche_ha"] <= 0:
            raise ValueError(f"Teil {i}: Bitte eine bewirtschaftete Fläche > 0 angeben.")
        if t["nummer"] in nummern:
            raise ValueError(f"Die Nummer „{t['nummer']}“ ist bei mehreren Teilen eingetragen.")
        nummern.add(t["nummer"])
        if not nummer_frei(t["nummer"], ausser_ids=[eltern.id]):
            raise ValueError(f"Die Nummer „{t['nummer']}“ ist bereits bei einer aktuellen Parzelle vergeben.")
    sperre = _einsatz_sperre(eltern, ab=datum)
    if sperre:
        raise ValueError(sperre + f" am oder nach dem Teilungsdatum {datum_de(datum)}. "
                         "Bitte diese Einträge zuerst anpassen oder ein späteres Datum wählen.")
    warnungen = schlaege_zuschneiden(eltern, teile)

    eltern.gueltig_bis = datum - timedelta(days=1)      # die Parzelle ruht, die Schläge gelten
    neue = []
    for t in teile:
        p = Parzelle(name=t["name"], nummer=t["nummer"], flaeche_ha=round(t["flaeche_ha"], 4),
                     geometrie=t.get("geometrie"), geo_flaeche_ha=t.get("geo_flaeche_ha"),
                     bemerkung=t.get("bemerkung"), gueltig_von=datum, entstehung="Teilung")
        for f in UEBERNOMMENE_FELDER:
            setattr(p, f, getattr(eltern, f))
        p.aktiv = True
        if p.geometrie:
            p.geo_flaeche_ha = geojson_flaeche_ha(p.geometrie)
            p.umriss_manuell = True
        p.vorgaenger.append(eltern)
        db.session.add(p)
        neue.append(p)
    # Kantonsflächen, die eindeutig in einem Schlag liegen, gehen auf den Schlag über;
    # die (ruhende) Parzelle behält ihren Umriss und ihre Fläche
    import kantonsflaechen
    kantonsflaechen.flaechen_uebertragen([eltern], neue)
    summe = round(sum(p.flaeche_ha for p in neue), 4)
    if abs(summe - eltern.flaeche_ha) > FLAECHEN_TOLERANZ_HA:
        warnungen.append(f"Achtung: Die Teile ergeben zusammen {summe:.4f} ha, die Ausgangsparzelle "
                         f"hatte {eltern.flaeche_ha:.4f} ha (Differenz {summe - eltern.flaeche_ha:+.4f} ha).")
    return neue, warnungen


UEBERLAPPUNG_MAX_M2 = 10       # kleinere Überlappungen (Zeichenungenauigkeit) werden geduldet
REST_HINWEIS_HA = 0.01


def schlaege_zuschneiden(eltern, teile):
    """Schläge liegen nur innerhalb ihrer Parzelle: gezeichnete Schlaggrenzen werden auf den
    (festen) Umriss der Parzelle zugeschnitten. Schläge dürfen sich nicht überlappen.
    Ändert ``teile`` (geometrie, geo_flaeche_ha, ggf. flaeche_ha); gibt Hinweise zurück,
    wirft ValueError."""
    import geometrie_schnitt
    hinweise = []
    if not eltern.geometrie:
        return hinweise
    for i, t in enumerate(teile, 1):
        if not t.get("geometrie"):
            continue
        roh_ha = geojson_flaeche_ha(t["geometrie"])
        geo, weg_m2 = geometrie_schnitt.zuschneiden(t["geometrie"], eltern.geometrie)
        if geo is None:
            raise ValueError(f"Schlag {i} („{t.get('name')}“) liegt ausserhalb der Parzelle – "
                             "bitte die Grenze innerhalb der Parzelle zeichnen.")
        t["geometrie"] = geo
        t["geo_flaeche_ha"] = geojson_flaeche_ha(geo)
        if t.get("flaeche_ha") and roh_ha and abs(t["flaeche_ha"] - roh_ha) < 0.00015:
            t["flaeche_ha"] = round(t["geo_flaeche_ha"], 4)    # Fläche kam aus der Zeichnung
        if weg_m2 >= 1:
            hinweise.append(f"Schlag {i} („{t.get('name')}“): {weg_m2 / 10000:.4f} ha ausserhalb der Parzelle "
                            "wurden abgeschnitten.")
    gezeichnet = [(i, t) for i, t in enumerate(teile, 1) if t.get("geometrie")]
    for x in range(len(gezeichnet)):
        for y in range(x + 1, len(gezeichnet)):
            (i, a), (j, b) = gezeichnet[x], gezeichnet[y]
            m2 = geometrie_schnitt.schnittflaeche_m2(a["geometrie"], b["geometrie"])
            if m2 > UEBERLAPPUNG_MAX_M2:
                raise ValueError(f"Schlag {i} und Schlag {j} überlappen sich ({m2 / 10000:.4f} ha). "
                                 "Schläge einer Parzelle dürfen sich nicht überlappen.")
    if gezeichnet and len(gezeichnet) == len(teile):
        rest = geojson_flaeche_ha(eltern.geometrie) - sum(t["geo_flaeche_ha"] for _, t in gezeichnet)
        if rest >= REST_HINWEIS_HA:
            hinweise.append(f"Restfläche: {rest:.4f} ha der Parzelle liegen in keinem eingezeichneten Schlag.")
    return hinweise


# ========================================================= Zusammenlegen ====

def parzellen_zusammenlegen(quellen, datum, werte):
    """Legt die ``quellen`` am ``datum`` zu einer neuen Parzelle zusammen.
    ``werte``: Felder der neuen Parzelle (name, nummer, flaeche_ha, …).
    Gibt (neue_parzelle, warnungen) zurück; wirft ValueError. Committet nicht."""
    if len(quellen) < 2:
        raise ValueError("Bitte mindestens 2 Parzellen zum Zusammenlegen auswählen.")
    for q in quellen:
        if not q.ist_aktuell:
            raise ValueError(f"„{q.anzeige}“ ist nicht mehr aktuell und kann nicht zusammengelegt werden.")
        if q.gueltig_von and datum <= q.gueltig_von:
            raise ValueError(f"Das Datum muss nach dem Gültigkeitsbeginn von „{q.anzeige}“ "
                             f"({datum_de(q.gueltig_von)}) liegen.")
        sperre = _einsatz_sperre(q, ab=datum)
        if sperre:
            raise ValueError(sperre + f" am oder nach dem Datum {datum_de(datum)}. "
                             "Bitte diese Einträge zuerst anpassen oder ein späteres Datum wählen.")
    if not werte.get("name") or not werte.get("nummer"):
        raise ValueError("Bitte Name und Nummer der neuen Parzelle angeben.")
    if not werte.get("flaeche_ha") or werte["flaeche_ha"] <= 0:
        raise ValueError("Bitte eine bewirtschaftete Fläche > 0 angeben.")
    if not nummer_frei(werte["nummer"], ausser_ids=[q.id for q in quellen]):
        raise ValueError(f"Die Nummer „{werte['nummer']}“ ist bereits bei einer aktuellen Parzelle vergeben.")

    for q in quellen:
        q.gueltig_bis = datum - timedelta(days=1)
    werte = dict(werte)
    werte.pop("gueltig_von", None)
    neu = Parzelle(gueltig_von=datum, entstehung="Zusammenlegung", **werte)
    if neu.geometrie:
        neu.geo_flaeche_ha = geojson_flaeche_ha(neu.geometrie)
    for q in quellen:
        neu.vorgaenger.append(q)
    db.session.add(neu)
    # Kantonsflächen der bisherigen Parzellen gehören jetzt zur neuen; deren Umriss
    # wird (ohne innere Grenzen) aus ihnen gebildet, sonst aus den bisherigen Umrissen
    import kantonsflaechen
    if not neu.geometrie and any(q.geometrie for q in quellen):
        # Umriss = die festen Umrisse der bisherigen Parzellen zusammen (ohne innere Grenzen)
        neu.geometrie = kantonsflaechen.vereinige_geometrien([q.geometrie for q in quellen])
        neu.geo_flaeche_ha = geojson_flaeche_ha(neu.geometrie)
    neu.umriss_manuell = bool(neu.geometrie)
    kantonsflaechen.flaechen_uebertragen(quellen, [neu])
    warnungen = []
    summe = round(sum(q.flaeche_ha for q in quellen), 4)
    if abs(summe - neu.flaeche_ha) > FLAECHEN_TOLERANZ_HA:
        warnungen.append(f"Achtung: Die zusammengelegten Parzellen hatten zusammen {summe:.4f} ha, "
                         f"die neue Parzelle hat {neu.flaeche_ha:.4f} ha.")
    return neu, warnungen


def historische_parzellen(tag):
    """Aufgegebene Parzellen, deren Gültigkeit vor ``tag`` endete (gibt es nicht mehr –
    weder ganz noch in Schlägen). Für „historische einblenden“ in der Liste."""
    import einteilung
    return sortiert([p for p in Parzelle.query.filter(Parzelle.gueltig_bis.isnot(None),
                                                       Parzelle.gueltig_bis < tag).all()
                     if einteilung.ist_aufgegeben(p)])


def reaktivierbar(p):
    """Kann die Parzelle über „Reaktivieren“ wieder aktiv werden?"""
    import einteilung
    if p.ist_aktuell:
        return not p.aktiv
    return (not p.ist_schlag and not p.nachfolger and einteilung.ist_aufgegeben(p)
            and nummer_frei(p.nummer, ausser_ids=(p.id,)))


def parzelle_reaktivieren(p, datum):
    """Parzelle ab ``datum`` wieder aktiv und gültig machen. Eine aufgegebene Parzelle
    bekommt für die Zeit dazwischen einen Unterbruch, ihre Historie bleibt an einem Ort."""
    if p.ist_aktuell:
        p.aktiv = True
        return
    if p.ist_schlag or p.nachfolger:
        raise ValueError(f"{p.anzeige} ist in andere Parzellen übergegangen (geteilt/zusammengelegt) "
                         "und kann nicht reaktiviert werden. Dort ggf. stornieren.")
    if datum <= p.gueltig_bis:
        raise ValueError(f"Das Datum muss nach dem Gültigkeitsende ({datum_de(p.gueltig_bis)}) liegen.")
    if not nummer_frei(p.nummer, ausser_ids=(p.id,)):
        raise ValueError(f"Die Nummer {p.nummer} hat bereits eine aktuelle Parzelle.")
    if datum > p.gueltig_bis + timedelta(days=1):
        p.unterbrueche.append(ParzellenUnterbruch(von=p.gueltig_bis + timedelta(days=1),
                                                  bis=datum - timedelta(days=1)))
    p.gueltig_bis = None
    p.aktiv = True


def listen_zeilen(parzellen):
    """Zeilen für die Parzellen-Liste: Schläge einer Teilung werden unter ihrer
    (geteilten) Parzelle gruppiert. Jede Zeile ist ein dict mit ``p`` und
    ``schlaege`` (None für eine normale Parzelle, sonst die Liste der Schläge)."""
    zeilen, gruppen = [], {}
    for p in parzellen:
        if p.entstehung == "Teilung" and len(p.vorgaenger) == 1:
            eltern = p.vorgaenger[0]
            g = gruppen.get(eltern.id)
            if g is None:
                g = gruppen[eltern.id] = {"p": eltern, "schlaege": []}
                zeilen.append(g)
            g["schlaege"].append(p)
        else:
            zeilen.append({"p": p, "schlaege": None})
    return zeilen


def schlaege_von(eltern):
    """Aktuelle Schläge, die aus der Teilung von ``eltern`` stammen."""
    return sortiert([n for n in eltern.nachfolger if n.ist_aktuell and n.entstehung == "Teilung"])


def letzte_schlaege(eltern):
    """Schläge aus der jüngsten Teilung von ``eltern`` (sie beginnen am Tag
    nach dem Gültigkeitsende der Parzelle)."""
    if eltern.gueltig_bis is None:
        return []
    start = eltern.gueltig_bis + timedelta(days=1)
    return sortiert([n for n in eltern.nachfolger if n.entstehung == "Teilung" and n.gueltig_von == start])


def zusammenfuehrbar(eltern):
    """True, wenn ``eltern`` gerade in Schläge geteilt ist, die alle noch
    aktuell sind (dann kann dieselbe Parzelle wieder aktiv werden)."""
    schlaege = letzte_schlaege(eltern)
    return len(schlaege) >= 2 and all(s.ist_aktuell and len(s.vorgaenger) == 1 for s in schlaege)


def schlaege_zusammenfuehren(eltern, datum):
    """Führt die Schläge von ``eltern`` am ``datum`` wieder zusammen: dieselbe
    Parzelle wird ab ``datum`` wieder aktiv und gültig, die Schläge werden
    historisch und inaktiv. Gibt die Schläge zurück; wirft ValueError.
    Committet nicht."""
    if not zusammenfuehrbar(eltern):
        raise ValueError(f"„{eltern.anzeige}“ ist nicht (mehr) in aktuelle Schläge geteilt.")
    schlaege = letzte_schlaege(eltern)
    for s in schlaege:
        if s.gueltig_von and datum <= s.gueltig_von:
            raise ValueError(f"Das Datum muss nach dem Beginn des Schlags „{s.anzeige}“ "
                             f"({datum_de(s.gueltig_von)}) liegen.")
        sperre = _einsatz_sperre(s, ab=datum)
        if sperre:
            raise ValueError(sperre + f" am oder nach dem Datum {datum_de(datum)}. "
                             "Bitte diese Einträge zuerst anpassen oder ein späteres Datum wählen.")
    if not nummer_frei(eltern.nummer, ausser_ids=[s.id for s in schlaege] + [eltern.id]):
        raise ValueError(f"Die Nummer „{eltern.nummer}“ ist inzwischen bei einer anderen aktuellen Parzelle vergeben.")
    eltern.unterbrueche.append(ParzellenUnterbruch(von=eltern.gueltig_bis + timedelta(days=1),
                                                   bis=datum - timedelta(days=1)))
    eltern.gueltig_bis = None
    eltern.aktiv = True
    for s in schlaege:
        s.gueltig_bis = datum - timedelta(days=1)
    _umriss_nach_zusammenfuehren(eltern, schlaege)
    return schlaege


def _umriss_nach_zusammenfuehren(eltern, schlaege):
    """Die wieder aktive Parzelle bekommt die Kantonsflächen ihrer Schläge. Umriss:
    aus den Kantonsflächen, sonst der bisherige Parzellen-Umriss, sonst die Vereinigung
    der Schlag-Umrisse. Fläche: die bisherige, sonst die Summe der Schläge."""
    import kantonsflaechen
    kantonsflaechen.flaechen_uebertragen(schlaege, [eltern])
    if not eltern.geometrie and any(s.geometrie for s in schlaege):
        eltern.geometrie = kantonsflaechen.vereinige_geometrien([s.geometrie for s in schlaege])
        eltern.geo_flaeche_ha = geojson_flaeche_ha(eltern.geometrie)
        eltern.umriss_manuell = True
    if not eltern.flaeche_ha:
        eltern.flaeche_ha = round(sum(s.flaeche_ha or 0 for s in schlaege), 4)


def zusammenfuehrung_stornieren(eltern):
    """Nimmt die letzte Zusammenführung von Schlägen zurück (Irrtum): die
    Schläge werden wieder aktuell, die Parzelle ruht wieder. Nur solange die
    Parzelle seither keine Einträge hat. Committet nicht."""
    if not eltern.ist_aktuell or not eltern.unterbrueche:
        raise ValueError("Hier gibt es keine Zusammenführung von Schlägen zum Stornieren.")
    letzter = eltern.unterbrueche[-1]
    ab = letzter.bis + timedelta(days=1)
    sperre = _einsatz_sperre(eltern, ab=ab)
    if sperre:
        raise ValueError(sperre + ". Bitte diese Einträge zuerst einem Schlag zuordnen.")
    schlaege = [n for n in eltern.nachfolger if n.gueltig_bis == letzter.bis and not n.nachfolger]
    if not schlaege:
        raise ValueError("Die Schläge dieser Zusammenführung wurden inzwischen verändert.")
    for s in schlaege:
        if not nummer_frei(s.nummer, ausser_ids=[eltern.id] + [x.id for x in schlaege]):
            raise ValueError(f"Die Nummer „{s.nummer}“ ist inzwischen anderweitig vergeben.")
    eltern.gueltig_bis = letzter.von - timedelta(days=1)
    eltern.unterbrueche.remove(letzter)
    db.session.delete(letzter)
    for s in schlaege:
        s.gueltig_bis = None
        s.aktiv = True
    import kantonsflaechen
    kantonsflaechen.flaechen_uebertragen([eltern], schlaege)
    return schlaege


def rueckgaengig_vorlage(p):
    """Für eine Teil-Parzelle: (ursprüngliche Eltern-Parzelle, aktuelle
    Geschwister inkl. p) — Grundlage für „Teilung rückgängig/zusammenführen“.
    None, wenn p nicht aus einer Teilung stammt."""
    if p.entstehung != "Teilung" or len(p.vorgaenger) != 1:
        return None
    eltern = p.vorgaenger[0]
    geschwister = sortiert([n for n in eltern.nachfolger if n.ist_aktuell and n.gueltig_von == p.gueltig_von])
    if len(geschwister) < 2:
        return None
    return eltern, geschwister


def werte_aus_vorlage(eltern):
    """Formularwerte einer neuen Parzelle, vorbefüllt aus der früheren Eltern-Parzelle."""
    return {
        "name": eltern.name, "nummer": eltern.nummer, "aktiv": eltern.aktiv,
        "nutzungsart": eltern.nutzungsart, "flaeche_ha": eltern.flaeche_ha,
        "intensitaet": eltern.intensitaet, "geo_flaeche_ha": eltern.geo_flaeche_ha,
        "bff": eltern.bff, "geometrie": eltern.geometrie, "bewirtschaftung": eltern.bewirtschaftung,
        "aktuelle_kultur_id": eltern.aktuelle_kultur_id, "kultur_start": eltern.kultur_start,
        "bemerkung": eltern.bemerkung,
    }


# =============================================================== Storno ====

def entstehung_stornieren(p):
    """Macht eine irrtümliche Teilung/Zusammenlegung ungeschehen (nur solange
    an den neuen Parzellen nichts hängt). Gibt die wieder aktuellen Parzellen
    zurück; wirft ValueError. Committet nicht."""
    if p.entstehung == "Teilung" and len(p.vorgaenger) == 1:
        eltern = p.vorgaenger[0]
        neue, wieder = [n for n in eltern.nachfolger if n.gueltig_von == p.gueltig_von], [eltern]
    elif p.entstehung == "Zusammenlegung":
        neue, wieder = [p], list(p.vorgaenger)
    else:
        raise ValueError("Diese Parzelle ist nicht aus einer Teilung oder Zusammenlegung entstanden.")
    for n in neue:
        if not n.ist_aktuell or n.nachfolger:
            raise ValueError(f"„{n.anzeige}“ wurde inzwischen weiter geteilt/zusammengelegt — "
                             "bitte zuerst diesen späteren Schritt stornieren.")
        sperre = _einsatz_sperre(n)
        if sperre:
            raise ValueError(sperre + ". Bitte diese Einträge zuerst einer anderen Parzelle zuordnen.")
    for w in wieder:
        andere = [n.id for n in neue]
        if not nummer_frei(w.nummer, ausser_ids=andere + [w.id]):
            raise ValueError(f"Die Nummer „{w.nummer}“ ist inzwischen bei einer anderen aktuellen Parzelle vergeben.")
    import kantonsflaechen
    from models import KantonFlaeche
    kantonsflaechen.flaechen_uebertragen(neue, wieder)
    for k in KantonFlaeche.query.filter(KantonFlaeche.parzelle_id.in_([n.id for n in neue])).all():
        k.parzelle_id = None        # nicht eindeutig zuzuordnen: wieder offen
    for n in neue:
        n.vorgaenger.clear()
        db.session.delete(n)
    for w in wieder:
        w.gueltig_bis = None
        w.aktiv = True
    return wieder


# ========================================================= Formular-Helfer ==

def _zahl(raw, feldname, pflicht=False):
    raw = (raw or "").strip().replace(",", ".").replace("'", "")
    if raw == "":
        if pflicht:
            raise ValueError(f"Bitte „{feldname}“ angeben.")
        return None
    try:
        wert = float(raw)
    except ValueError:
        raise ValueError(f"Bitte eine gültige Zahl für „{feldname}“ angeben.")
    if wert < 0:
        raise ValueError(f"„{feldname}“ darf nicht negativ sein.")
    return round(wert, 4)


def _datum(raw, feldname="Datum", pflicht=True):
    raw = (raw or "").strip()
    if not raw:
        if pflicht:
            raise ValueError(f"Bitte ein gültiges {feldname} angeben.")
        return None
    from datum_pruefung import datum_lesen
    return datum_lesen(raw, feldname)


def parzelle_aus_form(form, parzelle=None, mit_gueltig_von=True, nummer_pruefen=True):
    """Liest das Parzellen-Formular. Gibt (werte, fehler) zurück; werte enthält
    bei Fehlern die Rohwerte zum erneuten Anzeigen."""
    nutzungsart = (form.get("nutzungsart") or "").strip()
    if nutzungsart == "__andere__":
        nutzungsart = (form.get("nutzungsart_andere") or "").strip()
    roh = {
        "name": (form.get("name") or "").strip(),
        "nummer": (form.get("nummer") or "").strip(),
        "aktiv": form.get("aktiv") == "on",
        "nutzungsart": nutzungsart or None,
        "flaeche_ha": (form.get("flaeche_ha") or "").strip(),
        "intensitaet": (form.get("intensitaet") or "").strip() or None,
        "geo_flaeche_ha": (form.get("geo_flaeche_ha") or "").strip(),
        "bff": (form.get("bff") or "").strip() or None,
        "geometrie": form.get("geometrie") or "",
        "bewirtschaftung": (form.get("bewirtschaftung") or "").strip() or None,
        "aktuelle_kultur_id": form.get("aktuelle_kultur_id") or None,
        "kultur_start": (form.get("kultur_start") or "").strip(),
        "bemerkung": (form.get("bemerkung") or "").strip() or None,
        "gueltig_von": (form.get("gueltig_von") or "").strip(),
    }
    werte = dict(roh)
    try:
        if not roh["name"]:
            raise ValueError("Bitte einen Namen für die Parzelle angeben.")
        if not roh["nummer"]:
            raise ValueError("Bitte eine Nummer für die Parzelle angeben (z. B. 02-00).")
        if not roh["nutzungsart"]:
            raise ValueError("Bitte eine Nutzungsart wählen.")
        werte["flaeche_ha"] = _zahl(roh["flaeche_ha"], "Bewirtschaftete Fläche", pflicht=True)
        if werte["flaeche_ha"] <= 0:
            raise ValueError("Die bewirtschaftete Fläche muss grösser als 0 sein.")
        if roh["intensitaet"] and roh["intensitaet"] not in INTENSITAETEN:
            raise ValueError("Ungültige Intensität.")
        if roh["bff"] and roh["bff"] not in BFF_TYPEN:
            raise ValueError("Ungültiger BFF-Typ.")
        if roh["bewirtschaftung"] and roh["bewirtschaftung"] not in BEWIRTSCHAFTUNGSFORMEN:
            raise ValueError("Ungültige Bewirtschaftungsform.")
        if roh["aktuelle_kultur_id"]:
            k = db.session.get(Kultur, int(roh["aktuelle_kultur_id"]))
            if k is None:
                raise ValueError("Ungültige Kultur ausgewählt.")
            werte["aktuelle_kultur_id"] = k.id
        werte["kultur_start"] = _datum(roh["kultur_start"], "Datum Kulturstart", pflicht=False)
        werte["geometrie"] = geojson_normalisieren(roh["geometrie"])
        if werte["geometrie"]:
            werte["geo_flaeche_ha"] = geojson_flaeche_ha(werte["geometrie"])
        else:
            werte["geo_flaeche_ha"] = _zahl(roh["geo_flaeche_ha"], "Geographische Fläche")
        if mit_gueltig_von:
            werte["gueltig_von"] = _datum(roh["gueltig_von"], "Gültig-ab-Datum", pflicht=False)
        else:
            werte.pop("gueltig_von")
        ausser = [parzelle.id] if parzelle is not None else []
        aktuell = parzelle is None or parzelle.ist_aktuell
        if nummer_pruefen and aktuell and not nummer_frei(roh["nummer"], ausser_ids=ausser):
            raise ValueError(f"Die Nummer „{roh['nummer']}“ ist bereits bei einer aktuellen Parzelle vergeben.")
        if parzelle is not None and mit_gueltig_von:
            von = werte["gueltig_von"]
            if von and parzelle.gueltig_bis and von > parzelle.gueltig_bis:
                raise ValueError("Gültig ab darf nicht nach dem Gültigkeitsende liegen.")
            if von:
                sperre = _einsatz_sperre(parzelle, vor=von)
                if sperre:
                    raise ValueError(sperre + f" vor dem {datum_de(von)} — Gültig ab kann nicht später sein.")
    except ValueError as e:
        return roh, str(e)
    return werte, None


def werte_von_parzelle(p):
    return {c: getattr(p, c) for c in (
        "name", "nummer", "aktiv", "nutzungsart", "flaeche_ha", "intensitaet", "geo_flaeche_ha",
        "bff", "geometrie", "bewirtschaftung", "aktuelle_kultur_id", "kultur_start", "bemerkung", "gueltig_von")}


def _karten_kultur(p, jahr=None):
    """Kultur für die Kartenfarbe: mit ``jahr`` die Hauptkultur dieses Jahres (Erntejahr-Regel),
    sonst die aktuelle Kultur bzw. jüngste Hauptkultur aus der Kulturhistorie."""
    if jahr:
        import jahr as jahr_modul
        return jahr_modul.kultur_text(p, jahr)["haupt"] or None
    if p.aktuelle_kultur:
        return p.aktuelle_kultur.name
    from arbeitsvorgaenge import kultur_perioden
    haupt = [x for x in kultur_perioden(p) if not x["zwischen"] and x["rolle"] != "Schlag"]
    return haupt[0]["kultur"].name if haupt else None


def _karten_zeile(p, jahr):
    """Zweite Zeile der Kartenbeschriftung: Hauptkultur des Jahres bzw. warum nicht bewirtschaftet."""
    import jahr as jahr_modul
    kt = jahr_modul.kultur_text(p, jahr)
    if not jahr_modul.bewirtschaftet(p, jahr):
        grund = jahr_modul.fremd_grund(p, jahr)
        return f"{kt['haupt']} – {grund}" if kt["haupt"] else grund
    return kt["haupt"] or "–"


def stammparzelle_geteilt(p, jahr):
    """Stammparzelle, die im Jahr in Schläge geteilt ist (ihre Fläche zählt über die Schläge)."""
    import einteilung
    return einteilung.stammparzelle(p) is p and bool(einteilung.einteilung_im_jahr(p, jahr))


def _bw_zeile(p, jahr):
    import bewirtschafter
    bw, _q = bewirtschafter.bewirtschafter_im_jahr(p, jahr)
    return [f"Bewirtschafter: {bw.name}"] if bw else []


def karten_features(parzellen, jahr=None):
    """GeoJSON-FeatureCollection für die Übersichtskarte. Mit ``jahr`` enthält jede Fläche die
    Zeilen „Kultur“ (bzw. pro Schlag „Schlag: Kultur (ha)“) für die Beschriftung."""
    feats = []
    for p in parzellen:
        if not p.geometrie:
            continue
        feats.append({
            "type": "Feature", "geometry": json.loads(p.geometrie),
            "properties": {
                "id": p.id, "name": p.name, "nummer": p.nummer,
                "ha": p.karten_flaeche_ha, "aktuell": p.ist_aktuell, "kultur": _karten_kultur(p, jahr),
                "url": url_for("parzelle_detail", pid=p.id),
                "zeilen": ([_karten_zeile(p, jahr)] + _bw_zeile(p, jahr)) if jahr else [],
            },
        })
    # Parzellen bleiben immer: Schläge ohne eigene Grenze → dort den Umriss der Parzelle zeigen
    # (ohne die Schläge, die eine Grenze haben)
    import einteilung
    import geometrie_schnitt
    ohne = {}
    for p in parzellen:
        st = einteilung.stammparzelle(p)
        if not p.geometrie and st is not p and st.geometrie:
            ohne.setdefault(st.id, (st, []))[1].append(p)
    for st, schlaege in ohne.values():
        mit = [p.geometrie for p in parzellen if p.geometrie and einteilung.stammparzelle(p) is st and p is not st]
        geo = st.geometrie
        if mit:
            try:
                geo, _m2 = geometrie_schnitt.differenz(st.geometrie, *mit)
            except Exception:              # Geometrie unbrauchbar → ganze Parzelle zeigen
                geo = st.geometrie
        if not geo:
            continue
        feats.append({
            "type": "Feature", "geometry": json.loads(geo),
            "properties": {
                "id": st.id, "name": f"{st.name} (Schläge ohne eigene Grenze)",
                "nummer": st.nummer, "ha": round(sum(p.flaeche_ha or 0 for p in schlaege), 4), "aktuell": True,
                "kultur": _karten_kultur(schlaege[0], jahr), "url": url_for("parzelle_detail", pid=st.id),
                "zeilen": [f"{p.name}: {_karten_zeile(p, jahr)} ({p.flaeche_ha or 0:.2f} ha)" for p in schlaege]
                if jahr else [],
                "ohne_grenze": True,
            },
        })
    return {"type": "FeatureCollection", "features": feats}


def nutzungsarten_liste():
    """Vorgaben + alle bereits verwendeten Nutzungsarten (Liste bleibt so erweiterbar)."""
    verwendet = {r[0] for r in db.session.query(Parzelle.nutzungsart).distinct() if r[0]}
    return list(NUTZUNGSARTEN) + sorted(verwendet - set(NUTZUNGSARTEN), key=str.lower)


# ================================================================ Routen ====

def register_parzellen_routes(app):
    app.jinja_env.filters["datum_de"] = datum_de
    app.jinja_env.filters["ha4"] = lambda x: "–" if x is None else f"{x:.4f}"
    app.jinja_env.globals["parzelle_zeitraum"] = zeitraum_text
    app.jinja_env.globals["timedelta1"] = timedelta(days=1)

    def admin_required(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_admin:
                flash("Nur Admins dürfen das.", "error")
                return redirect(url_for("parzellen_liste"))
            return view(*args, **kwargs)
        return wrapped

    def form_kontext(**kw):
        kw.setdefault("nutzungsarten", nutzungsarten_liste())
        kw.setdefault("intensitaeten", INTENSITAETEN)
        kw.setdefault("bff_typen", BFF_TYPEN)
        kw.setdefault("bewirtschaftungsformen", BEWIRTSCHAFTUNGSFORMEN)
        kw.setdefault("kulturen", Kultur.query.order_by(Kultur.name).all())
        return kw

    def nachbar_features(ausser_ids=()):
        """Aktuelle Parzellen als Orientierung beim Zeichnen."""
        andere = [p for p in Parzelle.query.filter(Parzelle.gueltig_bis.is_(None)).all()
                  if p.id not in ausser_ids]
        return karten_features(andere)

    # -- Liste -----------------------------------------------------------------
    @app.route("/parzellen")
    @login_required
    def parzellen_liste():
        import jahr as jahr_modul
        ansicht = request.args.get("ansicht", "aktuell")
        jahr = jahr_modul.gewaehltes_jahr()
        try:
            stand = date.fromisoformat(request.args.get("stand", "")) if request.args.get("stand")                 else jahr_modul.stichtag(jahr)
        except ValueError:
            stand = jahr_modul.stichtag(jahr)
        jahr = stand.year if request.args.get("stand") else jahr
        import jahr as jm
        einblenden = request.args.get("hist") == "1"
        ausgeblendet = []
        if ansicht == "alle":
            parzellen = sortiert(Parzelle.query.all())
        else:
            ansicht = "aktuell"
            parzellen = parzellen_gueltig_am(stand)
            # Wunsch (13.12.2026): nur Parzellen anzeigen, die im Jahr gelten UND bewirtschaftet werden.
            # Nicht bewirtschaftete und aufgegebene (historische) Parzellen erst über „einblenden“.
            ausgeblendet = ([p for p in parzellen if not jm.bewirtschaftet(p, jahr)]
                            + historische_parzellen(stand))
        sichtbar = [p for p in parzellen if ansicht == "alle" or jm.bewirtschaftet(p, jahr)]
        aktive = [p for p in parzellen if jm.bewirtschaftet(p, jahr) and (ansicht != "alle" or p.ist_aktuell)]
        summen = {
            "anzahl": len(sichtbar),
            "ausgeblendet": len(ausgeblendet),
            "flaeche": sum(p.flaeche_ha or 0 for p in parzellen if ansicht != "alle" or p.ist_aktuell),
            "flaeche_aktiv": sum(p.flaeche_ha or 0 for p in aktive),
            "geo": sum(p.geo_flaeche_ha or 0 for p in parzellen if ansicht != "alle" or p.ist_aktuell),
            "historisch": sum(1 for p in parzellen if __import__("einteilung").ist_aufgegeben(p)),
        }
        nach_nutzung = {}
        for p in parzellen:
            if ansicht == "alle" and not p.ist_aktuell:
                continue
            nach_nutzung[p.nutzungsart or "–"] = nach_nutzung.get(p.nutzungsart or "–", 0) + (p.flaeche_ha or 0)
        karten_parzellen = sichtbar if ansicht != "alle" else [p for p in parzellen if p.ist_aktuell]
        liste = sortiert(list({p.id: p for p in sichtbar + (ausgeblendet if einblenden else [])}.values()))
        zeilen = (listen_zeilen(liste) if ansicht == "aktuell"
                  else [{"p": p, "schlaege": None} for p in parzellen])
        # Filter Bewirtschafter (im gewählten Jahr): „ohne“ = kein Bewirtschafter
        import bewirtschafter as bw_modul
        bw_filter = request.args.get("bw", "")

        def passt(p):
            bw, _q = bw_modul.bewirtschafter_im_jahr(p, jahr)
            return (bw is None) if bw_filter == "ohne" else (bw is not None and str(bw.id) == bw_filter)
        if bw_filter:
            zeilen = [z for z in zeilen if passt(z["p"]) or any(passt(s) for s in (z["schlaege"] or []))]
            karten_parzellen = [p for p in karten_parzellen if passt(p)]
        return render_template("parzellen_liste.html", parzellen=parzellen, zeilen=zeilen, ansicht=ansicht,
                               stand=stand, heute=date.today(), summen=summen,
                               nach_nutzung=sorted(nach_nutzung.items(), key=lambda kv: -kv[1]),
                               karte=karten_features(karten_parzellen, jahr=jahr), jahr=jahr,
                               standard_stand=jahr_modul.stichtag(jahr), bw_filter=bw_filter,
                               einblenden=einblenden, reaktivierbar=reaktivierbar,
                               pro_bewirtschafter=bw_modul.flaechen_pro_bewirtschafter(
                                   [p for p in parzellen if jm.bewirtschaftet(p, jahr) and (ansicht != "alle" or p.ist_aktuell)
                                    and not (stammparzelle_geteilt(p, jahr))], jahr))

    # -- Detail mit Historie ---------------------------------------------------
    @app.route("/parzellen/<int:pid>")
    @login_required
    def parzelle_detail(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        # Schläge nur, wenn die Parzelle im gewählten Jahr geteilt ist (Wunsch 13.12.2026)
        import einteilung
        bj = __import__("jahr").gewaehltes_jahr()
        ein = einteilung.einteilung_im_jahr(p, bj) if einteilung.stammparzelle(p) is p else None
        schlaege_bj = list(ein or [])
        return render_template("parzelle_detail.html", p=p, heute=date.today(),
                               rueckgaengig=rueckgaengig_vorlage(p),
                               zusammenfuehrbar=zusammenfuehrbar(p),
                               schlaege=schlaege_bj,
                               hauptparzelle=(p.vorgaenger[0] if p.ist_schlag and len(p.vorgaenger) == 1 else None),
                               karte=karten_features([p] + schlaege_bj, jahr=bj), nachbarn=nachbar_features([p.id]))

    # -- Anlegen / Bearbeiten ----------------------------------------------------
    @app.route("/parzellen/neu", methods=["GET", "POST"])
    @login_required
    def parzelle_neu():
        if request.method == "POST":
            werte, fehler = parzelle_aus_form(request.form)
            if fehler:
                flash(fehler, "error")
                return render_template("parzelle_form.html", modus="neu", werte=werte,
                                       nachbarn=nachbar_features(), **form_kontext())
            p = Parzelle(entstehung="Erstanlage", **werte)
            db.session.add(p)
            db.session.commit()
            flash(f"Parzelle „{p.anzeige}“ wurde angelegt.", "success")
            return redirect(url_for("parzelle_detail", pid=p.id))
        return render_template("parzelle_form.html", modus="neu",
                               werte={"aktiv": True, "gueltig_von": date(date.today().year, 1, 1)},
                               nachbarn=nachbar_features(), **form_kontext())

    @app.route("/parzellen/<int:pid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def parzelle_bearbeiten(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        # Bei Teilung/Zusammenlegung ist der Gültigkeitsbeginn durch den
        # Vorgang festgelegt und wird hier nicht geändert.
        von_editierbar = not p.vorgaenger
        if request.method == "POST":
            werte, fehler = parzelle_aus_form(request.form, parzelle=p, mit_gueltig_von=von_editierbar)
            if fehler:
                flash(fehler, "error")
                return render_template("parzelle_form.html", modus="bearbeiten", parzelle=p, werte=werte,
                                       von_editierbar=von_editierbar,
                                       nachbarn=nachbar_features([p.id]), **form_kontext())
            if p.umriss_manuell and p.geometrie and request.form.get("umriss_aendern") != "1":
                werte["geometrie"], werte["geo_flaeche_ha"] = p.geometrie, p.geo_flaeche_ha   # fester Umriss bleibt
            elif werte.get("geometrie") and werte["geometrie"] != geojson_normalisieren(p.geometrie or ""):
                p.umriss_manuell = True      # bewusst gezeichnet: fest
            for feld, wert in werte.items():
                setattr(p, feld, wert)
            db.session.commit()
            flash(f"Parzelle „{p.anzeige}“ wurde aktualisiert.", "success")
            return redirect(url_for("parzelle_detail", pid=p.id))
        return render_template("parzelle_form.html", modus="bearbeiten", parzelle=p,
                               werte=werte_von_parzelle(p), von_editierbar=von_editierbar,
                               nachbarn=nachbar_features([p.id]), **form_kontext())

    @app.route("/parzellen/<int:pid>/loeschen", methods=["POST"])
    @admin_required
    def parzelle_loeschen(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        sperre = _einsatz_sperre(p)
        if sperre:
            flash(sperre + " und kann nicht gelöscht werden.", "error")
            return redirect(url_for("parzelle_detail", pid=pid))
        if p.vorgaenger or p.nachfolger:
            flash("Diese Parzelle ist Teil einer Teilung/Zusammenlegung. Bitte stattdessen den Vorgang "
                  "stornieren (auf der neuen Parzelle) oder die Parzelle zusammenlegen.", "error")
            return redirect(url_for("parzelle_detail", pid=pid))
        db.session.delete(p)
        db.session.commit()
        flash("Parzelle wurde gelöscht.", "success")
        return redirect(url_for("parzellen_liste"))

    # -- Teilen ----------------------------------------------------------------
    @app.route("/parzellen/<int:pid>/teilen", methods=["GET", "POST"])
    @login_required
    def parzelle_teilen_route(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        if not p.ist_aktuell:
            flash("Nur aktuelle Parzellen können geteilt werden.", "error")
            return redirect(url_for("parzelle_detail", pid=pid))
        if request.method == "POST":
            f = request.form
            anzahl = max(2, min(20, int(f.get("anzahl") or 2)))
            teile_roh = [{"name": (f.get(f"name_{i}") or "").strip(),
                          "nummer": (f.get(f"nummer_{i}") or "").strip(),
                          "flaeche_ha": (f.get(f"flaeche_{i}") or "").strip(),
                          "geometrie": f.get(f"geometrie_{i}") or "",
                          "bemerkung": (f.get(f"bemerkung_{i}") or "").strip()} for i in range(anzahl)]
            if f.get("aktion") == "anzahl":   # nur Anzahl Teile geändert -> Formular neu
                return render_template("parzelle_teilen.html", p=p, anzahl=anzahl, teile=teile_roh,
                                       datum=f.get("datum", ""), karte=karten_features([p]))
            try:
                datum = _datum(f.get("datum"), "Teilungsdatum")
                teile = []
                for i, t in enumerate(teile_roh, 1):
                    geo = geojson_normalisieren(t["geometrie"])
                    teile.append({"name": t["name"], "nummer": t["nummer"],
                                  "flaeche_ha": _zahl(t["flaeche_ha"], f"Fläche Teil {i}") or
                                  (geojson_flaeche_ha(geo) if geo else None),
                                  "geometrie": geo, "bemerkung": t["bemerkung"] or None})
                neue, warnungen = parzelle_teilen(p, datum, teile)
            except ValueError as e:
                db.session.rollback()
                flash(str(e), "error")
                return render_template("parzelle_teilen.html", p=p, anzahl=anzahl, teile=teile_roh,
                                       datum=f.get("datum", ""), karte=karten_features([p]))
            db.session.commit()
            for w in warnungen:
                flash(w, "warning")
            flash(f"„{p.anzeige}“ wurde per {datum_de(datum)} in {len(neue)} Schläge geteilt: "
                  + ", ".join(n.anzeige for n in neue) + ". Die Parzelle ist jetzt inaktiv, die Schläge sind aktiv.",
                  "success")
            return redirect(url_for("parzelle_detail", pid=p.id))
        anzahl = max(2, min(20, int(request.args.get("anzahl") or 2)))
        teile = [{"name": f"{p.name} - {i + 1}", "nummer": "", "flaeche_ha": "",
                  "geometrie": "", "bemerkung": ""} for i in range(anzahl)]
        return render_template("parzelle_teilen.html", p=p, anzahl=anzahl, teile=teile,
                               datum=date.today().isoformat(), karte=karten_features([p]))

    # -- Zusammenlegen -----------------------------------------------------------
    @app.route("/parzellen/zusammenlegen", methods=["GET", "POST"])
    @login_required
    def parzellen_zusammenlegen_route():
        aktuelle = sortiert(Parzelle.query.filter(Parzelle.gueltig_bis.is_(None)).all())
        vorlage_id = request.values.get("vorlage", type=int)
        vorlage = db.session.get(Parzelle, vorlage_id) if vorlage_id else None
        rv = rueckgaengig_vorlage(vorlage) if vorlage is not None else None
        vorlage = rv[0] if rv else None     # angezeigt wird die ursprüngliche Eltern-Parzelle
        if request.method == "POST":
            ids = [int(x) for x in request.form.getlist("quellen") if x.isdigit()]
            quellen = [q for q in (db.session.get(Parzelle, i) for i in ids) if q is not None]
            # Nummernprüfung übernimmt parzellen_zusammenlegen (die Nummer einer
            # Quelle darf wiederverwendet werden, die Quelle wird ja historisch).
            werte, fehler = parzelle_aus_form(request.form, mit_gueltig_von=False, nummer_pruefen=False)
            if len(quellen) < 2:
                fehler = (f"Bitte mindestens 2 Parzellen ankreuzen (gewählt: {len(quellen)})."
                          + (f" Ausserdem: {fehler}" if fehler else ""))
            if not fehler:
                try:
                    datum = _datum(request.form.get("datum"), "Datum der Zusammenlegung")
                    neu, warnungen = parzellen_zusammenlegen(quellen, datum, werte)
                except ValueError as e:
                    db.session.rollback()
                    fehler = str(e)
            if fehler:
                flash(fehler, "error")
                return render_template("parzellen_zusammenlegen.html", aktuelle=aktuelle,
                                       gewaehlt=set(ids), werte=werte,
                                       datum=request.form.get("datum", ""), vorlage=vorlage,
                                       nachbarn=karten_features(aktuelle), **form_kontext())
            db.session.commit()
            for w in warnungen:
                flash(w, "warning")
            flash(f"Parzellen zusammengelegt per {datum_de(datum)}: neue Parzelle „{neu.anzeige}“.", "success")
            return redirect(url_for("parzelle_detail", pid=neu.id))

        gewaehlt = {int(x) for x in request.args.getlist("ids") if x.isdigit()}
        werte = {"aktiv": True}
        vorgewaehlt = [q for q in aktuelle if q.id in gewaehlt]
        if vorgewaehlt:     # z. B. vom Knopf auf der Parzellenseite: erste Parzelle als Vorlage
            erste = vorgewaehlt[0]
            werte.update(name=erste.name, nummer=erste.nummer, nutzungsart=erste.nutzungsart,
                         intensitaet=erste.intensitaet, bff=erste.bff, bewirtschaftung=erste.bewirtschaftung,
                         flaeche_ha=round(sum(q.flaeche_ha or 0 for q in vorgewaehlt), 4))
        if rv:
            eltern, geschwister = rv
            gewaehlt = {g.id for g in geschwister}
            werte = werte_aus_vorlage(eltern)
        return render_template("parzellen_zusammenlegen.html", aktuelle=aktuelle, gewaehlt=gewaehlt,
                               werte=werte, datum=date.today().isoformat(), vorlage=vorlage,
                               nachbarn=karten_features(aktuelle), **form_kontext())

    # -- Schläge wieder zur Parzelle zusammenführen -----------------------------
    @app.route("/parzellen/<int:pid>/schlaege-zusammenfuehren", methods=["GET", "POST"])
    @login_required
    def schlaege_zusammenfuehren_route(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        if not zusammenfuehrbar(p):
            flash(f"„{p.anzeige}“ ist nicht in aktuelle Schläge geteilt.", "error")
            return redirect(url_for("parzelle_detail", pid=pid))
        schlaege = letzte_schlaege(p)
        if request.method == "POST":
            try:
                datum = _datum(request.form.get("datum"), "Datum")
                schlaege_zusammenfuehren(p, datum)
            except ValueError as e:
                db.session.rollback()
                flash(str(e), "error")
                return render_template("schlaege_zusammenfuehren.html", p=p, schlaege=schlaege,
                                       datum=request.form.get("datum", ""))
            db.session.commit()
            flash(f"Die Schläge {', '.join(s.anzeige for s in schlaege)} sind per {datum_de(datum)} "
                  f"wieder zu „{p.anzeige}“ zusammengeführt. Die Parzelle ist wieder aktiv.", "success")
            return redirect(url_for("parzelle_detail", pid=p.id))
        return render_template("schlaege_zusammenfuehren.html", p=p, schlaege=schlaege,
                               datum=date.today().isoformat())

    @app.route("/parzellen/<int:pid>/zusammenfuehrung-stornieren", methods=["POST"])
    @admin_required
    def zusammenfuehrung_stornieren_route(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        try:
            schlaege = zusammenfuehrung_stornieren(p)
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "error")
            return redirect(url_for("parzelle_detail", pid=pid))
        db.session.commit()
        flash("Zusammenführung storniert. Wieder aktiv: " + ", ".join(s.anzeige for s in schlaege) + ".", "success")
        return redirect(url_for("parzelle_detail", pid=pid))

    # -- Reaktivieren -------------------------------------------------------------
    @app.route("/parzellen/<int:pid>/reaktivieren", methods=["POST"])
    @admin_required
    def parzelle_reaktivieren_route(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        try:
            datum = _datum(request.form.get("datum"), "Reaktivieren-ab-Datum", pflicht=not p.ist_aktuell)
            parzelle_reaktivieren(p, datum)
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "error")
            return redirect(request.form.get("zurueck") or url_for("parzellen_liste"))
        db.session.commit()
        flash(f"{p.anzeige} ist wieder aktiv" + (f" (ab {datum_de(datum)})" if datum else "") + ".", "success")
        return redirect(request.form.get("zurueck") or url_for("parzellen_liste"))

    # -- Storno ------------------------------------------------------------------
    @app.route("/parzellen/<int:pid>/stornieren", methods=["POST"])
    @admin_required
    def parzelle_stornieren(pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        try:
            wieder = entstehung_stornieren(p)
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "error")
            return redirect(url_for("parzelle_detail", pid=pid))
        db.session.commit()
        flash("Vorgang storniert. Wieder aktuell: " + ", ".join(w.anzeige for w in wieder) + ".", "success")
        return redirect(url_for("parzelle_detail", pid=wieder[0].id))

