"""Auswertungen (Wunsch 13.12.2026).

* Schlagblatt: alle Angaben zur Hauptkultur einer Parzelle (bzw. eines Schlags) im Jahr – nach dem
  Vorbild des Barto-Parzellenblatts: Kopf, Fruchtfolge mit den 6 letzten Kulturen, Bodenbearbeitung,
  Saat, Düngung mit Nährstoffen und Bedarf, Pflanzenschutz, Pflege, Ernte. Einzeln oder alle
  bewirtschafteten Parzellen eines Jahres zum Drucken.
* Düngerliste: alle Düngungen eines Kalenderjahrs ohne Hofdünger (Gülle, Mist), mit den
  zusammengezählten Nährstoffmengen – je Düngung, je Dünger und gesamt. Auch als CSV.
"""
import csv
import io
from datetime import date

from flask import render_template, request, abort, Response
from flask_login import login_required

from extensions import db

HOFDUENGER_TYPEN = ("Gülle", "Mist")
NAEHRSTOFFE = (("nges", "N"), ("p2o5", "P₂O₅"), ("k2o", "K₂O"), ("mg", "Mg"))
FRUCHTFOLGE_JAHRE = 6


# ------------------------------------------------------------ Schlagblatt ----

def _fruchtfolge(p, jahr, anzahl=FRUCHTFOLGE_JAHRE):
    """Die letzten ``anzahl`` Hauptkulturen vor ``jahr`` (sofern vorhanden): [(jahr, kultur, zusatz)].
    Für Jahre, in denen der Schlag noch nicht galt, zählt die Parzelle (bzw. ihr Vorgänger)."""
    import jahr as jm
    import einteilung
    aus = []
    kandidaten = [p] + list(p.vorgaenger)
    stamm = einteilung.stammparzelle(p)
    if stamm not in kandidaten:
        kandidaten.append(stamm)
    for j in range(jahr - 1, jahr - 31, -1):
        for q in kandidaten:
            if not q.gueltig_am(jm.stichtag(j)) and q is not stamm:
                continue
            kt = jm.kultur_text(q, j)
            if not kt["haupt"] and q is stamm:
                # Parzelle in dem Jahr geteilt: Kultur des Schlags, der am meisten Fläche hat
                schlaege = einteilung.einteilung_im_jahr(stamm, j) or []
                for s in sorted(schlaege, key=lambda s: -(s.flaeche_ha or 0)):
                    kt = jm.kultur_text(s, j)
                    if kt["haupt"]:
                        kt = dict(kt, haupt=kt["haupt"] + f" (auf {s.anzeige})")
                        break
            if kt["haupt"]:
                zusatz = "durch Dritte" if kt.get("fremd") else ""
                aus.append((j, kt["haupt"], zusatz))
                break
        if len(aus) >= anzahl:
            break
    return aus


def schlagblatt_daten(p, jahr):
    import jahr as jm
    import bewirtschafter as bw_modul
    import duengebedarf
    from arbeitsvorgaenge import kultur_im_jahr
    from eintrag_tabellen import tabellen_fuer_parzelle
    t = tabellen_fuer_parzelle(p, jahr)
    kt = jm.kultur_text(p, jahr)
    perioden = kultur_im_jahr(p, jahr, zwischenkulturen=True)
    haupt = [x for x in perioden if not x["zwischen"]]
    zwischen = [x for x in perioden if x["zwischen"]]
    sorten = list(dict.fromkeys(x["sorte"].name for x in haupt if x.get("sorte")))
    if not sorten:
        sorten = list(dict.fromkeys(a["sorte"].name for a in t["arbeiten"]
                                    if a["art"] == "Aussaat" and a.get("sorte") and not a.get("zwischen")))
    bw, _q = bw_modul.bewirtschafter_im_jahr(p, jahr)
    arten = {}
    for a in t["arbeiten"]:
        if a["art"] not in ("Düngung", "Pflanzenschutz"):
            arten.setdefault(a["art"], []).append(a)
    return {
        "p": p, "jahr": jahr, "kultur": kt, "sorten": sorten, "bewirtschafter": bw,
        "von": min((x["von"] for x in haupt if x.get("von")), default=None),
        "bis": max((x["bis"] for x in haupt if x.get("bis")), default=None),
        "zwischen": zwischen, "zeitraum": (t["von"], t["bis"]),
        "fruchtfolge": _fruchtfolge(p, jahr),
        "bodenprobe": duengebedarf.gueltige_bodenprobe(p, jahr),
        "bodenbearbeitung": arten.get("Bodenbearbeitung", []), "aussaat": arten.get("Aussaat", []),
        "pflege": arten.get("Pflege", []), "ernte": arten.get("Ernte", []),
        "arbeitsbuch": t["arbeiten"], "duengungen": t["duengungen"], "behandlungen": t["behandlungen"], "anzahl_mittel": t["anzahl_mittel"],
        "bilanz": duengebedarf.bedarf(p, jahr),
    }


def parzellen_fuer_schlagblaetter(jahr):
    """Alle im Jahr gültigen und selbst bewirtschafteten Parzellen bzw. Schläge (wie die Liste)."""
    import jahr as jm
    from parzellen import parzellen_gueltig_am
    return [p for p in parzellen_gueltig_am(jm.stichtag(jahr)) if jm.bewirtschaftet(p, jahr)]


# ------------------------------------------------------------ Düngerliste ----

