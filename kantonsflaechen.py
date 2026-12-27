"""Kantonsflächen: Landwirtschaftliche Kulturflächen des Kantons Zürich (OGD).

Quelle: Geolion-Datensatz 5072 „Landwirtschaftliche Kulturflächen (aktuell)“,
GIS-ZH Nr. 605, WFS https://maps.zh.ch/wfs/OGDZHWFS (Layer
ms:ogd-0605_giszhpub_lw_kulturen_bwe_aktuell_f), LV95. Freie Nutzung (OGD).

Ablauf:
* tools/import_kantonsflaechen.py holt die Flächen eines Betriebs (Betriebsnummer)
  und speichert sie unter daten/geo/ und in der Tabelle kanton_flaeche.
* Seite /kantonsflaechen: Karte, Vorschlag je Fläche (Lage, Fläche, Nutzung),
  Zuordnung zu einer Parzelle bzw. einem Schlag. Der Umriss der Parzelle ist die
  Vereinigung der zugeordneten Flächen. Fläche und Kultur der Parzelle werden
  nie überschrieben; Unterschiede zeigt die Abgleichsliste.
"""
import json
import os
import urllib.parse
import urllib.request
from datetime import date, datetime
from functools import wraps

from flask import render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user

import parzellen as parzellen_modul
from extensions import db
from models import KantonFlaeche, Parzelle

WFS_URL = "https://maps.zh.ch/wfs/OGDZHWFS"
WFS_LAYER = "ms:ogd-0605_giszhpub_lw_kulturen_bwe_aktuell_f"
QUELLE = "Kanton ZH, Landwirtschaftliche Kulturflächen (OGD, Geolion 5072)"
# Eigene Betriebsnummern, durch Komma getrennt (Leerzeichen vereinfacht), z. B. "ZH0000/ 1/ 1"
EIGENE_BETRIEBE = tuple(b.strip() for b in os.environ.get("OELN_BETRIEBSNUMMERN", "").split(",") if b.strip())
FLAECHEN_TOLERANZ = 0.05      # Vorschlag nach Fläche: höchstens 5 % Abweichung


def ist_ignoriert(nutzung):
    """Wald (0901) und Waldweiden gehören nicht in die Parzellenverwaltung (Wunsch)."""
    return "wald" in (nutzung or "").lower()


# ==================================================================== Geo ====

def lv95_zu_wgs84(e, n):
    """Näherungsformel swisstopo (Genauigkeit ~1 m) LV95 (E, N) → WGS84 (lon, lat)."""
    y = (e - 2600000) / 1e6
    x = (n - 1200000) / 1e6
    lam = 2.6779094 + 4.728982 * y + 0.791484 * y * x + 0.1306 * y * x ** 2 - 0.0436 * y ** 3
    phi = 16.9023892 + 3.238272 * x - 0.270978 * y ** 2 - 0.002528 * x ** 2 - 0.0447 * y ** 2 * x - 0.0140 * x ** 3
    return lam * 100 / 36, phi * 100 / 36


def _umrechnen(coords):
    if coords and isinstance(coords[0], (int, float)):
        lon, lat = lv95_zu_wgs84(coords[0], coords[1])
        return [round(lon, 7), round(lat, 7)]
    return [_umrechnen(c) for c in coords]


def geometrie_wgs84(geom):
    """GeoJSON-Geometrie in LV95 → kompakter GeoJSON-String in WGS84."""
    return json.dumps({"type": geom["type"], "coordinates": _umrechnen(geom["coordinates"])},
                      separators=(",", ":"))


def _polygone(geo_str):
    return list(parzellen_modul._polygone(json.loads(geo_str)))


def schwerpunkt(geo_str):
    """Mittelpunkt der Eckpunkte des grössten Rings (lon, lat)."""
    ringe = [poly[0] for poly in _polygone(geo_str) if poly]
    ring = max(ringe, key=len)
    return sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)


def _im_ring(x, y, ring):
    drin = False
    for i in range(len(ring)):
        x1, y1 = ring[i][:2]
        x2, y2 = ring[i - 1][:2]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            drin = not drin
    return drin


def punkt_in(geo_str, lon, lat):
    for poly in _polygone(geo_str):
        if poly and _im_ring(lon, lat, poly[0]) and not any(_im_ring(lon, lat, loch) for loch in poly[1:]):
            return True
    return False


def _signierte_flaeche(ring):
    s = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        s += x1 * y2 - x2 * y1
    return s / 2


TOLERANZ_GRAD = 3e-7     # ~3 cm: Punkte so nahe an einer Kante gelten als auf der Kante


def _auf_strecke(p, a, b):
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    laenge2 = dx * dx + dy * dy
    if laenge2 == 0:
        return False
    t = ((px - ax) * dx + (py - ay) * dy) / laenge2
    if t <= 1e-9 or t >= 1 - 1e-9:
        return False
    qx, qy = ax + t * dx, ay + t * dy
    return (px - qx) ** 2 + (py - qy) ** 2 <= TOLERANZ_GRAD ** 2


def _ohne_spitzen(pts):
    """Entfernt Spitzen (der Rand läuft auf derselben Linie hin und zurück) und doppelte
    Punkte – solche Stellen kommen in den Kantonsdaten vor und stören das Verschmelzen."""
    pts = list(pts)
    geaendert = True
    while geaendert and len(pts) >= 3:
        geaendert = False
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            if b == a:
                del pts[i]
                geaendert = True
                break
            ux, uy, vx, vy = a[0] - b[0], a[1] - b[1], c[0] - b[0], c[1] - b[1]
            lu, lv = (ux * ux + uy * uy) ** 0.5, (vx * vx + vy * vy) ** 0.5
            if lv == 0 or (abs(ux * vy - uy * vx) <= 1e-3 * lu * lv and ux * vx + uy * vy > 0):
                del pts[i]
                geaendert = True
                break
    return pts


