"""Fruchtfolge-Zeitlinie: pro Ackerparzelle (und Schlag) die Kulturen als Balken von der Saat
bis zur Ernte, dazu geplante Kulturen (KulturPlan) für die Zukunft.

Planungen sind nur Planung: Sie zählen nirgends als Kultur (keine ÖLN-Auswertung, keine Flächen,
keine Hauptkultur).
"""
from datetime import date, timedelta

from extensions import db
from models import Parzelle, Kultur, KulturPlan

STANDARD_VON, STANDARD_BIS = 2023, 2028
UMGESETZT_TAGE = 60         # echte Saat höchstens so weit neben der geplanten → „umgesetzt?“

FARBE_KULTUR = {
    "Winterweizen": "#d9a826", "Wintergerste": "#b8894a", "Silomais": "#f28c28", "Zuckerrübe": "#8e44ad",
    "Kartoffeln": "#7a4a24", "Winterraps": "#e8d33a", "Kunstwiese intensiv": "#3c9e48",
    "Naturwiese/-weide": "#86b86b", "Zwischenfutter": "#a6c95a", "Gründüngungsmischungen": "#b9d98f",
    "Div. Gemüse Kleinflächen": "#1fa3a0", "Broccoli": "#2b8c7e", "Blumenkohl": "#5cc5c0",
}
FARBE_GRUPPE = {
    "Getreide": "#c9a040", "Mais": "#f28c28", "Hackfrüchte": "#8e44ad", "Ölsaaten": "#e8d33a",
    "Futterbau": "#4fa65a", "Gemüse": "#1fa3a0", "Zwischenkultur": "#b9d98f", "Dauergrünland": "#86b86b",
}
REST = ["#e6194b", "#4363d8", "#911eb4", "#f032e6", "#469990", "#9a6324", "#808000", "#000075"]


def farbe(k):
    if k.name in FARBE_KULTUR:
        return FARBE_KULTUR[k.name]
    if k.gruppe in FARBE_GRUPPE:
        return FARBE_GRUPPE[k.gruppe]
    h = 0
    for c in k.name:
        h = (h * 31 + ord(c)) % 9973
    return REST[h % len(REST)]


def _de(d):
    return d.strftime("%d.%m.%Y") if d else "–"


def _familie(stamm):
    import einteilung
    return [stamm] + einteilung.schlag_versionen(stamm)


def ackerparzellen(von, bis, nur=None):
    """Stammparzellen mit Nutzung Ackerfläche, die im Bereich (auch als Schläge) gelten."""
    import einteilung
    import parzellen
    aus = []
    for p in parzellen.sortiert(Parzelle.query.all()):
        if einteilung.stammparzelle(p) is not p or p.nutzungsart != "Ackerfläche":
            continue
        if nur and p.id != nur:
            continue
        fam = _familie(p)
        if any((q.gueltig_von or date.min) <= bis and (q.gueltig_bis or date.max) >= von for q in fam):
            aus.append(p)
    return aus


class _Achse:
    def __init__(self, von, bis):
        self.von, self.bis = von, bis
        self.tage = (bis - von).days + 1

    def pct(self, d):
        return max(0.0, min(100.0, (d - self.von).days / self.tage * 100))

    def spanne(self, a, b):
        a, b = max(a, self.von), min(b, self.bis + timedelta(days=1))
        if b <= a:
            return None
        return round(self.pct(a), 3), round(max(self.pct(b) - self.pct(a), 0.25), 3)


