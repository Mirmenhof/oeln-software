"""Bewirtschafter: wer eine Parzelle bzw. einen Schlag in einem Jahr bewirtschaftet.

Gespeichert wird „ab Jahr“ (ParzelleBewirtschafterJahr): ein Eintrag gilt im Jahr und in den
Folgejahren, bis ein späteres Jahr etwas anderes sagt (neues Jahr = Vorjahreswert). Ein Schlag ohne
eigenen Eintrag für das Jahr erbt den Bewirtschafter der Parzelle. Nicht selbst bewirtschaftete
Flächen (abgetauscht/abgegeben) haben keinen Bewirtschafter. Die ÖLN-Auswertung bleibt
gesamtbetrieblich – der Bewirtschafter ist nur Information, Filter und Flächensumme.
"""
from extensions import db
from models import Bewirtschafter, ParzelleBewirtschafterJahr, Parzelle, Lagerbewegung, Inventur, Mitarbeiter


def alle_bewirtschafter(nur_aktive=False):
    q = Bewirtschafter.query
    if nur_aktive:
        q = q.filter_by(aktiv=True)
    return q.order_by(Bewirtschafter.name).all()


def _bis_jahr(p, jahr):
    eintraege = [x for x in p.bewirtschafter_jahre if x.jahr <= jahr]
    return eintraege[-1] if eintraege else None


def bewirtschafter_im_jahr(p, jahr):
    """(Bewirtschafter oder None, Quelle als Text)."""
    import jahr as jahr_modul
    import einteilung
    if not jahr_modul.bewirtschaftet(p, jahr):
        return None, "nicht selbst bewirtschaftet"
    st = einteilung.stammparzelle(p)
    if st is not p:                                       # Schlag
        exakt = next((x for x in p.bewirtschafter_jahre if x.jahr == jahr), None)
        if exakt:
            return exakt.bewirtschafter, f"eigener Eintrag {jahr}"
        x = _bis_jahr(st, jahr)
        if x:
            return x.bewirtschafter, f"wie Parzelle {st.nummer}"
        x = _bis_jahr(p, jahr)
        return (x.bewirtschafter, f"seit {x.jahr}") if x else (None, "")
    x = _bis_jahr(p, jahr)
    if x is None:
        return None, ""
    return x.bewirtschafter, (f"eingetragen {jahr}" if x.jahr == jahr else f"seit {x.jahr} (Vorjahr übernommen)")


def setzen(p, jahr, bw):
    """Bewirtschafter ab ``jahr`` setzen (bw = Bewirtschafter oder None = eigenen Eintrag des Jahres
    entfernen → Vorjahr bzw. Parzelle gilt). Committet nicht."""
    x = next((x for x in p.bewirtschafter_jahre if x.jahr == jahr), None)
    if bw is None:
        if x is not None:
            p.bewirtschafter_jahre.remove(x)
        return
    if x is None:
        p.bewirtschafter_jahre.append(ParzelleBewirtschafterJahr(jahr=jahr, bewirtschafter_id=bw.id))
    else:
        x.bewirtschafter_id = bw.id
        x.bewirtschafter = bw


def flaechen_pro_bewirtschafter(parzellen, jahr):
    """[(Bewirtschafter oder None, ha), …] für die bewirtschafteten Parzellen/Schläge des Jahres."""
    summen = {}
    for p in parzellen:
        bw, quelle = bewirtschafter_im_jahr(p, jahr)
        if quelle == "nicht selbst bewirtschaftet":
            continue
        key = bw.id if bw else None
        alt = summen.get(key, (bw, 0.0))
        summen[key] = (bw, alt[1] + (p.flaeche_ha or 0))
    return sorted(summen.values(), key=lambda t: (t[0] is None, t[0].name if t[0] else ""))