def duengerliste(jahr, hof=False):
    """Düngungen des Kalenderjahrs ohne Hofdünger (hof=True: nur Hofdünger, Wunsch 17.12.2026),
    mit Nährstoff-kg (je Zeile, je Dünger, gesamt)."""
    import jahr as jm
    from models import Duengung, Duengemittel
    q = (Duengung.query.join(Duengemittel, Duengung.duengemittel_id == Duengemittel.id)
         .filter(Duengung.datum >= date(jahr, 1, 1), Duengung.datum <= date(jahr, 12, 31),
                 Duengemittel.typ.in_(HOFDUENGER_TYPEN) if hof else ~Duengemittel.typ.in_(HOFDUENGER_TYPEN))
         .order_by(Duengung.datum, Duengung.id))
    zeilen, je_duenger, total, unbekannt = [], {}, {k: 0.0 for k, _l in NAEHRSTOFFE}, 0
    for d in q.all():
        dm = d.duengemittel
        kg = {k: jm._naehrstoff_kg(d, k) for k, _l in NAEHRSTOFFE}
        offen = any(v is None for v in kg.values())
        unbekannt += offen
        einheit = dm.lagereinheit or "kg"
        zeilen.append({"d": d, "dm": dm, "kg": kg, "offen": offen, "einheit": einheit})
        g = je_duenger.setdefault(dm.id, {"dm": dm, "einheit": einheit, "menge": 0.0, "anzahl": 0,
                                         "kg": {k: 0.0 for k, _l in NAEHRSTOFFE}, "offen": False})
        g["menge"] += d.menge or 0
        g["anzahl"] += 1
        g["offen"] = g["offen"] or offen
        for k, v in kg.items():
            g["kg"][k] += v or 0
            total[k] += v or 0
    gruppen = sorted(je_duenger.values(), key=lambda g: g["dm"].name.lower())
    return {"jahr": jahr, "zeilen": zeilen, "je_duenger": gruppen, "total": total, "unbekannt": unbekannt}


def _csv(daten):
    puffer = io.StringIO()
    w = csv.writer(puffer, delimiter=";")
    w.writerow(["Datum", "Parzelle", "Kultur", "Dünger", "Typ", "Fläche ha", "Menge pro ha", "Menge total",
                "Einheit"] + [f"{l} kg" for _k, l in NAEHRSTOFFE])
    zahl = lambda v: "" if v is None else f"{v:.3f}".rstrip("0").rstrip(".").replace(".", ",")
    for z in daten["zeilen"]:
        d = z["d"]
        w.writerow([d.datum.strftime("%d.%m.%Y"), d.parzelle.anzeige if d.parzelle else "",
                    d.kultur.name if d.kultur else "", z["dm"].name, z["dm"].typ, zahl(d.flaeche_ha),
                    zahl(d.menge_pro_ha), zahl(d.menge), z["einheit"]] + [zahl(z["kg"][k]) for k, _l in NAEHRSTOFFE])
    w.writerow([])
    w.writerow(["Total", "", "", "", "", "", "", "", ""] + [zahl(daten["total"][k]) for k, _l in NAEHRSTOFFE])
    # Excel erkennt UTF-8 mit BOM
    return "﻿" + puffer.getvalue()


# ----------------------------------------------------------------- Routen ----

def register_auswertungen(app):
    import jahr as jm

    def jahr_aus_anfrage():
        try:
            return int(request.args.get("jahr") or jm.gewaehltes_jahr())
        except ValueError:
            return jm.gewaehltes_jahr()

    @app.route("/auswertungen")
    @login_required
    def auswertungen():
        jahr = jahr_aus_anfrage()
        return render_template("auswertungen.html", jahr=jahr, parzellen=parzellen_fuer_schlagblaetter(jahr))

    @app.route("/auswertungen/schlagblatt/<int:pid>")
    @login_required
    def schlagblatt(pid):
        from models import Parzelle
        p = db.session.get(Parzelle, pid) or abort(404)
        jahr = jahr_aus_anfrage()
        return render_template("schlagblatt.html", jahr=jahr, blaetter=[schlagblatt_daten(p, jahr)], einzeln=True,
                               heute=date.today())

    @app.route("/auswertungen/schlagblaetter")
    @login_required
    def schlagblaetter():
        jahr = jahr_aus_anfrage()
        blaetter = [schlagblatt_daten(p, jahr) for p in parzellen_fuer_schlagblaetter(jahr)]
        if request.args.get("nur") == "mit_eintraegen":
            blaetter = [b for b in blaetter if b["duengungen"] or b["behandlungen"] or b["aussaat"]
                        or b["bodenbearbeitung"] or b["ernte"] or b["pflege"]]
        return render_template("schlagblatt.html", jahr=jahr, blaetter=blaetter, einzeln=False, heute=date.today())

    @app.route("/auswertungen/duengerliste")
    @login_required
    def duengerliste_route():
        jahr = jahr_aus_anfrage()
        daten = duengerliste(jahr)
        hof = duengerliste(jahr, hof=True)
        if request.args.get("format") == "csv":
            nur_hof = request.args.get("teil") == "hof"
            name = f"Duengerliste_{jahr}_Hofduenger.csv" if nur_hof else f"Duengerliste_{jahr}_ohne_Hofduenger.csv"
            return Response(_csv(hof if nur_hof else daten), mimetype="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f"attachment; filename={name}"})
        return render_template("duengerliste.html", **daten, hof=hof, naehrstoffe=NAEHRSTOFFE)
