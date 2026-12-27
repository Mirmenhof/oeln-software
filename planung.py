"""Planung Düngung und Pflanzenschutz (Wunsch 17.12.2026).

Im Winter wird pro Kultur und Jahr geplant, was gedüngt und gespritzt wird (Kulturplan).
Der Plan gilt für alle Parzellen/Schläge, die im Jahr diese Kultur haben, und kann je Parzelle
angepasst werden (Massnahme weglassen, Menge/Zeitpunkt ändern, zusätzliche Massnahme).
Die Bedarfsliste rechnet aus, wie viel von jedem Mittel gebraucht wird, und vergleicht mit dem Lager.
Die Planung zählt nirgends als Eintrag (keine ÖLN-Auswertung, kein Lagerverbrauch).
"""
import re
from datetime import date

from flask import render_template, request, redirect, url_for, flash, abort
from flask_login import login_required

from extensions import db
from models import PlanMassnahme, PlanErledigt, Kultur, Parzelle, Duengemittel, Pflanzenschutzmittel

MONATE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
          "Oktober", "November", "Dezember"]


def standard_jahr():
    """Ab September wird fürs nächste Jahr geplant."""
    heute = date.today()
    return heute.year + 1 if heute.month >= 9 else heute.year


def _zahl(text):
    """«1,5», «1.5 l», «0,5kg» → 1.5 / 0.5; leer → None; sonst ValueError."""
    t = (text or "").strip().replace(",", ".")
    if not t:
        return None
    m = re.match(r"^\s*(\d+(?:\.\d+)?|\.\d+)\s*[a-zA-Zäöü/%. ]*$", t)
    if not m:
        raise ValueError(text)
    return float(m.group(1))


def _sortkey(m):
    return (m.monat or 13, (m.zeitpunkt or "").lower(), (m.mischung or "").lower(), m.art, m.mittel_name.lower(), m.id or 0)


# ------------------------------------------------------------ Berechnungen --

def parzellen_mit_kulturen(jahr):
    """[(Parzelle, [Kultur, ...])] aller im Jahr gültigen, selbst bewirtschafteten Parzellen bzw. Schläge.
    Kultur wie überall in der App (Einträge, gespeichert, Dauerkultur oder in der Zeitlinie geplant)."""
    import jahr as jm
    from parzellen import parzellen_gueltig_am
    nach_name = {k.name: k for k in Kultur.query.all()}
    aus = []
    for p in parzellen_gueltig_am(jm.stichtag(jahr)):
        if not jm.bewirtschaftet(p, jahr):
            continue
        namen = [n.strip() for n in (jm.kultur_text(p, jahr).get("haupt") or "").split(",") if n.strip()]
        aus.append((p, [nach_name[n] for n in namen if n in nach_name]))
    return aus


def kulturplan(jahr, kultur_id):
    return sorted(PlanMassnahme.query.filter_by(jahr=jahr, kultur_id=kultur_id, parzelle_id=None).all(),
                  key=_sortkey)


def parzellenplan(p, jahr, kulturen):
    """Plan der Parzelle: Liste von Dicts {m, basis, status} mit status Plan | angepasst | weggelassen |
    zusätzlich. m ist die Massnahme, die gilt (bei «weggelassen» die des Kulturplans)."""
    eigene = PlanMassnahme.query.filter_by(jahr=jahr, parzelle_id=p.id).all()
    ersatz = {e.ersetzt_id: e for e in eigene if e.ersetzt_id}
    aus = []
    for k in kulturen:
        for b in kulturplan(jahr, k.id):
            e = ersatz.get(b.id)
            if e is None:
                aus.append({"m": b, "basis": b, "status": "Plan", "kultur": k})
            elif e.weglassen:
                aus.append({"m": b, "basis": b, "status": "weggelassen", "kultur": k, "anpassung": e})
            else:
                aus.append({"m": e, "basis": b, "status": "angepasst", "kultur": k, "anpassung": e})
    for e in eigene:
        if not e.ersetzt_id:
            aus.append({"m": e, "basis": None, "status": "zusätzlich", "kultur": e.kultur, "anpassung": e})
    erledigt = {x.massnahme_id: x for x in PlanErledigt.query.filter_by(parzelle_id=p.id).all()}
    for z in aus:
        z["erledigt"] = erledigt.get(z["m"].id)
    return sorted(aus, key=lambda x: _sortkey(x["m"]))