def register_bewirtschafter(app):
    from flask import render_template, request, redirect, url_for, flash, abort
    from flask_login import login_required, current_user

    def nur_admin():
        if not current_user.is_admin:
            abort(403)

    @app.route("/bewirtschafter", methods=["GET", "POST"])
    @login_required
    def bewirtschafter_liste():
        if request.method == "POST":
            nur_admin()
            f = request.form
            bw = db.session.get(Bewirtschafter, int(f["id"])) if f.get("id") else Bewirtschafter()
            name, kurz = (f.get("name") or "").strip(), (f.get("kurz") or "").strip()
            if not name or not kurz:
                flash("Bitte Name und Kurzzeichen angeben.", "error")
                return redirect(url_for("bewirtschafter_liste"))
            andere = Bewirtschafter.query.filter(Bewirtschafter.name == name, Bewirtschafter.id != (bw.id or 0)).first()
            if andere:
                flash(f"„{name}“ gibt es schon.", "error")
                return redirect(url_for("bewirtschafter_liste"))
            bw.name, bw.kurz, bw.farbe = name, kurz[:10], f.get("farbe") or "#4a6b3f"
            bw.aktiv = bool(f.get("aktiv")) if f.get("id") else True
            if not bw.id:
                db.session.add(bw)
            db.session.commit()
            flash(f"Bewirtschafter „{bw.name}“ gespeichert.", "success")
            return redirect(url_for("bewirtschafter_liste"))
        anzahl = dict(db.session.query(ParzelleBewirtschafterJahr.bewirtschafter_id, db.func.count())
                      .group_by(ParzelleBewirtschafterJahr.bewirtschafter_id).all())
        return render_template("bewirtschafter.html", liste=alle_bewirtschafter(), anzahl=anzahl)

    @app.route("/bewirtschafter/<int:bid>/loeschen", methods=["POST"])
    @login_required
    def bewirtschafter_loeschen(bid):
        nur_admin()
        bw = db.session.get(Bewirtschafter, bid) or abort(404)
        if ParzelleBewirtschafterJahr.query.filter_by(bewirtschafter_id=bid).count():
            flash(f"„{bw.name}“ ist bei Parzellen eingetragen – bitte stattdessen inaktiv setzen.", "error")
        elif (Lagerbewegung.query.filter_by(bewirtschafter_id=bid).count()
              or Inventur.query.filter_by(bewirtschafter_id=bid).count()
              or Mitarbeiter.query.filter_by(bewirtschafter_id=bid).count()):
            flash(f"„{bw.name}“ hat Lagerbuchungen, Inventuren oder zugeordnete Mitarbeiter – bitte stattdessen inaktiv setzen.", "error")
        else:
            db.session.delete(bw)
            db.session.commit()
            flash(f"„{bw.name}“ gelöscht.", "success")
        return redirect(url_for("bewirtschafter_liste"))

    @app.route("/parzellen/<int:pid>/bewirtschafter/<int:jahr>", methods=["POST"])
    @login_required
    def parzelle_bewirtschafter(pid, jahr):
        nur_admin()
        p = db.session.get(Parzelle, pid) or abort(404)
        bid = request.form.get("bewirtschafter_id", type=int)
        bw = db.session.get(Bewirtschafter, bid) if bid else None
        setzen(p, jahr, bw)
        db.session.commit()
        neu, quelle = bewirtschafter_im_jahr(p, jahr)
        flash(f"Bewirtschafter {jahr}: {neu.name if neu else '–'} ({quelle})." if neu or quelle else
              f"Bewirtschafter {jahr} entfernt.", "success")
        return redirect(url_for("parzelle_detail", pid=pid) + "#jahr")

    @app.route("/parzellen/bewirtschafter-setzen", methods=["POST"])
    @login_required
    def parzellen_bewirtschafter_setzen():
        nur_admin()
        f = request.form
        jahr = f.get("jahr", type=int)
        bid = f.get("bewirtschafter_id", type=int)
        bw = db.session.get(Bewirtschafter, bid) if bid else None
        ids = [int(x) for x in f.getlist("ids") if x.isdigit()]
        if not jahr or not ids:
            flash("Bitte Parzellen ankreuzen und ein Jahr wählen.", "error")
            return redirect(url_for("parzellen_liste"))
        for p in Parzelle.query.filter(Parzelle.id.in_(ids)).all():
            setzen(p, jahr, bw)
        db.session.commit()
        flash(f"Bewirtschafter ab {jahr} für {len(ids)} Parzelle(n)/Schläge: {bw.name if bw else 'Eintrag entfernt'}.",
              "success")
        zurueck = f.get("zurueck") or ""
        return redirect(zurueck if zurueck.startswith("/parzellen") else url_for("parzellen_liste"))

    app.jinja_env.globals.update(bewirtschafter_im_jahr=bewirtschafter_im_jahr,
                                 alle_bewirtschafter=alle_bewirtschafter)
