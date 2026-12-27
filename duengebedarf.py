"""Düngebedarf (Soll) der Kultur einer Parzelle im Jahr und Vergleich mit den Düngungen.

Wunsch (13.12.2026): Bei den Düngungen soll der Nährstoffbedarf der Kultur erscheinen –
auf dem Parzellenblatt (oben und als Summe unter „Düngungen“) und bei der Eingabe einer Düngung.

* Norm je Kultur (kg/ha N, P₂O₅, K₂O, Mg) in den Stammdaten der Kultur, vorbelegt mit GRUD 2017
  (Modul 8, Tab. 9) für Ackerkulturen, sonst von Hand.
* P₂O₅ und K₂O werden mit dem Korrekturfaktor der für das Jahr gültigen Bodenprobe korrigiert
  (Mg: kein Faktor gespeichert → Norm).
* „Gestreut“ = Summe der Düngungen der Kultur (jahr.kulturjahr_zeitraum) auf der Parzelle
  (inkl. Vorgänger/Schläge) pro ha.
"""
from datetime import date

from flask import jsonify, request
from flask_login import login_required

from extensions import db

NAEHRSTOFFE = (("n", "nges", "N"), ("p2o5", "p2o5", "P₂O₅"), ("k2o", "k2o", "K₂O"), ("mg", "mg", "Mg"))

# GRUD 2017, Modul 8 „Düngung von Ackerkulturen“, Tabelle 9 (Düngungsnorm kg/ha beim Referenzertrag).
GRUD_ACKER = {
    "Winterweizen": (140, 63, 81, 15, "GRUD 2017 Tab. 9, Referenzertrag 60 dt/ha"),
    "Wintergerste": (110, 64, 103, 15, "GRUD 2017 Tab. 9, Referenzertrag 60 dt/ha"),
    "Winterraps": (150, 69, 202, 15, "GRUD 2017 Tab. 9, Referenzertrag 35 dt/ha"),
    "Silomais": (110, 103, 235, 25, "GRUD 2017 Tab. 9, Referenzertrag 185 dt TS/ha"),
    "Zuckerrübe": (100, 92, 383, 70, "GRUD 2017 Tab. 9, Referenzertrag 900 dt/ha"),
    "Kartoffeln": (120, 82, 448, 20, "GRUD 2017 Tab. 9, 450 dt/ha; N für Sortengruppe 2 (Gr. 1: 80, Gr. 3: 160)"),
    "Zwischenfutter": (30, 24, 67, 10, "GRUD 2017 Tab. 9, pro Nutzung (25 dt TS/ha)"),
    "Gründüngungsmischungen": (0, 0, 0, 0, "GRUD 2017 Tab. 9: Gründüngung ohne Düngung"),
}


def grud_backfill_sql():
    """Einmalige Vorbelegung der Normen (nur beim Anlegen der Spalten)."""
    def fall(i):
        return "CASE name " + " ".join(f"WHEN '{n}' THEN {w[i]!r}" for n, w in GRUD_ACKER.items()) + " END"
    return (f"UPDATE kultur SET norm_n = {fall(0)}, norm_p2o5 = {fall(1)}, norm_k2o = {fall(2)}, "
            f"norm_mg = {fall(3)}, norm_quelle = {fall(4)} WHERE name IN ("
            + ", ".join(f"'{n}'" for n in GRUD_ACKER) + ")")


def hat_norm(k):
    return k is not None and any(getattr(k, f"norm_{s}") is not None for s, _f, _l in NAEHRSTOFFE)


def kultur_fuer_bedarf(p, jahr):
    """Hauptkultur des Jahres mit hinterlegter Norm (bzw. die erste Hauptkultur) oder None."""
    import jahr as jm
    from models import Kultur
    namen = [n.strip() for n in (jm.kultur_text(p, jahr)["haupt"] or "").split(",") if n.strip()]
    kulturen = [k for n in namen for k in Kultur.query.filter_by(name=n).all()]
    return next((k for k in kulturen if hat_norm(k)), kulturen[0] if kulturen else None)


def gueltige_bodenprobe(p, jahr):
    from bodenproben import proben_fuer_parzelle
    return next((b for b in proben_fuer_parzelle(p) if b.datum <= date(jahr, 12, 31)), None)


def gestreut_pro_ha(p, jahr, ausser_id=None):
    """kg/ha je Nährstoff aus den Düngungen des Jahres; dazu Anzahl und nicht berechenbare."""
    import jahr as jm
    from arbeitsvorgaenge import verwandte_versionen
    from models import Duengung
    ids = {q.id for q in verwandte_versionen(p)}
    von, bis = jm.kulturjahr_zeitraum(p, jahr)          # pro Kultur (z. B. ab Saat im Vorjahr)
    q = Duengung.query.filter(Duengung.parzelle_id.in_(ids), Duengung.datum >= von, Duengung.datum <= bis)
    if ausser_id:
        q = q.filter(Duengung.id != ausser_id)
    summe, unbekannt, n = {s: 0.0 for s, _f, _l in NAEHRSTOFFE}, 0, 0
    for d in q.all():
        n += 1
        werte = {s: jm._naehrstoff_kg(d, f) for s, f, _l in NAEHRSTOFFE}
        if any(v is None for v in werte.values()):
            unbekannt += 1
        for s, v in werte.items():
            summe[s] += v or 0
    flaeche = p.flaeche_ha or 0
    return {s: (v / flaeche if flaeche else None) for s, v in summe.items()}, n, unbekannt