def _balken(achse, x, heute):
    """Balken für eine Kulturperiode (aus arbeitsvorgaenge.kultur_perioden)."""
    von, bis = x["von"], x["bis"]
    laufend = bis is None
    k = x["kultur"]
    # Kulturdauer / Dauerkultur aus den Kulturen (Wunsch 17.12.2026): laufende Kultur bis zum
    # ungefähren Ende zeichnen, Dauerkultur bis zum Ende der Achse.
    dauerkultur = laufend and bool(getattr(k, "dauerkultur", False)) and not x.get("gruenland")
    wochen = getattr(k, "kulturdauer_wochen", None)
    geschaetzt = laufend and not dauerkultur and not x.get("gruenland") and wochen and von + timedelta(weeks=wochen) or None
    if dauerkultur:
        ende = max(achse.bis, von)
    elif geschaetzt:
        ende = geschaetzt
    else:
        ende = bis or (heute if von <= heute else von + timedelta(days=30))
    sp = achse.spanne(von, ende + timedelta(days=1))
    if sp is None:
        return None
    jahre = x.get("bestand_jahre")              # Grünland-Bestand: Hauptkultur in mehreren Jahren
    haupt = not x["zwischen"] and (bool(jahre) if jahre is not None else x.get("jahr") is not None)
    if x.get("gruenland"):
        ende_text = f"Ende: {_de(bis)} ({x.get('ende')})" if bis else "läuft (kein Umbruch erfasst)"
    elif bis and (x.get("ende") or "").endswith("Ernte"):
        ende_text = f"Ernte: {_de(bis)}"
    else:
        ende_text = f"Ende: {_de(bis)} ({x.get('ende')})" if bis else "noch keine Ernte (laufend)"
    if dauerkultur:
        ende_text = "Dauerkultur (läuft weiter)"
    elif geschaetzt:
        ende_text = (f"noch keine Ernte – Ende ca. {_de(geschaetzt)} (Kulturdauer {wochen} Wochen)"
                     + (" – überfällig?" if geschaetzt < heute else ""))
    zeilen = [k.name + (f" ({x['sorte'].name})" if x.get("sorte") else ""),
              ("Saat" if not x.get("ohne_aussaat") and not (x.get("quelle") or "").startswith("ohne Aussaat")
               else "Erster Eintrag") + f": {_de(von)}",
              ende_text,
              f"Fläche: {x['parzelle'].flaeche_ha or 0:.2f} ha ({x['parzelle'].anzeige})"]
    if x.get("gruenland"):
        sn = x.get("schnitte") or []
        zeilen.append(f"{len(sn)} Schnitt{'e' if len(sn) != 1 else ''}" + (": " + ", ".join(_de(d) for d in sn) if sn else ""))
    if x["zwischen"]:
        zeilen.append("Zwischenkultur")
    elif haupt and jahre:
        zeilen.append("Hauptkultur " + ", ".join(str(j) for j in jahre))
    elif haupt:
        zeilen.append(f"Hauptkultur {x['jahr']}")
    else:
        zeilen.append("zählt nicht als Hauptkultur" + (f" – {x['regel']}" if x.get("regel") else ""))
    if x.get("quelle"):
        zeilen.append(f"Quelle: {x['quelle']}")
    klassen = ["zwischen" if x["zwischen"] else ("haupt" if haupt else "zaehlt-nicht")]
    if dauerkultur:
        klassen.append("dauer")
    elif geschaetzt:
        klassen.append("geschaetzt")
    elif laufend:
        klassen.append("laufend")
    # Schnitte als Markierungen auf dem Balken (Lage in % der Balkenbreite)
    marken = []
    for d in x.get("schnitte") or []:
        if achse.von <= d <= achse.bis and sp[1] > 0:
            marken.append({"pos": round(max(0.0, min(100.0, (achse.pct(d) - sp[0]) / sp[1] * 100)), 2),
                           "datum": _de(d)})
    if not haupt:
        jahr = None
    elif jahre is not None:
        jahr = max(jahre)
    else:
        jahr = x.get("jahr")
    return {"links": sp[0], "breite": sp[1], "farbe": farbe(k), "text": k.name, "title": "\n".join(zeilen),
            "klasse": " ".join(klassen), "url": x.get("url"), "kultur": k, "von": von,
            "jahr": jahr, "jahre": jahre or ([jahr] if jahr else []),
            "zwischen": x["zwischen"], "gruenland": bool(x.get("gruenland")), "marken": marken}