def offen_fuer_erfassen(parzellen_ids, tag, art):
    """Geplante, noch nicht erledigte Massnahmen (Art Düngung bzw. Pflanzenschutz) der Parzellen für das
    Schnell erfassen am Tag. Gleiche Tankmischung bzw. Massnahme mit gleichen Mitteln und Mengen auf
    mehreren Parzellen wird zu einem Vorschlag zusammengefasst (Wunsch 25.12.2026)."""
    import jahr as jm
    from mobil import kultur_am
    nach_name = {k.name: k for k in Kultur.query.all()}
    gruppen = {}
    for pid in parzellen_ids:
        p = db.session.get(Parzelle, pid)
        if p is None:
            continue
        laufend = kultur_am(p, tag)
        for jahr in (tag.year, tag.year + 1):
            namen = [n.strip() for n in (jm.kultur_text(p, jahr).get("haupt") or "").split(",") if n.strip()]
            kulturen = [nach_name[n] for n in namen if n in nach_name]
            if laufend is not None:
                # nur der Plan der Kultur, die am Tag auf dem Feld steht (Herbstsaat: Plan des Erntejahrs)
                kulturen = [k for k in kulturen if k.id == laufend.id]
            zeilen = [z for z in parzellenplan(p, jahr, kulturen)
                      if z["status"] != "weggelassen" and not z["erledigt"] and z["m"].art == art
                      and z["m"].mittel is not None]
            if laufend is not None:
                zeilen = [z for z in zeilen if z["m"].kultur_id in (None, laufend.id) or z["status"] == "zusätzlich"]
            je = {}
            for z in zeilen:
                m = z["m"]
                je.setdefault((jahr, m.mischung or f"#{(z['basis'] or m).id}"), []).append(m)
            for (jahr_, name), liste in je.items():
                liste.sort(key=_sortkey)
                mittel = tuple(((f"d{m.duengemittel_id}" if art == "Pflanzenschutz" else str(m.duengemittel_id))
                                if m.duengemittel_id else str(m.psm_id), m.menge_pro_ha) for m in liste)
                g = gruppen.setdefault((jahr_, name, mittel), {
                    "jahr": jahr_, "titel": liste[0].mischung or liste[0].mittel_name,
                    "wann": " · ".join(x for x in ((MONATE[liste[0].monat - 1] if liste[0].monat else ""),
                                                   liste[0].zeitpunkt or "") if x),
                    "kultur": liste[0].kultur.name if liste[0].kultur else "",
                    "mittel": [{"id": mid, "name": m.mittel_name, "einheit": m.einheit,
                                "proha": ("%g" % m.menge_pro_ha) if m.menge_pro_ha is not None else ""}
                               for (mid, _x), m in zip(mittel, liste)],
                    "parzellen": [], "plan": []})
                g["parzellen"].append(p.anzeige)
                g["plan"] += [f"{p.id}:{m.id}" for m in liste]
    return sorted(gruppen.values(), key=lambda g: (g["jahr"], g["wann"] == "", g["titel"].lower()))


def erledigt_markieren(paare, parzellen_ids, tag):
    """paare: «Parzelle:Massnahme» aus dem Formular; nur für die gespeicherten Parzellen."""
    ids = {int(x) for x in parzellen_ids}
    for t in paare:
        teile = (t or "").split(":")
        if len(teile) != 2 or not all(x.isdigit() for x in teile):
            continue
        pid, mid = int(teile[0]), int(teile[1])
        if pid not in ids or db.session.get(PlanMassnahme, mid) is None:
            continue
        if not PlanErledigt.query.filter_by(massnahme_id=mid, parzelle_id=pid).first():
            db.session.add(PlanErledigt(massnahme_id=mid, parzelle_id=pid, datum=tag))