def bedarf(p, jahr, ausser_id=None):
    """Soll, gestreut und offen (kg/ha) für Parzelle p im Jahr. Rückgabe als dict für Vorlage und JSON."""
    k = kultur_fuer_bedarf(p, jahr)
    probe = gueltige_bodenprobe(p, jahr)
    faktor = {"n": None, "p2o5": probe.p_korrektur if probe else None,
              "k2o": probe.k_korrektur if probe else None, "mg": None}
    gestreut, anzahl, unbekannt = gestreut_pro_ha(p, jahr, ausser_id)
    zeilen = []
    for s, _f, label in NAEHRSTOFFE:
        norm = getattr(k, f"norm_{s}") if k is not None else None
        soll = None if norm is None else (norm * faktor[s] if faktor[s] is not None else norm)
        g = gestreut[s]
        zeilen.append({"key": s, "label": label, "norm": norm, "faktor": faktor[s], "soll": soll,
                       "gestreut": g, "offen": None if soll is None or g is None else soll - g})
    import jahr as jm
    von, bis = jm.kulturjahr_zeitraum(p, jahr)
    return {"jahr": jahr, "von": von.isoformat(), "bis": bis.isoformat(), "kultur": k.name if k else None, "kultur_id": k.id if k else None,
            "hat_norm": hat_norm(k), "quelle": (k.norm_quelle if k else None) or "",
            "bodenprobe": probe.datum.isoformat() if probe else None, "flaeche_ha": p.flaeche_ha,
            "anzahl": anzahl, "unbekannt": unbekannt, "zeilen": zeilen}


def kultur_vorschlag(p, tag):
    """(Kultur, Sorte) der Parzelle am Datum – für die Vorbelegung in den Eingabeformularen.
    Hauptkultur des Kulturjahrs (aus Einträgen, sonst bestimmt/geplant), sonst (None, None)."""
    import jahr as jm
    from arbeitsvorgaenge import kultur_im_jahr
    from models import Kultur
    j = jm.kulturjahr_von_datum(p, tag)
    haupt = [x for x in kultur_im_jahr(p, j) if not x["zwischen"]]
    if haupt:
        passend = [x for x in haupt if (x["von"] is None or x["von"] <= tag) and (x["bis"] is None or tag <= x["bis"])]
        x = (passend or haupt)[0]
        return x["kultur"], x.get("sorte")
    name = (jm.kultur_text(p, j)["haupt"] or "").split(",")[0].strip()
    return (Kultur.query.filter_by(name=name).first() if name else None), None


def register(app):
    app.jinja_env.globals["duengebedarf"] = bedarf

    @app.route("/api/kulturen_am")
    @login_required
    def api_kulturen_am():
        """Kultur jeder am Datum gültigen Parzelle – für die Parzellenauswahl in den Formularen."""
        import jahr as jm
        from models import Parzelle
        try:
            tag = date.fromisoformat(request.args.get("datum", ""))
        except ValueError:
            return jsonify({"fehler": "Datum angeben."}), 400
        aus = {}
        for p in Parzelle.query.all():
            if not p.gueltig_am(tag):
                continue
            k, _s = kultur_vorschlag(p, tag)
            if k is None:
                continue
            j = jm.kulturjahr_von_datum(p, tag)
            zusatz = "" if jm.bewirtschaftet(p, j) else " (Dritte)"
            if not zusatz and not jm.kultur_im_jahr_haupt(p, j) and jm.kultur_text(p, j).get("geplant"):
                zusatz = " (geplant)"
            aus[str(p.id)] = k.name + zusatz
        return jsonify(aus)

    @app.route("/api/kultur_vorschlag")
    @login_required
    def api_kultur_vorschlag():
        """Vorschlag Kultur/Sorte für die gewählten Parzellen am Datum (nur wenn sie übereinstimmen)."""
        from models import Parzelle
        try:
            tag = date.fromisoformat(request.args.get("datum", ""))
            ids = [int(x) for x in request.args.getlist("parzelle") if x]
        except ValueError:
            return jsonify({"fehler": "Parzelle und Datum angeben."}), 400
        vorschlaege = []
        for pid in ids:
            p = db.session.get(Parzelle, pid)
            if p is not None:
                vorschlaege.append(kultur_vorschlag(p, tag))
        kulturen = {k.id if k else None for k, _s in vorschlaege}
        if not vorschlaege or len(kulturen) != 1 or None in kulturen:
            return jsonify({"kultur_id": None, "sorte_id": None})
        k = vorschlaege[0][0]
        sorten = {s.id if s else None for _k, s in vorschlaege}
        s = vorschlaege[0][1] if len(sorten) == 1 else None
        return jsonify({"kultur_id": k.id, "kultur": k.name, "sorte_id": s.id if s else None,
                        "sorte": s.name if s else None})

    @app.route("/api/duengebedarf")
    @login_required
    def api_duengebedarf():
        from models import Parzelle
        try:
            p = db.session.get(Parzelle, int(request.args.get("parzelle", "")))
            tag = date.fromisoformat(request.args.get("datum", ""))
        except (TypeError, ValueError):
            return jsonify({"fehler": "Parzelle und Datum angeben."}), 400
        if p is None:
            return jsonify({"fehler": "Parzelle nicht gefunden."}), 404
        try:
            ausser = int(request.args.get("ausser") or 0) or None
        except ValueError:
            ausser = None
        import jahr as jm
        return jsonify(bedarf(p, jm.kulturjahr_von_datum(p, tag), ausser))