def _plan_balken(achse, plan, echte):
    wochen = getattr(plan.kultur, "kulturdauer_wochen", None)
    ende = plan.ernte or (plan.saat + timedelta(weeks=wochen) if wochen else plan.saat + timedelta(days=120))
    sp = achse.spanne(plan.saat, ende + timedelta(days=1))
    if sp is None:
        return None
    umgesetzt = any(b["kultur"].id == plan.kultur_id and abs((b["von"] - plan.saat).days) <= UMGESETZT_TAGE
                    for b in echte)
    zeilen = [f"geplant: {plan.kultur.name}" + (" (Zwischenkultur)" if plan.zwischen else ""),
              f"Saat geplant: {_de(plan.saat)}", f"Ernte geplant: {_de(plan.ernte)}",
              f"Fläche: {plan.parzelle.flaeche_ha or 0:.2f} ha ({plan.parzelle.anzeige})"]
    if plan.bemerkung:
        zeilen.append(plan.bemerkung)
    if umgesetzt:
        zeilen.append("Saat dieser Kultur ist erfasst – Planung abschliessen?")
    zeilen.append("Klicken zum Bearbeiten")
    return {"links": sp[0], "breite": sp[1], "farbe": farbe(plan.kultur),
            "text": ("✓ " if umgesetzt else "") + plan.kultur.name, "title": "\n".join(zeilen),
            "klasse": "plan" + (" zwischen" if plan.zwischen else "") + (" umgesetzt" if umgesetzt else ""),
            "plan": plan, "kultur": plan.kultur, "von": plan.saat, "umgesetzt": umgesetzt,
            "jahr": None if plan.zwischen else (plan.ernte or plan.saat).year, "zwischen": plan.zwischen}


def _fruchtfolge_warnungen(balken):
    """Gleiche Hauptkultur in zwei aufeinanderfolgenden Jahren (Kunstwiese/Futterbau ausgenommen)."""
    haupt = sorted((b for b in balken if b.get("jahr") and not b["zwischen"]), key=lambda b: (b["jahr"], b["von"]))
    for a, b in zip(haupt, haupt[1:]):
        if b["jahr"] == a["jahr"] + 1 and a["kultur"].id == b["kultur"].id and b["kultur"].gruppe != "Futterbau":
            b["warnung"] = f"Fruchtfolge: {b['kultur'].name} wie im Vorjahr {a['jahr']}"
            b["title"] += "\n⚠ " + b["warnung"]


def _band(achse, a, b, text, klasse):
    sp = achse.spanne(a, b + timedelta(days=1))
    return {"links": sp[0], "breite": sp[1], "text": text, "klasse": klasse} if sp else None


def _bw_text(p, jahr):
    import bewirtschafter
    bw, _q = bewirtschafter.bewirtschafter_im_jahr(p, jahr)
    return f"\nBewirtschafter {jahr}: {bw.name}" if bw else ""