def bedarf(jahr, lager="alle"):
    """Bedarf je Mittel für das Jahr: Liste von Dicts, dazu die Parzellen ohne Kultur.
    lager = Bewirtschafter-ID (None = ohne) oder "alle". «Fehlt» wird je Bewirtschafter gerechnet,
    weil die Lager getrennt sind (Wunsch 25.12.2026)."""
    from lager import soll_bestand, verbrauch_zuordnen
    from bewirtschafter import bewirtschafter_im_jahr
    verbrauch_zuordnen()
    summen = {}
    for p, kulturen in parzellen_mit_kulturen(jahr):
        bw = bewirtschafter_im_jahr(p, jahr)[0]
        bw_id = bw.id if bw else None
        if lager != "alle" and bw_id != lager:
            continue
        for z in parzellenplan(p, jahr, kulturen):
            if z["status"] == "weggelassen":
                continue
            m = z["m"]
            if m.mittel is None:
                continue
            schluessel = ("psm", m.psm_id) if m.psm_id else ("duenger", m.duengemittel_id)
            s = summen.setdefault(schluessel, {"mittel": m.mittel, "gruppe": schluessel[0], "art": m.art,
                                               "einheit": m.einheit, "menge": 0.0, "flaeche": 0.0,
                                               "ohne_menge": 0, "parzellen": set(), "je_lager": {}})
            s["parzellen"].add(p.id)
            s["flaeche"] += p.flaeche_ha or 0
            s["je_lager"].setdefault(bw_id, 0.0)
            if m.menge_pro_ha is None:
                s["ohne_menge"] += 1
            else:
                s["menge"] += m.menge_pro_ha * (p.flaeche_ha or 0)
                s["je_lager"][bw_id] += m.menge_pro_ha * (p.flaeche_ha or 0)
    aus = []
    for (gruppe, mid), s in summen.items():
        s["lager"] = soll_bestand(gruppe, mid, lager=lager)
        s["fehlt_je_lager"] = {i: f for i, menge in s["je_lager"].items()
                               if (f := round(menge - soll_bestand(gruppe, mid, lager=i), 6)) > 0}
        s["fehlt"] = sum(s["fehlt_je_lager"].values())
        s["anzahl"] = len(s["parzellen"])
        aus.append(s)
    return sorted(aus, key=lambda s: (s["art"], s["mittel"].name.lower()))


# ---------------------------------------------------------------- Formular --

def mittel_auswahl(kulturen, jahr):
    """Mittel für die Formulare; Pflanzenschutzmittel nur, wenn sie für alle Kulturen zugelassen sind
    (Wunsch 26.12.2026). psm: [(Mittel, Hinweis)], gefiltert: Namen der Kulturen (leer = alle Mittel)."""
    import zulassung_kulturen
    psm, gefiltert = zulassung_kulturen.fuer_planung(
        Pflanzenschutzmittel.query.order_by(Pflanzenschutzmittel.name).all(), kulturen, jahr)
    return {"duenger": Duengemittel.query.order_by(Duengemittel.name).all(), "psm": psm,
            "psm_ids": {m.id for m, _h in psm}, "gefiltert": gefiltert}


def aus_formular(m, form, wahl=None, menge=None):
    """Formularwerte in die Massnahme übernehmen. Gibt eine Fehlermeldung oder None zurück.
    wahl/menge: für Formulare mit mehreren Mitteln (Tankmischung) die Werte einer Zeile."""
    wahl = ((form.get("mittel") if wahl is None else wahl) or "").strip()
    menge = form.get("menge_pro_ha") if menge is None else menge
    m.psm_id = m.duengemittel_id = None
    if wahl.startswith("p") and wahl[1:].isdigit() and db.session.get(Pflanzenschutzmittel, int(wahl[1:])):
        m.psm_id = int(wahl[1:])
    elif wahl.startswith("d") and wahl[1:].isdigit() and db.session.get(Duengemittel, int(wahl[1:])):
        m.duengemittel_id = int(wahl[1:])
    else:
        return "Bitte ein Mittel wählen."
    try:
        m.menge_pro_ha = _zahl(menge)
    except ValueError:
        return f"Menge pro ha «{menge}» ist keine Zahl."
    monat = form.get("monat") or ""
    m.monat = int(monat) if monat.isdigit() and 1 <= int(monat) <= 12 else None
    m.zeitpunkt = (form.get("zeitpunkt") or "").strip()[:80] or None
    m.bemerkung = (form.get("bemerkung") or "").strip()[:300] or None
    m.mischung = (form.get("mischung") or "").strip()[:40] or None
    return None


def mehrere_aus_formular(form, neu):
    """Alle ausgefüllten Mittel-Zeilen eines Formulars (Tankmischung). neu(): leere Massnahme.
    Mehr als ein Mittel ohne Namen: Name «Tankmischung». Gibt (Liste, Fehler) zurück."""
    zeilen = [(w, mg) for w, mg in zip(form.getlist("mittel"), form.getlist("menge_pro_ha")) if (w or "").strip()]
    if not zeilen:
        return [], "Bitte ein Mittel wählen."
    if len({w for w, _ in zeilen}) != len(zeilen):
        return [], "Ein Mittel ist doppelt in der Tankmischung."
    aus = []
    for w, mg in zeilen:
        m = neu()
        fehler = aus_formular(m, form, w, mg)
        if fehler:
            return [], fehler
        if len(zeilen) > 1 and not m.mischung:
            m.mischung = "Tankmischung"
        aus.append(m)
    return aus, None