def _aufloesen(ringe):
    """Vereinigt aneinander grenzende Polygone (nur Aussenringe) durch Wegstreichen
    gemeinsamer Kanten. Gibt eine Liste von Polygonen (Ringlisten) zurück oder None,
    wenn das Ergebnis nicht sauber geschlossen werden kann."""
    norm = []
    for ring in ringe:
        pts = [(round(p[0], 7), round(p[1], 7)) for p in ring]
        if pts[0] == pts[-1]:
            pts = pts[:-1]
        pts = _ohne_spitzen(pts)
        if len(pts) < 3:
            continue
        if _signierte_flaeche(pts) < 0:
            pts.reverse()                       # alle gegen den Uhrzeigersinn
        norm.append(pts)
    alle_punkte = {p for r in norm for p in r}
    kanten = []
    for r in norm:
        for i in range(len(r)):
            a, b = r[i], r[(i + 1) % len(r)]
            # Punkte anderer Flächen, die auf dieser Kante liegen (T-Stösse), einfügen
            zwischen = sorted((p for p in alle_punkte if p not in (a, b) and _auf_strecke(p, a, b)),
                              key=lambda p: (p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2)
            kette = [a] + zwischen + [b]
            kanten += [(kette[j], kette[j + 1]) for j in range(len(kette) - 1)]
    zaehler = {}
    for a, b in kanten:
        zaehler[frozenset((a, b))] = zaehler.get(frozenset((a, b)), 0) + 1
    rand = [(a, b) for a, b in kanten if zaehler[frozenset((a, b))] == 1]
    weiter = {}
    for a, b in rand:
        weiter.setdefault(a, []).append(b)
    ringe_neu, offen = [], set(rand)
    while offen:
        start = next(iter(offen))
        ring, kante = [start[0]], start
        for _ in range(len(rand) + 1):
            offen.discard(kante)
            a, b = kante
            if b == ring[0]:
                break
            ring.append(b)
            kandidaten = [(b, c) for c in weiter.get(b, []) if (b, c) in offen]
            if not kandidaten:
                return None
            kante = kandidaten[0]
        else:
            return None
        if len(ring) >= 3:
            ringe_neu.append(ring)
    aussen = [r for r in ringe_neu if _signierte_flaeche(r) > 0]
    loecher = [r for r in ringe_neu if _signierte_flaeche(r) < 0]
    polys = [[r] for r in aussen]
    for loch in loecher:
        ziel = next((p for p in polys if _im_ring(loch[0][0], loch[0][1], p[0])), None)
        if ziel is None:
            return None
        ziel.append(loch)
    return [[[list(pt) for pt in r] + [list(r[0])] for r in poly] for poly in polys]


def vereinigung(flaechen):
    """Umriss aus mehreren Kantonsflächen: aneinander grenzende Flächen werden zu
    einem Umriss verschmolzen (ohne innere Grenzlinien); getrennte bleiben Teilflächen."""
    return vereinige_geometrien([k.geometrie for k in flaechen])


LUECKE_AUTO_M = 0.5      # Spalten bis 0.5 m zwischen Teilflächen werden beim Zuordnen geschlossen
LUECKE_MAX_M = 5         # „Teilflächen verschmelzen“ auf der Parzellenseite schliesst bis 5 m


def vereinige_geometrien(geometrien, luecke_m=LUECKE_AUTO_M):
    """Wie vereinigung(), für GeoJSON-Strings (z. B. Umrisse zusammengelegter Parzellen).
    Teile, die sich bis auf luecke_m Meter berühren (Messungenauigkeit, schmale Spalten),
    werden zu einem Umriss ohne Innenlinien verschmolzen. Weiter auseinander liegende
    Teile bleiben getrennte Teile (MultiPolygon)."""
    polys = [poly for g in geometrien if g for poly in _polygone(g)]
    if not polys:
        return None
    if len(polys) > 1 and all(len(p) == 1 for p in polys):
        ringe = [p[0] for p in polys]
        aufgeloest = None
        for tol in ([0] + [t for t in (0.2, 0.5, 1, 2, 3, 5) if t <= luecke_m]):
            versuch = _aufloesen(_einrasten(ringe, tol) if tol else ringe)
            if versuch and (aufgeloest is None or len(versuch) < len(aufgeloest)):
                aufgeloest = versuch
            if aufgeloest and len(aufgeloest) == 1:
                break
        if aufgeloest:
            polys = aufgeloest
    geom = ({"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1
            else {"type": "MultiPolygon", "coordinates": polys})
    return json.dumps(geom, separators=(",", ":"))


def _metrisch(ringe):
    """Lokale Umrechnung Grad ↔ Meter (genügt für Abstände von wenigen Metern)."""
    import math
    lon0 = sum(p[0] for r in ringe for p in r) / sum(len(r) for r in ringe)
    lat0 = sum(p[1] for r in ringe for p in r) / sum(len(r) for r in ringe)
    fx, fy = 111320 * math.cos(math.radians(lat0)), 110574
    hin = lambda p: ((p[0] - lon0) * fx, (p[1] - lat0) * fy)
    zurueck = lambda q: [q[0] / fx + lon0, q[1] / fy + lat0]
    return hin, zurueck


def _naechster_punkt(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    t = 0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return (a[0] + t * dx, a[1] + t * dy)


def _einrasten(ringe, tol):
    """Rastet Eckpunkte jeder Fläche auf den Rand der anderen ein, wenn sie höchstens
    tol Meter davon entfernt liegen (zuerst auf Eckpunkte, sonst auf Kanten). Danach
    teilen sich die Flächen ihre Grenzen und _aufloesen() kann sie verschmelzen."""
    hin, zurueck = _metrisch(ringe)
    rm = [[hin(p) for p in (r[:-1] if r[0] == r[-1] else r)] for r in ringe]
    for _ in range(2):
        for i, r in enumerate(rm):
            andere = [q for j, q in enumerate(rm) if j != i]
            for n, p in enumerate(r):
                bester, d_best = None, tol
                for q in andere:                     # Eckpunkt in der Nähe?
                    for v in q:
                        d = ((p[0] - v[0]) ** 2 + (p[1] - v[1]) ** 2) ** 0.5
                        if d <= d_best:
                            bester, d_best = v, d
                if bester is None:
                    for q in andere:                 # sonst nächster Punkt auf einer Kante
                        for k in range(len(q)):
                            c = _naechster_punkt(p, q[k], q[(k + 1) % len(q)])
                            d = ((p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2) ** 0.5
                            if d <= d_best:
                                bester, d_best = c, d
                if bester is not None:
                    r[n] = bester
    ergebnis = []
    for r in rm:
        sauber = [p for k, p in enumerate(r) if p != r[k - 1]]       # doppelte Punkte weg
        if len(sauber) >= 3:
            ergebnis.append([zurueck(p) for p in sauber] + [zurueck(sauber[0])])
    return ergebnis


def teile_anzahl(geo_str):
    """Anzahl getrennter Teile eines Umrisses (1 = eine zusammenhängende Fläche)."""
    return len(_polygone(geo_str)) if geo_str else 0


def kleinster_abstand_m(geo_str):
    """Grösster der kleinsten Abstände zwischen den Teilen (Meter) – sagt, ob die Teile
    nur durch einen schmalen Spalt getrennt sind."""
    polys = _polygone(geo_str) if geo_str else []
    if len(polys) < 2:
        return 0
    ringe = [p[0] for p in polys]
    hin, _ = _metrisch(ringe)
    rm = [[hin(p) for p in r] for r in ringe]
    def abstand(a, b):
        return min(((p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2) ** 0.5
                   for p in a for k in range(len(b) - 1) for c in [_naechster_punkt(p, b[k], b[k + 1])])
    # jedes Teil zum nächsten anderen; der grösste dieser Werte bestimmt, ob alles zusammenhängt
    return max(min(min(abstand(rm[i], rm[j]), abstand(rm[j], rm[i])) for j in range(len(rm)) if j != i)
               for i in range(len(rm)))


# ================================================================= Import ====

def wfs_abfrage(betriebnr):
    """GeoJSON (LV95) aller aktuellen Kulturflächen eines Betriebs vom kantonalen WFS."""
    fes = ('<Filter xmlns="http://www.opengis.net/fes/2.0"><PropertyIsEqualTo>'
           f'<ValueReference>betriebnr</ValueReference><Literal>{betriebnr}</Literal>'
           '</PropertyIsEqualTo></Filter>')
    params = {"SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature", "TYPENAMES": WFS_LAYER,
              "SRSNAME": "urn:ogc:def:crs:EPSG::2056", "OUTPUTFORMAT": "application/json", "FILTER": fes}
    with urllib.request.urlopen(f"{WFS_URL}?{urllib.parse.urlencode(params)}", timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def laden(featurecollection, quelle=QUELLE):
    """Speichert die Flächen (GeoJSON in LV95). Bestehende (gleiche geoid) werden
    aktualisiert, die Zuordnung zur Parzelle bleibt. Gibt (neu, aktualisiert) zurück."""
    neu = aktualisiert = 0
    for f in featurecollection.get("features", []):
        pr = f.get("properties") or {}
        if not f.get("geometry") or not pr.get("geoid"):
            continue
        if ist_ignoriert(pr.get("kulffdisplay")):
            alt = KantonFlaeche.query.filter_by(geoid=str(pr["geoid"]), parzelle_id=None).first()
            if alt is not None:
                db.session.delete(alt)
            continue
        k = KantonFlaeche.query.filter_by(geoid=str(pr["geoid"])).first()
        if k is None:
            k = KantonFlaeche(geoid=str(pr["geoid"]))
            db.session.add(k)
            neu += 1
        else:
            aktualisiert += 1
        stand = pr.get("generatedat")
        k.betriebnr = " ".join((pr.get("betriebnr") or "").split()) or None
        k.bewirtschaftungseinheit = pr.get("bewirtschaftungseinheit")
        k.nutzungsart = pr.get("nutzungsart")
        k.nutzung = pr.get("kulffdisplay")
        k.flaeche_m2 = pr.get("flaeche")
        k.geometrie = geometrie_wgs84(f["geometry"])
        k.datenstand = datetime.strptime(stand[:10], "%Y-%m-%d").date() if stand else None
        k.quelle = quelle
    db.session.flush()
    for p in {k.parzelle for k in KantonFlaeche.query.filter(KantonFlaeche.parzelle_id.isnot(None))}:
        umriss_aktualisieren(p)
    return neu, aktualisiert


# ============================================================= Zuordnung ====

def passende_nutzungsarten(code):
    """Nutzungsarten der App, die zu einem kantonalen LNF-Code passen."""
    code = code or ""
    if code in ("0601", "0710", "0545") or code.startswith("05"):
        return {"Ackerfläche", "Gemüse"} if code == "0545" else {"Ackerfläche"}
    if code == "0852":
        return {"Hecken-, Feld- und Ufergehölze"}
    if code.startswith("06"):
        return {"Dauergrünland", "Weide"}
    if code.startswith("07"):
        return {"Dauerkultur"}
    if code.startswith("08") and code != "0898":
        return {"Gemüse"}
    return {"Übrige"}


def _stichworte(nutzung):
    """Aussagekräftige Wörter der kantonalen Nutzung, z. B. „Spargel“, „Zuckerrüben“."""
    text = (nutzung or "").split(" - ", 1)[-1].split("(")[0]
    return [w for w in text.replace(",", " ").split() if len(w) >= 6 and w[0].isupper()
            and w not in ("Übrige", "Extensiv", "Einjährige", "Gemüsekulturen", "Flächen")]


def aktive_flaechen():
    """Alle Kantonsflächen ohne die in der App geteilten Originale (deren Teile zählen)."""
    return KantonFlaeche.query.filter_by(geteilt=False).all()


# ================================================================ Teilen ====

def _halbebene(ring, a, b, oben):
    """Schneidet einen Ring (Meter) an der Geraden a→b ab: oben=True behält die linke Seite."""
    def seite(p):
        return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    aus = []
    for i in range(len(ring)):
        P, Q = ring[i], ring[(i + 1) % len(ring)]
        sp, sq = seite(P), seite(Q)
        p_in, q_in = (sp >= 0) == oben, (sq >= 0) == oben
        if p_in:
            aus.append(P)
        if p_in != q_in:
            t = sp / (sp - sq)
            aus.append((P[0] + t * (Q[0] - P[0]), P[1] + t * (Q[1] - P[1])))
    return aus


def teilen(k, linie):
    """Teilt die Kantonsfläche k entlang einer Geraden durch die zwei Punkte ``linie``
    ([[lon, lat], [lon, lat]], wird beidseitig verlängert) in zwei Teile. Die Originalfläche
    bleibt erhalten (geteilt, ohne Zuordnung). Die Kantons-m² werden im Verhältnis der
    Teilflächen aufgeteilt. Gibt die zwei Teile zurück (Teil 1 = links der Linie in
    Zeichenrichtung). Wirft ValueError. Committet nicht."""
    if k.geteilt:
        raise ValueError("Diese Kantonsfläche ist bereits geteilt.")
    if len(linie) < 2 or linie[0] == linie[-1]:
        raise ValueError("Bitte eine Schnittlinie mit zwei verschiedenen Punkten angeben.")
    polys = _polygone(k.geometrie)
    if len(polys) != 1 or len(polys[0]) != 1:
        raise ValueError("Nur Flächen aus einem Stück ohne Löcher können geteilt werden.")
    ring = polys[0][0]
    hin, zurueck = _metrisch([ring, linie])
    rm = [hin(p) for p in (ring[:-1] if ring[0] == ring[-1] else ring)]
    a, b = hin(linie[0]), hin(linie[-1])
    teile = []
    for oben in (True, False):
        r = _ohne_spitzen([tuple(p) for p in _halbebene(rm, a, b, oben)])
        if len(r) < 3 or abs(_signierte_flaeche(r)) < 1:       # < 1 m²
            raise ValueError("Die Linie schneidet die Fläche nicht – bitte quer durch die Fläche ziehen.")
        teile.append(r)
    m2 = [abs(_signierte_flaeche(r)) for r in teile]
    alt_parzelle = k.parzelle
    neue = []
    for i, (r, flaeche) in enumerate(zip(teile, m2), 1):
        geom = {"type": "Polygon", "coordinates": [[zurueck(p) for p in r] + [zurueck(r[0])]]}
        t = KantonFlaeche(geoid=f"{k.geoid}-T{i}", betriebnr=k.betriebnr,
                          bewirtschaftungseinheit=k.bewirtschaftungseinheit, nutzungsart=k.nutzungsart,
                          nutzung=k.nutzung, flaeche_m2=round((k.flaeche_m2 or sum(m2)) * flaeche / sum(m2), 1),
                          geometrie=json.dumps(geom, separators=(",", ":")), datenstand=k.datenstand,
                          quelle=k.quelle, teil_von=k)
        db.session.add(t)
        neue.append(t)
    k.geteilt = True
    k.parzelle_id = None
    k.automatisch = False
    db.session.flush()
    if alt_parzelle is not None:
        umriss_aktualisieren(alt_parzelle)
    return neue


def teilung_aufheben(k):
    """Macht die Teilung rückgängig (k = Original oder ein Teil): Teile weg, Original wieder
    aktiv (ohne Zuordnung). Umrisse der betroffenen Parzellen werden neu gebildet."""
    original = k.teil_von or k
    if not original.geteilt:
        raise ValueError("Diese Kantonsfläche ist nicht geteilt.")
    betroffen = {t.parzelle for t in original.teile} - {None}
    for t in list(original.teile):
        db.session.delete(t)
    original.geteilt = False
    db.session.flush()
    for p in betroffen:
        umriss_aktualisieren(p)
    return original


def zuordenbare_parzellen():
    """Aktuelle Parzellen/Schläge plus ruhende Stammparzellen, deren Schläge aktiv sind
    (die Parzelle ist die feste Einheit mit Umriss – ihr kann man Kantonsflächen zuordnen)."""
    ruhend = [p for p in Parzelle.query.filter(Parzelle.gueltig_bis.isnot(None)).all()
              if parzellen_modul.zusammenfuehrbar(p)]
    return parzellen_modul.sortiert(aktuelle_parzellen() + ruhend)


def aktuelle_parzellen():
    return [p for p in Parzelle.query.filter(Parzelle.gueltig_bis.is_(None)).all()]


def vorschlaege(flaechen=None):
    """{kanton_flaeche.id: (parzelle, grund)} für Flächen ohne Zuordnung.
    1. Schwerpunkt liegt im (gezeichneten) Umriss einer aktuellen Parzelle.
    2. Fläche weicht höchstens 5 % ab und die Nutzung passt (jede Parzelle einmal,
       beste Übereinstimmung zuerst).
    3. Wie 2, aber mit der Summe aller Flächen derselben Bewirtschaftungseinheit."""
    flaechen = flaechen if flaechen is not None else aktive_flaechen()
    offen = [k for k in flaechen if k.parzelle_id is None]
    parzellen = aktuelle_parzellen()
    vergeben = {k.parzelle_id for k in flaechen if k.parzelle_id}
    ergebnis = {}
    for k in offen:
        lon, lat = schwerpunkt(k.geometrie)
        for p in parzellen:
            if p.geometrie and not any(kf.id == k.id for kf in p.kanton_flaechen) \
                    and not KantonFlaeche.query.filter_by(parzelle_id=p.id).count() \
                    and punkt_in(p.geometrie, lon, lat):
                ergebnis[k.id] = (p, "liegt im gezeichneten Umriss")
                break

    def nach_flaeche(gruppen, grund):
        paare = []
        for ks, ha, code in gruppen:
            for p in parzellen:
                if p.id in vergeben or not p.flaeche_ha:
                    continue
                if p.nutzungsart not in passende_nutzungsarten(code):
                    continue
                diff = abs(p.flaeche_ha - ha) / p.flaeche_ha
                # Stichwort der Nutzung im Parzellennamen (z. B. „Spargel“) wiegt stärker als die Fläche
                name_passt = any(w.lower() in (p.name or "").lower() for k in ks for w in _stichworte(k.nutzung))
                if diff <= (2 * FLAECHEN_TOLERANZ if name_passt else FLAECHEN_TOLERANZ):
                    paare.append((diff - (1 if name_passt else 0), ks, p, ha))
        for diff, ks, p, ha in sorted(paare, key=lambda x: x[0]):
            if p.id in vergeben or any(k.id in ergebnis for k in ks):
                continue
            for k in ks:
                ergebnis[k.id] = (p, grund.format(ha=ha, p=p.flaeche_ha))
            vergeben.add(p.id)

    vergeben |= {p.id for p, _ in ergebnis.values()}
    nach_flaeche([([k], k.flaeche_ha or 0, k.nutzungsart) for k in offen if k.id not in ergebnis],
                 "Fläche {ha:.2f} ha ≈ {p:.2f} ha, Nutzung passt")
    bwe = {}
    for k in offen:
        if k.id not in ergebnis and k.bewirtschaftungseinheit:
            bwe.setdefault(k.bewirtschaftungseinheit, []).append(k)
    gruppen = []
    for ks in bwe.values():
        if len(ks) > 1:
            haupt = max(ks, key=lambda k: k.flaeche_m2 or 0)
            gruppen.append((ks, sum(k.flaeche_ha or 0 for k in ks), haupt.nutzungsart))
    nach_flaeche(gruppen, "Bewirtschaftungseinheit zusammen {ha:.2f} ha ≈ {p:.2f} ha")
    return ergebnis


# ====================================================== Teilflächen-Gruppen ====

BERUEHRUNG_GRAD = 1e-6     # ~10 cm: so nahe gelten zwei Flächen als aneinander grenzend


def _punkte_und_kanten(geo_str):
    punkte, kanten = set(), []
    for poly in _polygone(geo_str):
        for ring in poly:
            pts = [(round(p[0], 7), round(p[1], 7)) for p in ring]
            punkte.update(pts)
            kanten += [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    xs = [p[0] for p in punkte] or [0]
    ys = [p[1] for p in punkte] or [0]
    return punkte, kanten, (min(xs), min(ys), max(xs), max(ys))


def _nahe_strecke(p, a, b, tol):
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    t = 0 if l2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / l2))
    return (px - ax - t * dx) ** 2 + (py - ay - t * dy) ** 2 <= tol * tol


def nachbarschaft(flaechen):
    """{id: {ids der angrenzenden Flächen}} – Flächen grenzen an, wenn sie einen
    Eckpunkt teilen oder ein Eckpunkt der einen auf einer Kante der anderen liegt."""
    info = {k.id: _punkte_und_kanten(k.geometrie) for k in flaechen if k.geometrie}
    nb = {i: set() for i in info}
    ids = list(info)
    t = BERUEHRUNG_GRAD
    for x, i in enumerate(ids):
        pi, ki, bi = info[i]
        for j in ids[x + 1:]:
            pj, kj, bj = info[j]
            if bi[0] > bj[2] + t or bj[0] > bi[2] + t or bi[1] > bj[3] + t or bj[1] > bi[3] + t:
                continue
            if pi & pj or any(_nahe_strecke(p, a, b, t) for p in pi for a, b in kj)                     or any(_nahe_strecke(p, a, b, t) for p in pj for a, b in ki):
                nb[i].add(j)
                nb[j].add(i)
    return nb


def _zusammenhaengende_teilmengen(ids, nb, max_groesse=4):
    """Alle zusammenhängenden Teilmengen (2..max_groesse Flächen) eines Nachbarschaftsgraphen."""
    gefunden, gesehen = set(), set()
    stapel = [frozenset([i]) for i in ids]
    while stapel:
        m = stapel.pop()
        if m in gesehen:
            continue
        gesehen.add(m)
        if len(m) >= 2:
            gefunden.add(m)
        if len(m) < max_groesse:
            stapel += [m | {j} for i in m for j in nb.get(i, ()) if j in ids and j not in m]
    return gefunden


def gruppen_vorschlaege(flaechen=None):
    """Vorschläge „mehrere Kantonsflächen = eine Parzelle“ (nur Vorschläge, nichts wird
    zugeordnet). Gibt eine Liste {parzelle, flaechen, ha, grund} zurück.
    1. Mehrere offene Flächen liegen im vorhandenen Umriss einer Parzelle und ihre Summe
       passt (±5 %) zur Parzellenfläche.
    2. Aneinander grenzende offene Flächen desselben Betriebs, deren Summe (±5 %) zur
       Fläche einer Parzelle ohne Kantonsfläche passt und deren Nutzung passt."""
    flaechen = flaechen if flaechen is not None else aktive_flaechen()
    offen = [k for k in flaechen if k.parzelle_id is None and k.geometrie]
    if len(offen) < 2:
        return []
    nach_id = {k.id: k for k in offen}
    parzellen = parzellen_modul.sortiert(aktuelle_parzellen())
    mit_kanton = {k.parzelle_id for k in flaechen if k.parzelle_id}
    ergebnis, benutzt, vergeben = [], set(), set()

    def passt(ha, p, tol=FLAECHEN_TOLERANZ):
        return p.flaeche_ha and abs(ha - p.flaeche_ha) <= tol * p.flaeche_ha

    # 1. im vorhandenen Umriss
    for p in parzellen:
        if not p.geometrie or p.id in mit_kanton:
            continue
        drin = [k for k in offen if k.id not in benutzt and punkt_in(p.geometrie, *schwerpunkt(k.geometrie))]
        ha = sum(k.flaeche_ha or 0 for k in drin)
        if len(drin) >= 2 and passt(ha, p):
            ergebnis.append({"parzelle": p, "flaechen": drin, "ha": round(ha, 4),
                             "grund": f"liegen im Umriss von {p.anzeige}, zusammen {ha:.2f} ha ≈ {p.flaeche_ha:.2f} ha"})
            benutzt.update(k.id for k in drin)
            vergeben.add(p.id)

    # 2. aneinander grenzende Flächen, Summe passt zur Fläche einer Parzelle
    rest = [k for k in offen if k.id not in benutzt]
    nb = nachbarschaft(rest)
    kandidaten = []
    for betrieb in {k.betriebnr for k in rest}:
        ids = {k.id for k in rest if k.betriebnr == betrieb}
        for m in _zusammenhaengende_teilmengen(ids, nb):
            ks = [nach_id[i] for i in m]
            ha = sum(k.flaeche_ha or 0 for k in ks)
            for p in parzellen:
                if p.id in mit_kanton or p.id in vergeben or not passt(ha, p):
                    continue
                if not all(p.nutzungsart in passende_nutzungsarten(k.nutzungsart) for k in ks):
                    continue
                name_passt = any(w.lower() in (p.name or "").lower() for k in ks for w in _stichworte(k.nutzung))
                diff = abs(ha - p.flaeche_ha) / p.flaeche_ha
                kandidaten.append((diff - (1 if name_passt else 0), -len(ks), ks, p, ha))
    for _, _, ks, p, ha in sorted(kandidaten, key=lambda x: (x[0], x[1])):
        if p.id in vergeben or any(k.id in benutzt for k in ks):
            continue
        ergebnis.append({"parzelle": p, "flaechen": sorted(ks, key=lambda k: -(k.flaeche_m2 or 0)), "ha": round(ha, 4),
                         "grund": f"{len(ks)} angrenzende Flächen, zusammen {ha:.2f} ha ≈ {p.flaeche_ha:.2f} ha"})
        benutzt.update(k.id for k in ks)
        vergeben.add(p.id)
    return ergebnis


def umriss_aktualisieren(p, erzwingen=False):
    """Umriss + geographische Fläche der Parzelle aus ihren Kantonsflächen – nur, wenn
    die Parzelle noch keinen festen Umriss hat (oder ``erzwingen``, bewusst ausgelöst auf
    der Parzellenseite, danach ist er fest). Feste Umrisse ändern sich durch Zuordnen/Lösen
    von Kantonsflächen, Teilen, Zusammenführen und neue Kantonsdaten nicht mehr."""
    flaechen = KantonFlaeche.query.filter_by(parzelle_id=p.id).all()
    if not flaechen or (p.umriss_manuell and not erzwingen):
        return
    if p.umriss_verschmolzen:
        p.geometrie = vereinige_geometrien([k.geometrie for k in flaechen], luecke_m=LUECKE_MAX_M)
    else:
        p.geometrie = vereinigung(flaechen)
    p.geo_flaeche_ha = round(sum(k.flaeche_m2 or 0 for k in flaechen) / 10000, 4)
    if erzwingen:
        p.umriss_manuell = True          # bewusst neu gebildet: wieder fest
    if p.entstehung == "Teilung" and len(p.vorgaenger) == 1:
        import einteilung                # Schlag: die Parzelle selbst behält/erhält ihren Umriss
        einteilung.umriss_ergaenzen(p)


def flaechen_uebertragen(von, nach):
    """Kantonsflächen der Parzellen ``von`` auf die Parzellen ``nach`` übertragen
    (Teilen, Zusammenführen, Zusammenlegen, Storno). Bei einem Ziel gehen alle dorthin;
    bei mehreren Zielen (Schläge) eine Fläche nur dann, wenn ihr Schwerpunkt im Umriss
    eines Ziels liegt und sie nicht wesentlich grösser ist als dieses – sonst bleibt sie,
    wo sie ist. Die Umrisse der Ziele mit Kantonsflächen werden neu gebildet.
    Gibt die Anzahl übertragener Flächen zurück. Committet nicht."""
    ids = [p.id for p in von if p.id]
    if not ids or not nach:
        return 0
    db.session.flush()
    flaechen = KantonFlaeche.query.filter(KantonFlaeche.parzelle_id.in_(ids)).all()
    uebertragen = 0
    for k in flaechen:
        ziel = None
        if len(nach) == 1:
            ziel = nach[0]
        elif k.geometrie:
            lon, lat = schwerpunkt(k.geometrie)
            ziel = next((n for n in nach if n.geometrie and punkt_in(n.geometrie, lon, lat)
                         and (k.flaeche_ha or 0) <= 1.1 * (n.flaeche_ha or 0)), None)
        if ziel is not None:
            k.parzelle_id = ziel.id
            uebertragen += 1
    db.session.flush()
    for n in nach:
        umriss_aktualisieren(n)
    return uebertragen


def zuordnen(k, parzelle, automatisch=False):
    """Kantonsfläche einer Parzelle zuordnen (None = lösen). Die Umrisse beider
    betroffenen Parzellen werden neu berechnet; bleibt eine ohne Kantonsfläche,
    behält sie ihren bisherigen Umriss."""
    alt = k.parzelle
    k.parzelle_id = parzelle.id if parzelle else None
    k.automatisch = bool(parzelle) and automatisch
    db.session.flush()
    for p in {alt, parzelle} - {None}:
        umriss_aktualisieren(p)


# ============================================================== Abgleich ====

def aktuelle_kultur_name(p):
    if p.aktuelle_kultur:
        return p.aktuelle_kultur.name
    try:
        from arbeitsvorgaenge import kultur_perioden
        haupt = [x for x in kultur_perioden(p) if not x["zwischen"] and x["rolle"] != "Schlag"]
        return f"{haupt[0]['kultur'].name} ({haupt[0]['jahr']})" if haupt else None
    except Exception:   # Kulturhistorie ist nur Zusatzinfo
        return None


def abgleich():
    flaechen = aktive_flaechen()
    zeilen = []
    for p in zuordenbare_parzellen():
        ks = [k for k in flaechen if k.parzelle_id == p.id]
        if not ks:
            continue
        kanton_ha = round(sum(k.flaeche_m2 or 0 for k in ks) / 10000, 4)
        diff = round(kanton_ha - (p.flaeche_ha or 0), 4)
        zeilen.append({"parzelle": p, "app_ha": p.flaeche_ha, "kanton_ha": kanton_ha, "diff": diff,
                       "abweichung": abs(diff) >= 0.02 and abs(diff) >= 0.02 * (p.flaeche_ha or 0),
                       "app_kultur": aktuelle_kultur_name(p), "app_nutzungsart": p.nutzungsart,
                       "kanton_nutzung": sorted({k.nutzung for k in ks}),
                       "nutzung_passt": all(p.nutzungsart in passende_nutzungsarten(k.nutzungsart) for k in ks)})
    ohne_parzelle = [k for k in flaechen if k.parzelle_id is None]
    ohne_kanton = [p for p in parzellen_modul.sortiert(aktuelle_parzellen())
                   if not any(k.parzelle_id == p.id for k in flaechen)]
    return {"zeilen": zeilen, "ohne_parzelle": ohne_parzelle, "ohne_kanton": ohne_kanton,
            "summe_kanton": round(sum(k.flaeche_m2 or 0 for k in flaechen) / 10000, 2),
            "summe_app": round(sum(p.flaeche_ha or 0 for p in aktuelle_parzellen()), 2)}


# ================================================================ Routen ====

def register_kantonsflaechen_routes(app):
    def admin_required(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_admin:
                flash("Nur Admins dürfen das.", "error")
                return redirect(url_for("kantonsflaechen"))
            return view(*args, **kwargs)
        return wrapped

    @app.route("/kantonsflaechen")
    @login_required
    def kantonsflaechen():
        flaechen = sorted(aktive_flaechen(),
                          key=lambda k: (k.bewirtschaftungseinheit or "", -(k.flaeche_m2 or 0)))
        vorschlag = vorschlaege(flaechen)
        # offen = ohne Zuordnung oder nur automatisch (ungeprüft) zugeordnet; die Karte zeigt nur diese
        offen = [k for k in flaechen if k.parzelle_id is None or k.automatisch]
        zugeordnet = [k for k in flaechen if k.parzelle_id is not None and not k.automatisch]
        feats = []
        for k in offen:
            p = k.parzelle
            feats.append({"type": "Feature", "geometry": json.loads(k.geometrie), "properties": {
                "id": k.id, "nummer": p.nummer if p else None,
                "name": (p.name if p else k.nutzung.split(" - ", 1)[-1][:28] if k.nutzung else "?"),
                "ha": k.flaeche_ha, "aktuell": p is not None,
                "url": url_for("parzelle_detail", pid=p.id) if p else None,
            }})
        parzellen = zuordenbare_parzellen()
        # zugeordnete Flächen nach Parzelle gruppiert (Reihenfolge wie die Parzellenliste)
        nach_parzelle = {}
        for k in zugeordnet:
            nach_parzelle.setdefault(k.parzelle_id, []).append(k)
        reihenfolge = {p.id: i for i, p in enumerate(parzellen_modul.sortiert(
            [k.parzelle for k in zugeordnet if k.parzelle] or []))}
        zugeordnet_gruppen = [{"parzelle": ks[0].parzelle, "flaechen": ks,
                               "ha": round(sum(k.flaeche_m2 or 0 for k in ks) / 10000, 4),
                               "teile": teile_anzahl(ks[0].parzelle.geometrie)}
                              for pid, ks in sorted(nach_parzelle.items(), key=lambda x: reihenfolge.get(x[0], 0))]
        gruppen = gruppen_vorschlaege(flaechen)
        in_gruppe = {k.id: g for g in gruppen for k in g["flaechen"]}
        zentren = {p.id: [round(c, 6) for c in schwerpunkt(p.geometrie)] for p in parzellen if p.geometrie}
        k_zentren = {k.id: [round(c, 6) for c in schwerpunkt(k.geometrie)] for k in flaechen if k.geometrie}
        stand = max((k.datenstand for k in flaechen if k.datenstand), default=None)
        return render_template("kantonsflaechen.html", flaechen=flaechen, vorschlag=vorschlag,
                               offen=offen, zugeordnet=zugeordnet, zugeordnet_gruppen=zugeordnet_gruppen,
                               gruppen=gruppen, in_gruppe=in_gruppe, zentren=zentren, k_zentren=k_zentren,
                               parzellen=parzellen, karte={"type": "FeatureCollection", "features": feats},
                               abgleich=abgleich(), stand=stand, quelle=QUELLE,
                               betriebe=sorted({k.betriebnr for k in flaechen if k.betriebnr in EIGENE_BETRIEBE}),
                               eigene_betriebe=EIGENE_BETRIEBE)

    @app.route("/kantonsflaechen/zuordnen", methods=["POST"])
    @admin_required
    def kantonsflaechen_zuordnen():
        geaendert = 0
        for k in aktive_flaechen():
            feld = f"parzelle_{k.id}"
            if feld not in request.form:
                continue
            raw = request.form.get(feld) or ""
            p = db.session.get(Parzelle, int(raw)) if raw.isdigit() else None
            if raw and p is None:
                continue
            if (p.id if p else None) != k.parzelle_id or (p and k.automatisch):
                zuordnen(k, p)
                geaendert += 1
        db.session.commit()
        flash(f"{geaendert} Zuordnung(en) gespeichert. Die Umrisse der Parzellen wurden aktualisiert.", "success")
        return redirect(url_for("kantonsflaechen"))

    @app.route("/kantonsflaechen/auswahl-zuordnen", methods=["POST"])
    @admin_required
    def kantonsflaechen_auswahl_zuordnen():
        ids = [int(x) for x in request.form.getlist("auswahl") if x.isdigit()]
        ks = [k for k in (db.session.get(KantonFlaeche, i) for i in ids) if k is not None]
        raw = request.form.get("parzelle") or ""
        p = db.session.get(Parzelle, int(raw)) if raw.isdigit() else None
        if not ks:
            flash("Keine Kantonsfläche ausgewählt – bitte Häkchen in der Liste setzen oder Flächen in der Karte anklicken.", "error")
            return redirect(url_for("kantonsflaechen"))
        if p is None:
            flash("Bitte die Parzelle wählen, der die ausgewählten Flächen zugeordnet werden sollen.", "error")
            return redirect(url_for("kantonsflaechen"))
        for k in ks:
            zuordnen(k, p)
        db.session.commit()
        alle = KantonFlaeche.query.filter_by(parzelle_id=p.id).all()
        kanton_ha = sum(k.flaeche_m2 or 0 for k in alle) / 10000
        diff = kanton_ha - (p.flaeche_ha or 0)
        flash(f"{len(ks)} Fläche(n) ({sum(k.flaeche_ha or 0 for k in ks):.2f} ha) „{p.anzeige}“ zugeordnet. "
              f"{p.anzeige} hat jetzt {len(alle)} Kantonsfläche(n), zusammen {kanton_ha:.2f} ha – "
              f"in der App {p.flaeche_ha or 0:.2f} ha (Differenz {diff:+.2f} ha). Der Umriss wurde neu gebildet.",
              "success" if abs(diff) <= 0.05 * (p.flaeche_ha or 0) else "warning")
        return redirect(url_for("kantonsflaechen"))

    @app.route("/kantonsflaechen/<int:kid>/loesen", methods=["POST"])
    @admin_required
    def kantonsflaeche_loesen(kid):
        k = db.session.get(KantonFlaeche, kid)
        if k is not None and k.parzelle is not None:
            p = k.parzelle
            zuordnen(k, None)
            db.session.commit()
            flash(f"Teilfläche „{k.nutzung}“ ({k.flaeche_ha:.2f} ha) von „{p.anzeige}“ gelöst.", "success")
        return redirect(url_for("kantonsflaechen"))

    @app.route("/parzellen/<int:pid>/umriss-verschmelzen", methods=["POST"])
    @admin_required
    def parzelle_umriss_verschmelzen(pid):
        p = db.session.get(Parzelle, pid)
        if p is None or not KantonFlaeche.query.filter_by(parzelle_id=pid).count():
            flash("Diese Parzelle hat keine Kantonsflächen.", "error")
            return redirect(url_for("parzellen_liste"))
        p.umriss_verschmolzen = not request.form.get("aufheben")
        umriss_aktualisieren(p, erzwingen=True)
        db.session.commit()
        if not p.umriss_verschmolzen:
            flash(f"Verschmelzen aufgehoben: der Umriss von „{p.anzeige}“ zeigt wieder die einzelnen Teile.", "success")
        elif teile_anzahl(p.geometrie) == 1:
            flash(f"Die Teilflächen von „{p.anzeige}“ sind jetzt eine Fläche.", "success")
        else:
            flash(f"„{p.anzeige}“: die Teile liegen zu weit auseinander (mehr als {LUECKE_MAX_M} m) "
                  f"und konnten nicht verschmolzen werden.", "warning")
        return redirect(url_for("parzelle_detail", pid=pid))

    @app.route("/parzellen/<int:pid>/umriss-aus-kanton", methods=["POST"])
    @admin_required
    def parzelle_umriss_aus_kanton(pid):
        p = db.session.get(Parzelle, pid)
        if p is None or not KantonFlaeche.query.filter_by(parzelle_id=pid).count():
            flash("Diese Parzelle hat keine Kantonsflächen.", "error")
            return redirect(url_for("parzellen_liste"))
        umriss_aktualisieren(p, erzwingen=True)
        db.session.commit()
        flash(f"Der Umriss von „{p.anzeige}“ wurde aus den Kantonsflächen neu gebildet und ist wieder fest.", "success")
        return redirect(url_for("parzelle_detail", pid=pid))

    def umriss_info(p):
        """Für die Parzellenseite: besteht der Umriss aus mehreren Teilen? (None ohne Kantonsflächen)"""
        anzahl = KantonFlaeche.query.filter_by(parzelle_id=p.id).count()
        if not p.geometrie or not (anzahl or p.umriss_manuell):
            return None
        if p.umriss_manuell:
            return {"flaechen": anzahl, "manuell": True, "teile": 1}
        teile = teile_anzahl(p.geometrie)
        abstand = kleinster_abstand_m(p.geometrie) if teile > 1 else 0
        return {"flaechen": anzahl, "teile": teile, "abstand": abstand, "max_m": LUECKE_MAX_M,
                "verschmelzbar": teile > 1 and abstand <= LUECKE_MAX_M, "verschmolzen": p.umriss_verschmolzen,
                "manuell": p.umriss_manuell}

    app.jinja_env.globals["umriss_info"] = umriss_info

    @app.route("/kantonsflaechen/<int:kid>/teilen", methods=["GET", "POST"])
    @admin_required
    def kantonsflaeche_teilen(kid):
        k = db.session.get(KantonFlaeche, kid)
        if k is None or k.geteilt:
            flash("Diese Kantonsfläche gibt es nicht (mehr) oder sie ist bereits geteilt.", "error")
            return redirect(url_for("kantonsflaechen"))
        if request.method == "POST":
            try:
                linie = json.loads(request.form.get("linie") or "[]")
                teile = teilen(k, [[float(x), float(y)] for x, y in linie])
            except (ValueError, TypeError) as e:
                db.session.rollback()
                flash(str(e) if isinstance(e, ValueError) and str(e) else "Ungültige Schnittlinie.", "error")
                return redirect(url_for("kantonsflaeche_teilen", kid=kid))
            db.session.commit()
            flash(f"„{k.nutzung}“ ({k.flaeche_ha:.2f} ha) geteilt: Teil 1 {teile[0].flaeche_ha:.2f} ha, "
                  f"Teil 2 {teile[1].flaeche_ha:.2f} ha. Beide Teile stehen jetzt unter „Offen“ und können "
                  f"einzeln zugeordnet werden.", "success")
            return redirect(url_for("kantonsflaechen") + f"#k{teile[0].id}")
        nachbarn = [x for x in aktive_flaechen() if x.id != k.id]
        lon, lat = schwerpunkt(k.geometrie)
        nahe = [x for x in nachbarn if abs(schwerpunkt(x.geometrie)[0] - lon) < 0.006
                and abs(schwerpunkt(x.geometrie)[1] - lat) < 0.004]
        feats = [{"type": "Feature", "geometry": json.loads(x.geometrie), "properties": {
            "id": x.id, "nummer": x.parzelle.nummer if x.parzelle else None,
            "name": (x.parzelle.name if x.parzelle else (x.nutzung or "").split(" - ", 1)[-1][:24]),
            "ha": x.flaeche_ha, "aktuell": True}} for x in nahe]
        return render_template("kantonsflaeche_teilen.html", k=k, flaeche=json.loads(k.geometrie),
                               nachbarn={"type": "FeatureCollection", "features": feats})

    @app.route("/kantonsflaechen/<int:kid>/teilung-aufheben", methods=["POST"])
    @admin_required
    def kantonsflaeche_teilung_aufheben(kid):
        k = db.session.get(KantonFlaeche, kid)
        try:
            original = teilung_aufheben(k) if k else None
        except ValueError as e:
            db.session.rollback()
            flash(str(e), "error")
            return redirect(url_for("kantonsflaechen"))
        db.session.commit()
        if original:
            flash(f"Teilung aufgehoben: „{original.nutzung}“ ({original.flaeche_ha:.2f} ha) ist wieder eine Fläche "
                  f"(ohne Zuordnung).", "success")
        return redirect(url_for("kantonsflaechen"))
    app.jinja_env.globals["kanton_flaechen_anzahl"] = lambda: len(aktive_flaechen())