def zeitlinie_daten(von_jahr, bis_jahr, nur=None, heute=None, bw_filter="", bjahr=None):
    from arbeitsvorgaenge import kultur_perioden
    import jahr as jahr_modul
    import bewirtschafter as bw_modul
    bjahr = bjahr or (heute or date.today()).year
    heute = heute or date.today()
    achse = _Achse(date(von_jahr, 1, 1), date(bis_jahr, 12, 31))
    zeilen, legende, hinweise = [], {}, []
    for st in ackerparzellen(achse.von, achse.bis, nur):
        fam = _familie(st)
        if bw_filter:
            def passt(q, j):
                bw, _q = bw_modul.bewirtschafter_im_jahr(q, j)
                return (bw is None) if bw_filter == "ohne" else (bw is not None and str(bw.id) == bw_filter)
            if not any(passt(q, j) for q in fam for j in range(von_jahr, bis_jahr + 1)
                       if q.gueltig_am(date(j, 7, 1))):
                continue
        schlaege = [q for q in fam if q is not st]
        alle = kultur_perioden(st)
        # „aktuelle Kultur der Parzelle“ (Stammdaten) nur, wenn auf dieser Fläche nichts Neueres erfasst ist
        # Grünland-Bestand: eine Zeile je Jahr, in der Zeitlinie aber ein Balken
        gesehen = set()
        alle = [x for x in alle if not x.get("bestand") or not (x["bestand"] in gesehen or gesehen.add(x["bestand"]))]
        perioden = [x for x in alle if x.get("von") and not (
            x.get("quelle") == "aktuelle Kultur der Parzelle"
            and any(y is not x and y["parzelle"] is x["parzelle"] and y.get("von") and y["von"] >= x["von"]
                    for y in alle))]
        for x in alle:
            if not x.get("von") and x.get("quelle") != "aktuelle Kultur der Parzelle":
                hinweise.append(f"{x['parzelle'].anzeige}: {x['kultur'].name} ohne Datum ({x.get('quelle') or ''})")
        plaene = KulturPlan.query.filter(KulturPlan.parzelle_id.in_([q.id for q in fam]),
                                         KulturPlan.erledigt.is_(False)).all()
        spuren = [{"key": "", "label": st.anzeige, "pid": st.id, "flaeche": st.flaeche_ha, "haupt": True,
                   "ids": {st.id} | {v.id for v in st.vorgaenger}}]
        nummern = {}
        for q in sorted(schlaege, key=lambda q: (q.nummer or "", q.gueltig_von or date.min)):
            if (q.gueltig_von or date.min) <= achse.bis and (q.gueltig_bis or date.max) >= achse.von:
                nummern.setdefault(q.nummer, []).append(q)
        for nr, versionen in nummern.items():
            letzte = versionen[-1]
            spuren.append({"key": nr, "label": f"{nr} {letzte.name}", "pid": letzte.id, "flaeche": letzte.flaeche_ha,
                           "haupt": False, "ids": {q.id for q in versionen}, "versionen": versionen})
        for sp in spuren:
            sp["balken"], sp["baender"] = [], []
            for x in perioden:
                if x["parzelle"].id in sp["ids"] or (sp["haupt"] and x.get("rolle") != "Schlag"
                                                     and x["parzelle"].id not in {q.id for q in schlaege}):
                    b = _balken(achse, x, heute)
                    if b:
                        b["title"] += _bw_text(x["parzelle"], x.get("jahr") or x["von"].year)
                        sp["balken"].append(b)
                        legende[b["kultur"].name] = b["farbe"]
            # gespeicherte Kultur des Jahres (Kantonsdeklaration/von Hand) ohne Einträge: heller Jahresbalken
            objekte_kj = [st] if sp["haupt"] else sp["versionen"]
            for q in objekte_kj:
                for kj in q.kultur_jahre:
                    if any(kj.jahr in (b.get("jahre") or [b.get("jahr")]) for b in sp["balken"]) or not q.gueltig_am(date(kj.jahr, 7, 1)):
                        continue
                    a_, e_ = kj.start or date(kj.jahr, 1, 1), date(kj.jahr, 12, 31)
                    span = achse.spanne(a_, e_ + timedelta(days=1))
                    if span and not jahr_modul.bewirtschaftet(q, kj.jahr):
                        # Bewirtschaftung durch Dritte: zählt für die Fruchtfolge, nicht für Fläche/ÖLN
                        sp["balken"].append({
                            "links": span[0], "breite": span[1], "farbe": farbe(kj.kultur), "text": kj.kultur.name,
                            "title": f"{kj.kultur.name}\n{kj.jahr}: {jahr_modul.fremd_grund(q, kj.jahr)} – Bewirtschaftung "
                                     f"durch Dritte{(' (' + kj.durch + ')') if kj.durch else ''}\n"
                                     f"Quelle: {kj.quelle or 'gespeichert'}\n"
                                     "zählt für die Fruchtfolge, nicht für Fläche/ÖLN",
                            "klasse": "gespeichert fremd", "url": None, "kultur": kj.kultur, "von": a_,
                            "jahr": kj.jahr, "zwischen": False})
                        legende[kj.kultur.name] = farbe(kj.kultur)
                    elif span:
                        sp["balken"].append({
                            "links": span[0], "breite": span[1], "farbe": farbe(kj.kultur), "text": kj.kultur.name,
                            "title": f"{kj.kultur.name}\nHauptkultur {kj.jahr} ({kj.quelle or 'gespeichert'})\n"
                                     "ohne Saat-/Ernte-Eintrag – Balken zeigt das ganze Jahr",
                            "klasse": "gespeichert", "url": None, "kultur": kj.kultur, "von": a_, "jahr": kj.jahr,
                            "zwischen": False})
                        legende[kj.kultur.name] = farbe(kj.kultur)
                # nicht selbst bewirtschaftet, Kultur nicht gespeichert: Vorschlag (zählt noch nicht)
                for j in jahr_modul.fremd_jahre(q):
                    if not (von_jahr <= j <= bis_jahr) or jahr_modul.kultur_des_jahres(q, j) or any(
                            j in (b.get("jahre") or [b.get("jahr")]) for b in sp["balken"]):
                        continue
                    k, quelle = jahr_modul.kultur_vorschlag(q, j)
                    span = achse.spanne(date(j, 1, 1), date(j + 1, 1, 1))
                    if k and span:
                        sp["balken"].append({
                            "links": span[0], "breite": span[1], "farbe": farbe(k), "text": f"{k.name}?",
                            "title": f"Vorschlag {j}: {k.name}\n{jahr_modul.fremd_grund(q, j)} – Bewirtschaftung durch "
                                     f"Dritte\nQuelle: {quelle}\nauf der Parzellenseite bestätigen",
                            "klasse": "gespeichert fremd vorschlag", "url": None, "kultur": k,
                            "von": date(j, 1, 1), "jahr": None, "zwischen": False})
            echte = [b for b in sp["balken"]]
            for plan in plaene:
                if plan.parzelle_id in sp["ids"] or (sp["haupt"] and plan.parzelle_id == st.id):
                    b = _plan_balken(achse, plan, echte)
                    if b:
                        b["title"] += _bw_text(plan.parzelle, (plan.ernte or plan.saat).year)
                        sp["balken"].append(b)
                        legende[b["kultur"].name] = b["farbe"]
            _fruchtfolge_warnungen(sp["balken"])
            objekt = st if sp["haupt"] else next((q for q in sp["versionen"] if q.gueltig_am(date(bjahr, 7, 1))),
                                                 sp["versionen"][-1])
            sp["bw"] = bw_modul.bewirtschafter_im_jahr(objekt, bjahr)[0]
            # Hintergrund: geteilt / Schlag gilt nicht / nicht selbst bewirtschaftet
            if sp["haupt"]:
                for q in schlaege:
                    band = _band(achse, q.gueltig_von or achse.von, q.gueltig_bis or achse.bis,
                                 "in Schläge geteilt", "geteilt")
                    if band and band not in sp["baender"]:
                        sp["baender"].append(band)
                objekte = [st]
            else:
                objekte = sp["versionen"]
                gueltig = sorted((q.gueltig_von or achse.von, q.gueltig_bis or achse.bis) for q in objekte)
                frei, pos = [], achse.von
                for a, b in gueltig:
                    if a > pos:
                        frei.append((pos, a - timedelta(days=1)))
                    pos = max(pos, b + timedelta(days=1))
                if pos <= achse.bis:
                    frei.append((pos, achse.bis))
                for a, b in frei:
                    band = _band(achse, a, b, "Schlag gilt nicht", "ungueltig")
                    if band:
                        sp["baender"].append(band)
            for q in objekte:
                for nb in q.nicht_bewirtschaftet_jahre:
                    band = _band(achse, date(nb.jahr, 1, 1), date(nb.jahr, 12, 31), nb.grund or "nicht bewirtschaftet",
                                 "nicht-bew")
                    if band:
                        sp["baender"].append(band)
                if not q.aktiv:
                    band = _band(achse, q.gueltig_von or achse.von, q.gueltig_bis or achse.bis,
                                 "nicht selbst bewirtschaftet", "nicht-bew")
                    if band:
                        sp["baender"].append(band)
            for b in sp["balken"]:
                if (not b.get("plan") and not b.get("zwischen") and not b.get("gruenland")
                        and ("laufend" in b["klasse"] or "geschaetzt" in b["klasse"])
                        and b["von"] < heute - timedelta(days=400)
                        and "aktuelle Kultur" not in b["title"]):
                    hinweise.append(f"{sp['label']}: {b['text']} seit {_de(b['von'])} ohne Ernte")
        # Wunsch 17.12.2026: Was auf den Schlägen eingetragen ist, auch auf der Parzellenzeile markieren
        # (schmale farbige Streifen am unteren Rand, eine Spur je Schlag).
        marken = []
        for i, sp in enumerate([s for s in spuren if not s["haupt"]]):
            for b in sp["balken"]:
                if b.get("plan"):
                    continue
                marken.append({"links": b["links"], "breite": b["breite"], "farbe": b["farbe"], "spur": i,
                               "title": f"Schlag {sp['label']}:\n{b['title']}"})
        spuren[0]["schlag_marken"] = marken
        zeilen.append({"parzelle": st, "spuren": spuren})
    jahre = [{"jahr": j, "links": round(achse.pct(date(j, 1, 1)), 3),
              "breite": round(achse.pct(date(j, 12, 31) + timedelta(days=1)) - achse.pct(date(j, 1, 1)), 3)}
             for j in range(von_jahr, bis_jahr + 1)]
    monate = [round(achse.pct(date(j, m, 1)), 3) for j in range(von_jahr, bis_jahr + 1) for m in range(2, 13)]
    heute_pct = round(achse.pct(heute), 3) if achse.von <= heute <= achse.bis else None
    return {"zeilen": zeilen, "jahre": jahre, "monate": monate, "heute_pct": heute_pct,
            "legende": sorted(legende.items()), "hinweise": hinweise, "achse": achse}