# ----------------------------------------------------------------- Routen ----

def _zurueck(standard):
    z = request.form.get("zurueck") or ""
    return z if z.startswith("/") and not z.startswith("//") else standard


def register_planung(app):
    app.jinja_env.globals.update(PLAN_MONATE=MONATE)

    def jahr_aus_anfrage():
        try:
            return int(request.args.get("jahr") or standard_jahr())
        except ValueError:
            return standard_jahr()

    @app.route("/planung")
    @login_required
    def planung():
        jahr = jahr_aus_anfrage()
        liste = parzellen_mit_kulturen(jahr)
        kulturen = {}
        ohne = []
        for p, ks in liste:
            if not ks:
                ohne.append(p)
            for k in ks:
                e = kulturen.setdefault(k.id, {"kultur": k, "parzellen": [], "flaeche": 0.0})
                e["parzellen"].append(p)
                e["flaeche"] += p.flaeche_ha or 0
        for e in kulturen.values():
            e["plan"] = kulturplan(jahr, e["kultur"].id)
            ids = [p.id for p in e["parzellen"]]
            e["anpassungen"] = PlanMassnahme.query.filter(PlanMassnahme.jahr == jahr,
                                                          PlanMassnahme.parzelle_id.in_(ids)).count() if ids else 0
        zeilen = sorted(kulturen.values(), key=lambda e: (e["kultur"].gruppe or "", e["kultur"].name.lower()))
        return render_template("planung.html", jahr=jahr, zeilen=zeilen, ohne=ohne)

    @app.route("/planung/<int:jahr>/kultur/<int:kid>")
    @login_required
    def planung_kultur(jahr, kid):
        k = db.session.get(Kultur, kid) or abort(404)
        parzellen = [p for p, ks in parzellen_mit_kulturen(jahr) if any(x.id == kid for x in ks)]
        anpassungen = {}
        for e in PlanMassnahme.query.filter(PlanMassnahme.jahr == jahr,
                                            PlanMassnahme.parzelle_id.in_([p.id for p in parzellen] or [0])).all():
            anpassungen[e.parzelle_id] = anpassungen.get(e.parzelle_id, 0) + 1
        vorjahr = PlanMassnahme.query.filter_by(jahr=jahr - 1, kultur_id=kid, parzelle_id=None).count()
        return render_template("planung_kultur.html", jahr=jahr, kultur=k, plan=kulturplan(jahr, kid),
                               parzellen=parzellen, flaeche=sum(p.flaeche_ha or 0 for p in parzellen),
                               anpassungen=anpassungen, vorjahr=vorjahr, auswahl=mittel_auswahl([k], jahr))

    @app.route("/planung/<int:jahr>/kultur/<int:kid>/neu", methods=["POST"])
    @login_required
    def planung_kultur_neu(jahr, kid):
        db.session.get(Kultur, kid) or abort(404)
        neue, fehler = mehrere_aus_formular(request.form, lambda: PlanMassnahme(jahr=jahr, kultur_id=kid))
        if fehler:
            flash(fehler, "error")
        else:
            for m in neue:
                db.session.add(m)
            db.session.commit()
            flash(f"{', '.join(m.mittel_name for m in neue)} geplant.", "success")
        return redirect(url_for("planung_kultur", jahr=jahr, kid=kid))

    @app.route("/planung/<int:jahr>/kultur/<int:kid>/vorjahr", methods=["POST"])
    @login_required
    def planung_vorjahr(jahr, kid):
        alt = PlanMassnahme.query.filter_by(jahr=jahr - 1, kultur_id=kid, parzelle_id=None).all()
        for a in alt:
            db.session.add(PlanMassnahme(jahr=jahr, kultur_id=kid, duengemittel_id=a.duengemittel_id,
                                         psm_id=a.psm_id, menge_pro_ha=a.menge_pro_ha, monat=a.monat,
                                         zeitpunkt=a.zeitpunkt, bemerkung=a.bemerkung, mischung=a.mischung))
        db.session.commit()
        flash(f"{len(alt)} Massnahme(n) aus {jahr - 1} übernommen.", "success")
        return redirect(url_for("planung_kultur", jahr=jahr, kid=kid))

    @app.route("/planung/<int:jahr>/parzelle/<int:pid>")
    @login_required
    def planung_parzelle(jahr, pid):
        p = db.session.get(Parzelle, pid) or abort(404)
        kulturen = next((ks for q, ks in parzellen_mit_kulturen(jahr) if q.id == pid), [])
        return render_template("planung_parzelle.html", jahr=jahr, p=p, kulturen=kulturen,
                               zeilen=parzellenplan(p, jahr, kulturen), auswahl=mittel_auswahl(kulturen, jahr))

    @app.route("/planung/<int:jahr>/parzelle/<int:pid>/neu", methods=["POST"])
    @login_required
    def planung_parzelle_neu(jahr, pid):
        db.session.get(Parzelle, pid) or abort(404)
        ersetzt = request.form.get("ersetzt_id")
        basis = db.session.get(PlanMassnahme, int(ersetzt)) if ersetzt and ersetzt.isdigit() else None
        if basis is not None:
            # bestehende Anpassung derselben Massnahme ersetzen
            PlanMassnahme.query.filter_by(jahr=jahr, parzelle_id=pid, ersetzt_id=basis.id).delete()
        m = PlanMassnahme(jahr=jahr, parzelle_id=pid, ersetzt_id=basis.id if basis else None,
                          kultur_id=basis.kultur_id if basis else (int(request.form["kultur_id"])
                                                                    if (request.form.get("kultur_id") or "").isdigit()
                                                                    else None))
        neue = [m]
        if request.form.get("weglassen") and basis is not None:
            m.weglassen = True
            m.duengemittel_id, m.psm_id = basis.duengemittel_id, basis.psm_id
        elif basis is not None:
            fehler = aus_formular(m, request.form)
            if fehler:
                db.session.rollback()
                flash(fehler, "error")
                return redirect(url_for("planung_parzelle", jahr=jahr, pid=pid))
        else:
            neue, fehler = mehrere_aus_formular(
                request.form, lambda: PlanMassnahme(jahr=jahr, parzelle_id=pid, kultur_id=m.kultur_id))
            if fehler:
                db.session.rollback()
                flash(fehler, "error")
                return redirect(url_for("planung_parzelle", jahr=jahr, pid=pid))
        for x in neue:
            db.session.add(x)
        db.session.commit()
        flash("Plan der Parzelle angepasst.", "success")
        return redirect(url_for("planung_parzelle", jahr=jahr, pid=pid))

    @app.route("/planung/massnahme/<int:mid>/bearbeiten", methods=["POST"])
    @login_required
    def planung_bearbeiten(mid):
        m = db.session.get(PlanMassnahme, mid) or abort(404)
        fehler = aus_formular(m, request.form)
        if fehler:
            db.session.rollback()
            flash(fehler, "error")
        else:
            db.session.commit()
            flash("Massnahme gespeichert.", "success")
        return redirect(_zurueck(url_for("planung", jahr=m.jahr)))

    @app.route("/planung/massnahme/<int:mid>/loeschen", methods=["POST"])
    @login_required
    def planung_loeschen(mid):
        m = db.session.get(PlanMassnahme, mid) or abort(404)
        jahr = m.jahr
        # Anpassungen der Parzellen zu dieser Massnahme des Kulturplans fallen mit weg, ebenso «erledigt»
        weg = [m.id] + [x.id for x in PlanMassnahme.query.filter_by(ersetzt_id=m.id).all()]
        PlanErledigt.query.filter(PlanErledigt.massnahme_id.in_(weg)).delete(synchronize_session=False)
        PlanMassnahme.query.filter_by(ersetzt_id=m.id).delete()
        db.session.delete(m)
        db.session.commit()
        flash("Gelöscht.", "success")
        return redirect(_zurueck(url_for("planung", jahr=jahr)))

    @app.route("/planung/erledigt/<int:eid>/zuruecksetzen", methods=["POST"])
    @login_required
    def planung_erledigt_zuruecksetzen(eid):
        e = db.session.get(PlanErledigt, eid) or abort(404)
        db.session.delete(e)
        db.session.commit()
        flash("Wieder als offen markiert.", "success")
        return redirect(_zurueck(url_for("planung")))

    @app.route("/planung/<int:jahr>/bedarf")
    @login_required
    def planung_bedarf(jahr):
        wahl = request.args.get("lager", type=int)
        lager = "alle" if wahl is None else (wahl or None)
        return render_template("planung_bedarf.html", jahr=jahr, zeilen=bedarf(jahr, lager), lager=lager)
