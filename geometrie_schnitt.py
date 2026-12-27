"""Schnitt von Umrissen (ohne externe Geometrie-Bibliothek).

Wird für Schläge gebraucht: Ein Schlag liegt immer innerhalb seiner Parzelle. Gezeichnete
Schlaggrenzen werden deshalb auf den (festen) Umriss der Parzelle zugeschnitten.

Verfahren (Kanten-Klassifikation): Alle Kanten beider Umrisse werden an ihren Schnitt-
punkten aufgeteilt. Vom Schlag bleiben die Kantenstücke, die innerhalb der Parzelle liegen,
von der Parzelle die Stücke innerhalb des Schlags; gemeinsame Grenzstücke (gleiche Richtung)
einmal. Die Stücke werden zu Ringen verkettet. Gerechnet wird in Metern (lokale Projektion),
Punkte näher als 5 mm gelten als gleich.
"""
import json
import math

TOL = 0.005          # Meter


def _polygone(geo):
    import parzellen
    return list(parzellen._polygone(json.loads(geo) if isinstance(geo, str) else geo))


def _offen(ring):
    pts = [tuple(p[:2]) for p in ring]
    if len(pts) > 1 and pts[0] == pts[-1]:
        pts = pts[:-1]
    return pts


def _flaeche(r):
    s = 0.0
    for i in range(len(r)):
        x1, y1 = r[i]
        x2, y2 = r[(i + 1) % len(r)]
        s += x1 * y2 - x2 * y1
    return s / 2


def _projektion(polys):
    pts = [p for poly in polys for r in poly for p in r]
    lon0 = sum(p[0] for p in pts) / len(pts)
    lat0 = sum(p[1] for p in pts) / len(pts)
    fx, fy = 111320 * math.cos(math.radians(lat0)), 110574
    return (lambda p: ((p[0] - lon0) * fx, (p[1] - lat0) * fy),
            lambda q: [round(q[0] / fx + lon0, 8), round(q[1] / fy + lat0, 8)])