def register_zeitlinie(app):
    from flask import render_template, request, redirect, url_for, flash, abort
    from flask_login import login_required, current_user

    def _jahr(name, standard):
        try:
            j = int(request.values.get(name) or standard)
        except ValueError:
            j = standard
        return max(2000, min(2100, j))

    @app.route("/zeitlinie")
    @login_required
    def zeitlinie():
        von, bis = _jahr("von", STANDARD_VON), _jahr("bis", STANDARD_BIS)
        if bis < von:
            von, bis = bis, von
        nur = request.args.get("parzelle", type=int)
        import jahr as jahr_modul
        bw_filter = request.args.get("bw", "")
        bjahr = jahr_modul.gewaehltes_jahr()
        daten = zeitlinie_daten(von, bis, nur, bw_filter=bw_filter, bjahr=bjahr)
        return render_template("zeitlinie.html", von=von, bis=bis, nur=nur, bw_filter=bw_filter, bw_jahr=bjahr,
                               nur_parzelle=db.session.get(Parzelle, nur) if nur else None,
                               kulturen=Kultur.query.order_by(Kultur.name).all(), heute=date.today(), **daten)

    @app.route("/zeitlinie/plan", methods=["POST"])
    @login_required
    def zeitlinie_plan():
        if not current_user.is_admin:
            abort(403)
        f = request.form
        zurueck = f.get("zurueck") or ""
        if not zurueck.startswith("/zeitlinie"):
            zurueck = url_for("zeitlinie")
        plan = db.session.get(KulturPlan, int(f["plan_id"])) if f.get("plan_id") else None
        aktion = f.get("aktion") or "speichern"
        if plan is not None and aktion == "loeschen":
            db.session.delete(plan)
            db.session.commit()
            flash("Planung gelöscht.", "success")
            return redirect(zurueck)
        if plan is not None and aktion == "erledigt":
            plan.erledigt = True
            db.session.commit()
            flash(f"Planung {plan.kultur.name} abgeschlossen (umgesetzt).", "success")
            return redirect(zurueck)
        try:
            p = db.session.get(Parzelle, int(f.get("parzelle_id") or 0))
            k = db.session.get(Kultur, int(f.get("kultur_id") or 0))
            saat = date.fromisoformat(f.get("saat") or "")
            ernte = date.fromisoformat(f["ernte"]) if f.get("ernte") else None
        except ValueError:
            p = k = saat = None
            ernte = None
        from datum_pruefung import pruefe_jahr
        try:
            pruefe_jahr(saat, "Geplante Saat", jahre_voraus=3)
            pruefe_jahr(ernte, "Geplante Ernte", jahre_voraus=4)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(zurueck)
        if p is None or k is None or saat is None:
            flash("Bitte Parzelle/Schlag, Kultur und geplante Saat angeben.", "error")
            return redirect(zurueck)
        if ernte and ernte < saat:
            flash("Die geplante Ernte liegt vor der Saat.", "error")
            return redirect(zurueck)
        if plan is None:
            plan = KulturPlan()
            db.session.add(plan)
        plan.parzelle_id, plan.kultur_id, plan.saat, plan.ernte = p.id, k.id, saat, ernte
        plan.zwischen = bool(f.get("zwischen"))
        plan.bemerkung = (f.get("bemerkung") or "").strip() or None
        db.session.commit()
        flash(f"Geplant: {k.name} auf {p.anzeige}, Saat {_de(saat)}" + (f", Ernte {_de(ernte)}" if ernte else "") + ".",
              "success")
        return redirect(zurueck)

    app.jinja_env.globals["zeitlinie_url_fuer"] = lambda p: url_for("zeitlinie", parzelle=p.id)