class _Punkte:
    """Punkte, die näher als TOL beieinander liegen, werden zu einem Punkt."""
    def __init__(self):
        self.gitter = {}

    def __call__(self, p):
        gx, gy = int(math.floor(p[0] / TOL)), int(math.floor(p[1] / TOL))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for q in self.gitter.get((gx + dx, gy + dy), ()):
                    if (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2 <= TOL * TOL:
                        return q
        p = (p[0], p[1])
        self.gitter.setdefault((gx, gy), []).append(p)
        return p


def _ringe(geo, hin, pkt):
    """Ringe in Metern: Aussenringe gegen, Löcher im Uhrzeigersinn. Liste von Polygonen."""
    polys = []
    for poly in _polygone(geo):
        rs = []
        for k, r in enumerate(poly):
            pts = []
            for p in _offen(r):
                q = pkt(hin(p))
                if not pts or pts[-1] != q:
                    pts.append(q)
            if len(pts) > 1 and pts[0] == pts[-1]:
                pts.pop()
            from kantonsflaechen import _ohne_spitzen
            pts = _ohne_spitzen(pts)            # Spitzen (hin und zurück) stören das Verketten
            if len(pts) < 3:
                continue
            a = _flaeche(pts)
            if (k == 0 and a < 0) or (k > 0 and a > 0):
                pts.reverse()
            rs.append(pts)
        if rs:
            polys.append(rs)
    return polys


def _kanten(polys):
    return [(r[i], r[(i + 1) % len(r)]) for poly in polys for r in poly for i in range(len(r))]


def _im_ring(x, y, ring):
    drin = False
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[i - 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            drin = not drin
    return drin


def _innen(p, polys):
    return any(_im_ring(p[0], p[1], poly[0]) and not any(_im_ring(p[0], p[1], h) for h in poly[1:])
               for poly in polys)


def _abstand_strecke(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    t = 0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy)), t


def _teilen(kanten, andere, pkt):
    """Teilt jede Kante an Schnittpunkten mit den anderen Kanten und an Eckpunkten
    der anderen, die auf ihr liegen."""
    ergebnis = []
    for a, b in kanten:
        ts = {0.0: a, 1.0: b}
        lx, ly = b[0] - a[0], b[1] - a[1]
        laenge = math.hypot(lx, ly)
        if laenge == 0:
            continue
        for c, d in andere:
            for v in (c, d):                                   # Eckpunkt auf der Kante
                dist, t = _abstand_strecke(v, a, b)
                if dist <= TOL and 0 < t < 1:
                    ts[t] = v
            mx, my = d[0] - c[0], d[1] - c[1]
            nenner = lx * my - ly * mx
            # (fast) parallele Kanten: kein Schnittpunkt rechnen – Überlappungen erledigen die
            # Eckpunkte oben; sonst entstehen auf gemeinsamen Rändern Scheinpunkte
            if abs(nenner) < 1e-12 or abs(nenner) < 1e-8 * laenge * math.hypot(mx, my):
                continue
            t = ((c[0] - a[0]) * my - (c[1] - a[1]) * mx) / nenner
            u = ((c[0] - a[0]) * ly - (c[1] - a[1]) * lx) / nenner
            if 0 < t < 1 and -1e-9 <= u <= 1 + 1e-9:
                ts[t] = pkt((a[0] + t * lx, a[1] + t * ly))
        punkte = [ts[t] for t in sorted(ts)]
        for i in range(len(punkte) - 1):
            if punkte[i] != punkte[i + 1]:
                ergebnis.append((punkte[i], punkte[i + 1]))
    return ergebnis


def _auf_rand(p, kanten):
    return any(_abstand_strecke(p, a, b)[0] <= TOL for a, b in kanten)


def _verketten(kanten):
    ab = {}
    for k in kanten:
        ab.setdefault(k[0], []).append(k)
    offen = set(kanten)
    ringe = []
    while offen:
        start = next(iter(offen))
        offen.discard(start)
        ring, k = [start[0]], start
        for _ in range(len(kanten) + 1):
            if k[1] == ring[0]:
                break
            ring.append(k[1])
            kandidaten = [n for n in ab.get(k[1], []) if n in offen]
            if not kandidaten:
                ring = None
                break
            if len(kandidaten) > 1:   # Berührungspunkt: die am stärksten rechts abbiegende Kante
                rein = math.atan2(k[1][1] - k[0][1], k[1][0] - k[0][0])
                def drehung(n):
                    w = math.atan2(n[1][1] - n[0][1], n[1][0] - n[0][0]) - rein
                    return (w + math.pi) % (2 * math.pi)
                kandidaten.sort(key=drehung)
            k = kandidaten[0]
            offen.discard(k)
        if ring and len(ring) >= 3 and abs(_flaeche(ring)) > 1e-4:
            ringe.append(ring)
    return ringe


def _schnitt(pa, pb):
    """Schnitt zweier Polygonlisten (Meter) → Liste von Ringen (aussen ccw, Löcher cw)."""
    ka, kb = _kanten(pa), _kanten(pb)
    pkt = _Punkte()
    for a, b in ka + kb:
        pkt(a), pkt(b)
    ta, tb = _teilen(ka, kb, pkt), _teilen(kb, ka, pkt)
    menge_b = set(tb)
    behalten = []
    for a, b in ta:
        m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if _auf_rand(m, kb):
            if (a, b) in menge_b:              # gemeinsame Grenze, gleiche Richtung
                behalten.append((a, b))
        elif _innen(m, pb):
            behalten.append((a, b))
    for a, b in tb:
        m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if not _auf_rand(m, ka) and _innen(m, pa):
            behalten.append((a, b))
    return _verketten(list(dict.fromkeys(behalten)))


def _als_geojson(ringe, zurueck):
    aussen = [r for r in ringe if _flaeche(r) > 0]
    loecher = [r for r in ringe if _flaeche(r) < 0]
    polys = [[r] for r in sorted(aussen, key=_flaeche, reverse=True)]
    for h in loecher:
        ziel = next((p for p in reversed(polys) if _im_ring(h[0][0], h[0][1], p[0])), None)
        if ziel is not None:
            ziel.append(h)
    coords = [[[zurueck(p) for p in r] + [zurueck(r[0])] for r in poly] for poly in polys]
    if not coords:
        return None
    g = {"type": "Polygon", "coordinates": coords[0]} if len(coords) == 1 else \
        {"type": "MultiPolygon", "coordinates": coords}
    return json.dumps(g, separators=(",", ":"))


def _vorbereiten(*geos):
    hin, zurueck = _projektion([poly for g in geos for poly in _polygone(g)])
    pkt = _Punkte()
    return [_ringe(g, hin, pkt) for g in geos], zurueck


def flaeche_m2(geo):
    (p,), _ = _vorbereiten(geo)
    return sum(_flaeche(r) for poly in p for r in poly)


def schnittflaeche_m2(geo_a, geo_b):
    """Fläche (m²), in der sich zwei Umrisse überlappen."""
    if not geo_a or not geo_b:
        return 0.0
    (pa, pb), _ = _vorbereiten(geo_a, geo_b)
    return max(0.0, sum(_flaeche(r) for r in _schnitt(pa, pb)))


EINRASTEN = 0.25      # Meter: Punkte so nah am Rahmen gelten als auf dem Rahmen


def _einrasten(pa, pb):
    """Ecken von pa, die höchstens EINRASTEN Meter neben dem Rand von pb liegen, auf diesen Rand
    setzen (auf eine Ecke, sonst auf die Kante). Nötig, weil die Karte Koordinaten auf 6 Stellen
    rundet (bis ~7 cm): ohne Einrasten liegen Grenzen, die dem Rand folgen, knapp daneben und der
    Schnitt zerfällt in Splitter (Fehler „liegt ausserhalb der Parzelle“, 13.12.2026)."""
    ecken = [p for poly in pb for r in poly for p in r]
    kanten = _kanten(pb)
    aus = []
    for poly in pa:
        neu_poly = []
        for r in poly:
            neu = []
            for p in r:
                q = min(ecken, key=lambda e: (e[0] - p[0]) ** 2 + (e[1] - p[1]) ** 2)
                if math.dist(p, q) <= EINRASTEN:
                    p = q
                else:
                    best = None
                    for a, b in kanten:
                        d, t = _abstand_strecke(p, a, b)
                        if d <= EINRASTEN and (best is None or d < best[0]):
                            best = (d, (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
                    if best:
                        p = best[1]
                if not neu or math.dist(neu[-1], p) > TOL:
                    neu.append(p)
            if len(neu) > 1 and math.dist(neu[0], neu[-1]) <= TOL:
                neu.pop()
            from kantonsflaechen import _ohne_spitzen
            neu = _ohne_spitzen(neu)
            # kurze Rücksprünge entlang des Rands (Ecke auf dem Rand liegt hinter der vorigen) entfernen
            geaendert = True
            while geaendert and len(neu) > 3:
                geaendert = False
                for i in range(len(neu)):
                    a, b, c = neu[i - 1], neu[i], neu[(i + 1) % len(neu)]
                    if _auf_rand(a, kanten) and _auf_rand(b, kanten) and _auf_rand(c, kanten) \
                            and abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) < 1e-3 \
                            and ((b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])) < 0:
                        del neu[i]
                        geaendert = True
                        break
            if len(neu) >= 3:
                neu_poly.append(neu)
        if neu_poly:
            aus.append(neu_poly)
    return aus


def zuschneiden(geo, rahmen):
    """Schneidet den Umriss ``geo`` auf den Umriss ``rahmen`` zu (GeoJSON-Strings).
    Gibt (geojson_oder_None, abgeschnittene_m2) zurück."""
    (pa, pb), zurueck = _vorbereiten(geo, rahmen)
    pa = _einrasten(pa, pb)
    vorher = sum(_flaeche(r) for poly in pa for r in poly)
    ringe = _schnitt(pa, pb)
    nachher = sum(_flaeche(r) for r in ringe)
    if nachher < 1:
        return None, vorher
    return _als_geojson(ringe, zurueck), max(0.0, vorher - nachher)


# ------------------------------------------------------- Teilen mit Linien ----
#
# Eine Schnittlinie (Polylinie) teilt ein Stück nur dort, wo sie es ganz durchquert
# (Sehne von Rand zu Rand). Endet sie knapp vor dem Rand (bis FANG Meter), wird sie bis zum
# Rand verlängert; ragt sie über eine frühere Linie hinaus (T-Stoss), zählt der Überstand nicht.

FANG = 15.0          # Meter


def _kreuzung(p1, p2, q1, q2):
    """Schnitt der Strecken p1-p2 und q1-q2 → (t, u) oder None."""
    d1x, d1y = p2[0] - p1[0], p2[1] - p1[1]
    d2x, d2y = q2[0] - q1[0], q2[1] - q1[1]
    den = d1x * d2y - d1y * d2x
    if abs(den) < 1e-12:
        return None
    ex, ey = q1[0] - p1[0], q1[1] - p1[1]
    t, u = (ex * d2y - ey * d2x) / den, (ex * d1y - ey * d1x) / den
    eps = 1e-9
    return (t, u) if -eps <= t <= 1 + eps and -eps <= u <= 1 + eps else None


def _verlaengern(linie, ring):
    """Enden, die innerhalb des Rings knapp vor dem Rand liegen, bis zum Rand verlängern."""
    linie = list(linie)
    for vorne in (True, False):
        a, b = (linie[0], linie[1]) if vorne else (linie[-1], linie[-2])
        if not _im_ring(a[0], a[1], ring):
            continue
        d = math.dist(a, b) or 1
        z = (a[0] + (a[0] - b[0]) / d * FANG, a[1] + (a[1] - b[1]) / d * FANG)
        treffer = [k for i in range(len(ring)) if (k := _kreuzung(a, z, ring[i], ring[(i + 1) % len(ring)]))]
        if treffer:
            t = min(k[0] for k in treffer)
            q = (a[0] + (z[0] - a[0]) * t, a[1] + (z[1] - a[1]) * t)
            if vorne:
                linie.insert(0, q)
            else:
                linie.append(q)
    return linie


def _punkt_bei(linie, s):
    k = min(int(s), len(linie) - 2)
    t = s - k
    a, b = linie[k], linie[k + 1]
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)


def _sehnen(ring, linie):
    """Teilstücke der Linie, die den Ring von Rand zu Rand durchqueren."""
    linie = _verlaengern(linie, ring)
    kr = []
    for k in range(len(linie) - 1):
        for i in range(len(ring)):
            x = _kreuzung(linie[k], linie[k + 1], ring[i], ring[(i + 1) % len(ring)])
            if x:
                kr.append((k + min(max(x[0], 0.0), 1.0), _punkt_bei(linie, k + min(max(x[0], 0.0), 1.0))))
    kr.sort()
    rein = []
    for s, p in kr:                                   # Treffer auf einer Ecke nur einmal
        if not rein or math.dist(p, rein[-1][1]) > TOL:
            rein.append((s, p))
    sehnen = []
    for (sa, pa), (sb, pb) in zip(rein, rein[1:]):
        m = _punkt_bei(linie, (sa + sb) / 2)
        if not _im_ring(m[0], m[1], ring):
            continue
        weg = [pa] + [linie[k] for k in range(len(linie)) if sa < k < sb] + [pb]
        weg = [q for j, q in enumerate(weg) if j == 0 or math.dist(q, weg[j - 1]) > TOL]
        if len(weg) >= 2:
            sehnen.append(weg)
    return sehnen


def _auf_kante(ring, p):
    """(Kantenindex, Parameter) des Randpunkts p."""
    best = None
    for i in range(len(ring)):
        a, b = ring[i], ring[(i + 1) % len(ring)]
        d, _t = _abstand_strecke(p, a, b)
        if best is None or d < best[0]:
            l2 = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2 or 1
            t = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / l2
            best = (d, i, min(max(t, 0.0), 1.0))
    return best[1], best[2]


def _rand_weg(ring, e, t, f, u):
    """Ecken des Rings vom Randpunkt (e, t) vorwärts bis zum Randpunkt (f, u)."""
    if e == f and u > t:
        return []
    n, aus, k = len(ring), [], (e + 1) % len(ring)
    while True:
        aus.append(ring[k])
        if k == f:
            return aus
        k = (k + 1) % n


def _sauber(r):
    r = [q for j, q in enumerate(r) if j == 0 or math.dist(q, r[j - 1]) > TOL]
    while len(r) > 1 and math.dist(r[0], r[-1]) <= TOL:
        r.pop()
    return r


def _poly_teilen(poly, sehne, min_m2):
    ring = poly[0]
    ea, ta = _auf_kante(ring, sehne[0])
    eb, tb = _auf_kante(ring, sehne[-1])
    r1 = _sauber(list(sehne) + _rand_weg(ring, eb, tb, ea, ta))
    r2 = _sauber(list(reversed(sehne)) + _rand_weg(ring, ea, ta, eb, tb))
    if len(r1) < 3 or len(r2) < 3 or min(abs(_flaeche(r1)), abs(_flaeche(r2))) < min_m2:
        return [poly]
    aus = []
    for r in (r1, r2):
        if _flaeche(r) < 0:
            r.reverse()
        aus.append([r] + [h for h in poly[1:] if _im_ring(h[0][0], h[0][1], r)])
    return aus


def teilen_mit_linien(geo, linien, min_m2=1.0):
    """Teilt den Umriss ``geo`` entlang der Schnittlinien (Liste von [[lon, lat], …], je mind.
    2 Punkte; dürfen über den Rand hinausgehen). Die Ränder der Teile folgen überall dem Umriss,
    ausser an den Schnittlinien. Gibt [(geojson, m2), …] zurück, nach Lage geordnet."""
    linien = [[tuple(p[:2]) for p in l] for l in linien if len(l) >= 2]
    hin, zurueck = _projektion(list(_polygone(geo)) + [[l] for l in linien])
    stuecke = _ringe(geo, hin, _Punkte())                 # jedes Stück = ein Polygon [aussen, löcher…]
    pts = [p for poly in stuecke for r in poly for p in r]
    for linie in linien:
        lm = [hin(p) for p in linie]
        lm = [p for i, p in enumerate(lm) if i == 0 or math.dist(p, lm[i - 1]) > TOL]
        if len(lm) < 2:
            continue
        neu = []
        for poly in stuecke:
            teile = [poly]
            for sehne in _sehnen(poly[0], lm):
                m = ((sehne[0][0] + sehne[1][0]) / 2, (sehne[0][1] + sehne[1][1]) / 2)
                ziel = next((t for t in teile if _im_ring(m[0], m[1], t[0])), None)
                if ziel is not None:
                    i = teile.index(ziel)
                    teile[i:i + 1] = _poly_teilen(ziel, sehne, min_m2)
            neu += teile
        stuecke = neu
    # Reihenfolge: entlang der längeren Ausdehnung der Parzelle (West→Ost bzw. Nord→Süd)
    breit = (max(p[0] for p in pts) - min(p[0] for p in pts)) >= (max(p[1] for p in pts) - min(p[1] for p in pts))

    def lage(poly):
        r = poly[0]
        return sum(p[0] for p in r) / len(r) if breit else -sum(p[1] for p in r) / len(r)
    return [(_als_geojson(poly, zurueck), sum(_flaeche(r) for r in poly)) for poly in sorted(stuecke, key=lage)]


def _differenz(pa, pb):
    """pa minus pb (Meter) → Liste von Ringen (aussen ccw, Löcher cw)."""
    ka, kb = _kanten(pa), _kanten(pb)
    pkt = _Punkte()
    for a, b in ka + kb:
        pkt(a), pkt(b)
    ta, tb = _teilen(ka, kb, pkt), _teilen(kb, ka, pkt)
    menge_b = set(tb)
    behalten = []
    for a, b in ta:
        m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if _auf_rand(m, kb):
            if (b, a) in menge_b:              # gemeinsame Grenze, B liegt auf der anderen Seite
                behalten.append((a, b))
        elif not _innen(m, pb):
            behalten.append((a, b))
    for a, b in tb:
        m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        if not _auf_rand(m, ka) and _innen(m, pa):
            behalten.append((b, a))
    return _verketten(list(dict.fromkeys(behalten)))


def differenz(geo, *abzug):
    """Umriss ``geo`` ohne die Umrisse ``abzug`` → (geojson_oder_None, m2)."""
    alle, zurueck = _vorbereiten(geo, *abzug)
    rest = alle[0]
    for b in alle[1:]:
        ringe = _differenz(rest, b)
        rest = [[r] for r in ringe if _flaeche(r) > 0]
        loecher = [r for r in ringe if _flaeche(r) < 0]
        for h in loecher:
            ziel = next((p for p in rest if _im_ring(h[0][0], h[0][1], p[0])), None)
            if ziel is not None:
                ziel.append(h)
    ringe = [r for poly in rest for r in poly if abs(_flaeche(r)) >= 1]
    m2 = sum(_flaeche(r) for r in ringe)
    return (_als_geojson(ringe, zurueck) if m2 >= 1 else None), m2
