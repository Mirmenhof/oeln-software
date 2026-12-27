"""Lager & Inventar für Pflanzenschutzmittel und Düngemittel.

Grundidee: ein gemeinsames Lagerbuch (Tabelle ``lagerbewegung``). Jeder
Artikel wird über (gruppe, artikel_id) angesprochen — gruppe "psm" oder
"duenger". Bewegungsarten:

  * Inventur   – gezählter Bestand an einem Stichtag (setzt den Bestand neu)
  * Zugang     – Einkauf/Lieferung (+)
  * Verbrauch  – automatisch aus Behandlungen bzw. Düngungen (−)
  * Korrektur  – manuelle Korrektur (+/−), z. B. Bruch, Rückgabe

Soll-Bestand an einem Datum = letzte abgeschlossene Inventur bis zu diesem
Datum + Zugänge − Verbräuche ± Korrekturen seit dieser Inventur (bis und mit
Datum). Die Inventur gilt als „Ende des Stichtags“: Bewegungen mit Datum am
Stichtag sind im gezählten Bestand schon enthalten.

Jeder Bewirtschafter hat ein eigenes Lager mit eigener Inventur (Wunsch
25.12.2026): Zugänge, Korrekturen und Inventuren gehören dem gewählten
Bewirtschafter, Verbräuche dem Lager der Person, die die Arbeit macht
(Mitarbeiter.bewirtschafter_id). Hat sie kein eigenes Lager oder ist keine
Person eingetragen, zählt der Bewirtschafter der Parzelle im Jahr der Arbeit.
Fehlt auch der, bleibt eine Buchung „nicht zugeteilt“
(bewirtschafter_id leer).
"""
import csv
import io
from datetime import date, datetime, timezone
from functools import wraps

from flask import (
    render_template, redirect, url_for, request, flash, abort, Response, session
)
from flask_login import login_required, current_user

import parzellen as parzellen_modul
from extensions import db
from models import (
    Pflanzenschutzmittel, Duengemittel, Parzelle, Kultur, Sorte,
    Lagerbewegung, PsmBehandlung, Duengung, Inventur, Inventurposition,
    Bewirtschafter, Mitarbeiter, LAGER_GRUPPEN, INVENTUR_STATUS,
)

ALLE_LAGER = "alle"   # Bestand über die Lager aller Bewirtschafter zusammen


# ------------------------------------------------------------ Artikel-Helfer --

def artikel_modell(gruppe):
    if gruppe == "psm":
        return Pflanzenschutzmittel
    if gruppe == "duenger":
        return Duengemittel
    raise ValueError(f"Unbekannte Gruppe: {gruppe}")


def artikel_einheit(gruppe, artikel):
    if gruppe == "psm":
        return artikel.lagereinheit or "l"
    return artikel.lagereinheit or "kg"


def inventar_artikel(gruppe, lager=ALLE_LAGER):
    """Alle Artikel einer Gruppe, die im Inventar (des Lagers) geführt werden."""
    modell = artikel_modell(gruppe)
    q = modell.query.order_by(modell.name)
    if gruppe == "duenger":
        q = q.filter(Duengemittel.inventarisieren.is_(True))
    # inaktive Mittel nur, solange noch Bestand da ist
    bestaende = aktuelle_bestaende(gruppe, lager)
    return [a for a in q if a.aktiv or abs(bestaende.get(a.id, 0)) > 1e-9]


def hole_artikel(gruppe, artikel_id):
    if gruppe not in LAGER_GRUPPEN:
        return None
    return db.session.get(artikel_modell(gruppe), artikel_id)


# ------------------------------------------------- Lager der Bewirtschafter --

def lager_liste():
    """[(id, Name), …] der Lager: aktive Bewirtschafter und solche mit Buchungen. id None = nicht zugeteilt
    (nur wenn es solche Buchungen oder noch keinen Bewirtschafter gibt)."""
    benutzt = {r[0] for r in db.session.query(Lagerbewegung.bewirtschafter_id).distinct()}
    benutzt |= {r[0] for r in db.session.query(Inventur.bewirtschafter_id).distinct()}
    aus = [(b.id, b.name) for b in Bewirtschafter.query.order_by(Bewirtschafter.name) if b.aktiv or b.id in benutzt]
    if not aus:
        return [(None, "Betrieb")]
    if None in benutzt:
        aus.append((None, "Nicht zugeteilt"))
    return aus


def gewaehltes_lager():
    """Lager aus ?lager=… (0 = nicht zugeteilt), sonst das zuletzt gewählte, sonst das eigene."""
    lager = lager_liste()
    ids = [i for i, _name in lager]
    if (request.args.get("lager") or "").isdigit():
        session["lager"] = int(request.args["lager"])
    if "lager" in session and (session["lager"] or None) in ids:
        return session["lager"] or None
    return current_user.bewirtschafter_id if current_user.bewirtschafter_id in ids else ids[0]


def _verbrauch_lager(person_id, parzelle, datum):
    """Bewirtschafter-ID, aus dessen Lager abgebucht wird: wer die Arbeit macht, sonst wer die Parzelle hat."""
    from bewirtschafter import bewirtschafter_im_jahr
    person = db.session.get(Mitarbeiter, person_id) if person_id else None
    if person is not None and person.bewirtschafter_id:
        return person.bewirtschafter_id
    bw = bewirtschafter_im_jahr(parzelle, datum.year)[0] if parzelle is not None else None
    return bw.id if bw else None


def verbrauch_zuordnen():
    """Verbräuche nachführen, wenn die Zuordnung einer Person oder der Bewirtschafter einer Parzelle geändert wurde."""
    bekannt, geaendert = {}, 0
    for modell, spalte in ((PsmBehandlung, Lagerbewegung.behandlung_id), (Duengung, Lagerbewegung.duengung_id)):
        for b, x in db.session.query(Lagerbewegung, modell).join(modell, spalte == modell.id).all():
            schluessel = (x.mitarbeiter_id, x.parzelle_id, x.datum.year)
            if schluessel not in bekannt:
                bekannt[schluessel] = _verbrauch_lager(x.mitarbeiter_id, x.parzelle, x.datum)
            if b.bewirtschafter_id != bekannt[schluessel]:
                b.bewirtschafter_id = bekannt[schluessel]
                geaendert += 1
    if geaendert:
        db.session.commit()
    return geaendert


# ------------------------------------------------------------- Berechnungen --

def soll_bestand(gruppe, artikel_id, bis=None, ohne_inventur_id=None, lager=ALLE_LAGER):
    """Soll-Bestand eines Artikels per Datum ``bis`` (inklusive) im Lager eines Bewirtschafters
    (``lager`` = Bewirtschafter-ID, None = nicht zugeteilt, ALLE_LAGER = Summe aller Lager).

    ``ohne_inventur_id``: Inventur-Buchungen dieser Inventur ignorieren (wird
    beim Abschliessen gebraucht, damit die eigene Zählung nicht mitzählt).
    """
    if lager == ALLE_LAGER:
        # je Lager rechnen: eine Inventur setzt nur den Bestand des eigenen Lagers neu
        ids = [r[0] for r in db.session.query(Lagerbewegung.bewirtschafter_id)
               .filter_by(gruppe=gruppe, artikel_id=artikel_id).distinct()]
        return round(sum(soll_bestand(gruppe, artikel_id, bis, ohne_inventur_id, i) for i in ids), 6)
    q = Lagerbewegung.query.filter_by(gruppe=gruppe, artikel_id=artikel_id, bewirtschafter_id=lager)
    if bis is not None:
        q = q.filter(Lagerbewegung.datum <= bis)
    bewegungen = q.all()

    inventuren = [b for b in bewegungen
                  if b.art == "Inventur" and (ohne_inventur_id is None or b.inventur_id != ohne_inventur_id)]
    start, start_datum = 0.0, None
    if inventuren:
        letzte = max(inventuren, key=lambda b: (b.datum, b.id))
        start, start_datum = letzte.menge, letzte.datum

    summe = start
    for b in bewegungen:
        if b.art == "Inventur":
            continue
        if start_datum is not None and b.datum <= start_datum:
            continue
        summe += b.wirkung
    return round(summe, 6)


def aktuelle_bestaende(gruppe, lager=ALLE_LAGER):
    """{artikel_id: aktueller Soll-Bestand} für alle Artikel mit Bewegungen."""
    ids = {r[0] for r in db.session.query(Lagerbewegung.artikel_id).filter_by(gruppe=gruppe).distinct()}
    return {aid: soll_bestand(gruppe, aid, lager=lager) for aid in ids}


def letzte_inventur_datum(gruppe, artikel_id, lager):
    b = (Lagerbewegung.query.filter_by(gruppe=gruppe, artikel_id=artikel_id, art="Inventur", bewirtschafter_id=lager)
         .order_by(Lagerbewegung.datum.desc(), Lagerbewegung.id.desc()).first())
    return b.datum if b else None


# --------------------------------------------- Automatischer Verbrauch-Sync --

def sync_verbrauch_behandlung(behandlung, mitarbeiter_id=None):
    """Legt die Verbrauchsbuchung zur Behandlung an bzw. aktualisiert sie."""
    b = Lagerbewegung.query.filter_by(behandlung_id=behandlung.id).first()
    if behandlung.ohne_lager:   # historischer Eintrag: nie ins Lager buchen
        if b is not None:
            db.session.delete(b)
        return None
    psm = behandlung.psm or db.session.get(Pflanzenschutzmittel, behandlung.psm_id)
    parzelle = db.session.get(Parzelle, behandlung.parzelle_id) if behandlung.parzelle_id else None
    lager = _verbrauch_lager(behandlung.mitarbeiter_id or mitarbeiter_id, parzelle, behandlung.datum)
    einheit = artikel_einheit("psm", psm)        # vor dem Anlegen (Abfragen lösen sonst einen halben Flush aus)
    neu = b is None
    if neu:
        b = Lagerbewegung(behandlung_id=behandlung.id, art="Verbrauch")
    b.gruppe = "psm"
    b.artikel_id = behandlung.psm_id
    b.bewirtschafter_id = lager
    b.datum = behandlung.datum
    b.menge = behandlung.menge
    b.einheit = einheit
    b.mitarbeiter_id = behandlung.mitarbeiter_id or mitarbeiter_id
    b.bemerkung = "Automatisch aus Pflanzenschutz-Behandlung"
    if neu:
        db.session.add(b)
    return b


def sync_verbrauch_duengung(duengung, mitarbeiter_id=None):
    """Verbrauchsbuchung zur Düngung anlegen/aktualisieren — oder entfernen,
    wenn der Dünger nicht inventarisiert wird (z. B. Hofdünger)."""
    b = Lagerbewegung.query.filter_by(duengung_id=duengung.id).first()
    dm = duengung.duengemittel or db.session.get(Duengemittel, duengung.duengemittel_id)
    if not dm.inventarisieren or duengung.ohne_lager:
        if b is not None:
            db.session.delete(b)
        return None
    parzelle = db.session.get(Parzelle, duengung.parzelle_id) if duengung.parzelle_id else None
    lager = _verbrauch_lager(duengung.mitarbeiter_id or mitarbeiter_id, parzelle, duengung.datum)
    if b is None:
        b = Lagerbewegung(duengung_id=duengung.id, art="Verbrauch")
        db.session.add(b)
    b.gruppe = "duenger"
    b.artikel_id = duengung.duengemittel_id
    b.bewirtschafter_id = lager
    b.datum = duengung.datum
    b.menge = duengung.menge
    b.einheit = artikel_einheit("duenger", dm)
    b.mitarbeiter_id = duengung.mitarbeiter_id or mitarbeiter_id
    b.bemerkung = "Automatisch aus Düngung"
    return b


def artikel_in_verwendung(gruppe, artikel_id):
    """Text, falls der Artikel noch Buchungen/Behandlungen/Düngungen hat."""
    n = Lagerbewegung.query.filter_by(gruppe=gruppe, artikel_id=artikel_id).count()
    if gruppe == "psm":
        from models import PlanMassnahme
        n += PsmBehandlung.query.filter_by(psm_id=artikel_id).count()
        n += PlanMassnahme.query.filter_by(psm_id=artikel_id).count()
    else:
        n += Duengung.query.filter_by(duengemittel_id=artikel_id).count()
    return n


def loesche_verbrauch(behandlung_id=None, duengung_id=None):
    if behandlung_id is not None:
        Lagerbewegung.query.filter_by(behandlung_id=behandlung_id).delete()
    if duengung_id is not None:
        Lagerbewegung.query.filter_by(duengung_id=duengung_id).delete()


# ------------------------------------------------------------------ Inventur --

def inventur_anlegen(bezeichnung, stichtag, gruppen, erstellt_von_id=None, lager=None):
    inv = Inventur(bezeichnung=bezeichnung, stichtag=stichtag, status="offen",
                   erstellt_von_id=erstellt_von_id, bewirtschafter_id=lager)
    db.session.add(inv)
    for gruppe in gruppen:
        for a in inventar_artikel(gruppe, lager):
            inv.positionen.append(Inventurposition(
                gruppe=gruppe, artikel_id=a.id, name=a.name, einheit=artikel_einheit(gruppe, a)))
    db.session.flush()
    return inv


def inventur_ergaenzen(inv):
    """Artikel, die nach dem Anlegen erfasst wurden, in eine offene Inventur aufnehmen (Wunsch 25.12.2026).
    Nur in Gruppen, die diese Inventur schon enthält; bestehende Positionen und Zählungen bleiben unberührt."""
    if inv.status != "offen":
        return 0
    vorhanden = {(p.gruppe, p.artikel_id) for p in inv.positionen}
    neu = [(g, a) for g in {g for g, _id in vorhanden} for a in inventar_artikel(g, inv.bewirtschafter_id)
           if (g, a.id) not in vorhanden]
    for g, a in neu:
        inv.positionen.append(Inventurposition(gruppe=g, artikel_id=a.id, name=a.name, einheit=artikel_einheit(g, a)))
    if neu:
        db.session.commit()
    return len(neu)


def inventur_soll(inv, pos):
    """Soll für eine Position: festgeschrieben (abgeschlossen) oder live."""
    if inv.status == "abgeschlossen" and pos.soll_menge is not None:
        return pos.soll_menge
    return soll_bestand(pos.gruppe, pos.artikel_id, bis=inv.stichtag, ohne_inventur_id=inv.id,
                        lager=inv.bewirtschafter_id)


def inventur_abschliessen(inv, mitarbeiter_id=None):
    """Schliesst die Inventur ab. Gibt eine Fehlermeldung zurück oder None.

    Leere Zählfelder sind nur erlaubt, wenn das Soll 0 ist (dann gilt 0 als
    gezählt) — sonst muss gezählt werden, damit keine Bestände verloren gehen.
    """
    if inv.status != "offen":
        return "Diese Inventur ist bereits abgeschlossen."
    fehlend = []
    for pos in inv.positionen:
        soll = soll_bestand(pos.gruppe, pos.artikel_id, bis=inv.stichtag, ohne_inventur_id=inv.id,
                        lager=inv.bewirtschafter_id)
        if pos.gezaehlt_menge is None:
            if abs(soll) > 1e-9:
                fehlend.append(pos.name)
                continue
        pos.soll_menge = soll
    if fehlend:
        db.session.rollback()
        return ("Noch nicht gezählt (Soll-Bestand ist nicht 0): " + ", ".join(fehlend[:10])
                + (f" und {len(fehlend) - 10} weitere" if len(fehlend) > 10 else "")
                + ". Bitte Menge eintragen (auch 0).")
    for pos in inv.positionen:
        ist = pos.gezaehlt_menge if pos.gezaehlt_menge is not None else 0.0
        pos.gezaehlt_menge = ist
        pos.differenz = round(ist - pos.soll_menge, 6)
        db.session.add(Lagerbewegung(
            gruppe=pos.gruppe, artikel_id=pos.artikel_id, datum=inv.stichtag, art="Inventur",
            menge=ist, einheit=pos.einheit, inventur_id=inv.id, mitarbeiter_id=mitarbeiter_id,
            bewirtschafter_id=inv.bewirtschafter_id,
            bemerkung=f"Inventur „{inv.bezeichnung}“"))
    inv.status = "abgeschlossen"
    inv.abgeschlossen_am = datetime.now(timezone.utc)
    return None


def inventur_wieder_oeffnen(inv):
    Lagerbewegung.query.filter_by(inventur_id=inv.id).delete()
    for pos in inv.positionen:
        pos.soll_menge = None
        pos.differenz = None
    inv.status = "offen"
    inv.abgeschlossen_am = None


def differenzliste(inv, gruppe=None):
    zeilen = []
    for pos in inv.positionen:
        if gruppe and pos.gruppe != gruppe:
            continue
        soll = inventur_soll(inv, pos)
        ist = pos.gezaehlt_menge
        diff = pos.differenz if pos.differenz is not None else (None if ist is None else round(ist - soll, 6))
        prozent = None
        if diff is not None and abs(soll) > 1e-9:
            prozent = diff / soll * 100
        zeilen.append({
            "pos": pos, "gruppe": pos.gruppe, "gruppe_name": LAGER_GRUPPEN[pos.gruppe],
            "name": pos.name, "einheit": pos.einheit, "soll": soll, "ist": ist,
            "differenz": diff, "prozent": prozent,
        })
    return zeilen


# ------------------------------------------------------------- Formular-Helfer --

def _zahl(raw, feldname, erlaube_leer=True, erlaube_negativ=False):
    raw = (raw or "").strip().replace(",", ".").replace("'", "")
    if raw == "":
        if erlaube_leer:
            return None
        raise ValueError(f"Bitte „{feldname}“ angeben.")
    try:
        wert = float(raw)
    except ValueError:
        raise ValueError(f"Bitte eine gültige Zahl für „{feldname}“ angeben.")
    if not erlaube_negativ and wert < 0:
        raise ValueError(f"„{feldname}“ darf nicht negativ sein.")
    return wert


def _datum(raw, feldname="Datum"):
    from datum_pruefung import datum_lesen
    return datum_lesen(raw, feldname)


def _optional_id(raw, modell, feldname):
    if not raw:
        return None
    obj = db.session.get(modell, int(raw))
    if obj is None:
        raise ValueError(f"Ungültige Auswahl bei „{feldname}“.")
    return obj.id


def menge_aus_formular(form, flaeche_ha, pro_ha_feld):
    """Gesamtmenge: entweder direkt eingegeben oder (Menge/ha × Fläche)."""
    menge = _zahl(form.get("menge"), "Gesamtmenge")
    pro_ha = _zahl(form.get(pro_ha_feld), "Menge pro ha")
    if menge is None:
        if pro_ha is None or flaeche_ha is None:
            raise ValueError("Bitte entweder die Gesamtmenge oder Menge pro ha und Fläche angeben.")
        menge = round(pro_ha * flaeche_ha, 6)
    if menge <= 0:
        raise ValueError("Die Gesamtmenge muss grösser als 0 sein.")
    return menge, pro_ha


def format_menge(wert):
    if wert is None:
        return "–"
    s = f"{wert:,.3f}".rstrip("0").rstrip(".")
    s = s.replace(",", "'")
    return "0" if s in ("-0", "") else s


# -------------------------------------------------------------------- Routen --

def _zurueck_mobil():
    """Löschen aus der Handy-Eingabe: wieder dorthin zurück."""
    z = request.form.get("zurueck") or ""
    return z if z.startswith("/mobil") else None


def _listen_jahr():
    """Jahresfilter der Listen: ?jahr=alle zeigt alles, sonst das gewählte Bewirtschaftungsjahr."""
    import jahr as jahr_modul
    if request.args.get("jahr") == "alle":
        return None
    return request.args.get("jahr", type=int) or jahr_modul.gewaehltes_jahr()


def register_lager_routes(app):
    app.jinja_env.filters["menge"] = format_menge
    app.jinja_env.globals["LAGER_GRUPPEN"] = LAGER_GRUPPEN
    app.jinja_env.globals["lager_liste"] = lager_liste
    app.jinja_env.globals["lager_name"] = lambda lager: dict(lager_liste()).get(lager, "Nicht zugeteilt")

    def w_nummer(gruppe, artikel_id):
        """Bewilligungsnummer (W-Nummer) eines Pflanzenschutzmittels, sonst leer (Wunsch 17.12.2026)."""
        a = hole_artikel(gruppe, artikel_id)
        return getattr(a, "zulassungsnummer", None) or ""
    app.jinja_env.globals["w_nummer"] = w_nummer

    def admin_required(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_admin:
                flash("Nur Admins dürfen das.", "error")
                return redirect(url_for("lager_uebersicht"))
            return view(*args, **kwargs)
        return wrapped

    def lager_zusatz(b):
        """« (Lager Name)» für die Meldung nach dem Speichern, wenn es mehrere Lager gibt."""
        lager = dict(lager_liste())
        return f" (Lager {lager[b.bewirtschafter_id]})" if len(lager) > 1 else ""

    def auswahl_kontext():
        # Alle Parzellen-Versionen (auch historische): das Formular blendet
        # per JavaScript nur die am gewählten Datum gültigen ein, der Server
        # prüft beim Speichern nochmals (parzelle_und_kultur_aus_formular).
        return {
            "parzellen": parzellen_modul.sortiert(Parzelle.query.all()),
            "kulturen": Kultur.query.order_by(Kultur.name).all(),
            "personen": Mitarbeiter.query.order_by(Mitarbeiter.vorname).all(),
        }

    def parzelle_und_kultur_aus_formular(f, datum):
        """Parzelle (am Datum gültig), Fläche-Vorgabe, Kultur und Sorte prüfen."""
        parzelle_id = _optional_id(f.get("parzelle_id"), Parzelle, "Parzelle")
        if parzelle_id:
            fehler = parzellen_modul.pruefe_parzelle_am(db.session.get(Parzelle, parzelle_id), datum)
            if fehler:
                raise ValueError(fehler)
        kultur_id = _optional_id(f.get("kultur_id"), Kultur, "Kultur")
        sorte_id = _optional_id(f.get("sorte_id"), Sorte, "Sorte")
        if sorte_id:
            sorte = db.session.get(Sorte, sorte_id)
            if kultur_id is None:
                kultur_id = sorte.kultur_id
            elif sorte.kultur_id != kultur_id:
                raise ValueError(f"Die Sorte „{sorte.name}“ gehört nicht zur gewählten Kultur.")
        return parzelle_id, kultur_id, sorte_id

    # -- Bestandsübersicht ---------------------------------------------------
    @app.route("/lager")
    @login_required
    def lager_uebersicht():
        verbrauch_zuordnen()
        lager = gewaehltes_lager()
        gruppe = request.args.get("gruppe") or ""
        zeilen = []
        for g in LAGER_GRUPPEN:
            if gruppe and g != gruppe:
                continue
            bestaende = aktuelle_bestaende(g, lager)
            for a in inventar_artikel(g, lager):
                zeilen.append({
                    "gruppe": g, "artikel": a, "einheit": artikel_einheit(g, a),
                    "bestand": bestaende.get(a.id, 0.0),
                    "letzte_inventur": letzte_inventur_datum(g, a.id, lager),
                })
        nur_mit_bestand = request.args.get("nur_bestand") == "1"
        if nur_mit_bestand:
            zeilen = [z for z in zeilen if abs(z["bestand"]) > 1e-9]
        inventuren = (Inventur.query.filter_by(bewirtschafter_id=lager)
                      .order_by(Inventur.stichtag.desc(), Inventur.id.desc()).limit(5).all())
        return render_template("lager_uebersicht.html", zeilen=zeilen, gruppe=gruppe, lager=lager,
                               nur_mit_bestand=nur_mit_bestand, inventuren=inventuren)

    @app.route("/lager/<gruppe>/<int:artikel_id>")
    @login_required
    def lager_verlauf(gruppe, artikel_id):
        artikel = hole_artikel(gruppe, artikel_id) or abort(404)
        verbrauch_zuordnen()
        lager = gewaehltes_lager()
        bewegungen = (Lagerbewegung.query.filter_by(gruppe=gruppe, artikel_id=artikel_id, bewirtschafter_id=lager)
                      .order_by(Lagerbewegung.datum, Lagerbewegung.id).all())
        # Laufender Bestand (Inventur setzt neu; Bewegungen am Inventur-Stichtag
        # sind in der Zählung schon enthalten — daher Sortierung: Inventur zuletzt am Tag)
        bewegungen.sort(key=lambda b: (b.datum, 1 if b.art == "Inventur" else 0, b.id))
        laufend, zeilen = 0.0, []
        for b in bewegungen:
            laufend = b.menge if b.art == "Inventur" else laufend + b.wirkung
            zeilen.append((b, round(laufend, 6)))
        zeilen.reverse()
        return render_template("lager_verlauf.html", gruppe=gruppe, artikel=artikel, lager=lager,
                               je_lager={i: soll_bestand(gruppe, artikel_id, lager=i) for i, _name in lager_liste()},
                               einheit=artikel_einheit(gruppe, artikel), zeilen=zeilen,
                               bestand=soll_bestand(gruppe, artikel_id, lager=lager))

    # -- Zugang / Korrektur buchen -------------------------------------------
    def buchung_formular(bewegung=None):
        werte = dict(request.form) if request.method == "POST" else {}
        if bewegung is not None and request.method != "POST":
            werte = {"gruppe": bewegung.gruppe, "artikel": f"{bewegung.gruppe}:{bewegung.artikel_id}",
                     "lager": bewegung.bewirtschafter_id or 0, "art": bewegung.art, "datum": bewegung.datum.isoformat(),
                     "menge": format_menge(bewegung.menge).replace("'", ""),
                     "beleg": bewegung.beleg or "", "bemerkung": bewegung.bemerkung or ""}
        elif request.method != "POST":
            g, aid = request.args.get("gruppe"), request.args.get("artikel_id")
            werte = {"datum": date.today().isoformat(), "lager": gewaehltes_lager() or 0, "art": request.args.get("art", "Zugang"),
                     "artikel": f"{g}:{aid}" if g and aid else ""}
        artikel_liste = [(g, a, artikel_einheit(g, a)) for g in LAGER_GRUPPEN for a in inventar_artikel(g)]
        if bewegung is not None and not any(g == bewegung.gruppe and a.id == bewegung.artikel_id
                                            for g, a, _e in artikel_liste):
            a = hole_artikel(bewegung.gruppe, bewegung.artikel_id)   # z. B. inzwischen inaktiv
            if a is not None:
                artikel_liste.append((bewegung.gruppe, a, artikel_einheit(bewegung.gruppe, a)))
        return werte, artikel_liste

    def lager_aus_formular():
        """Gewähltes Lager; ohne Angabe (Formular vor dem Update geöffnet) das zuletzt gewählte."""
        raw = request.form.get("lager")
        if raw is None:
            return gewaehltes_lager()
        if not raw.isdigit() or (int(raw) or None) not in [i for i, _name in lager_liste()]:
            raise ValueError("Bitte den Bewirtschafter wählen, dem das Lager gehört.")
        session["lager"] = int(raw)
        return int(raw) or None

    def buchung_aus_formular():
        art = request.form.get("art", "Zugang")
        if art not in ("Zugang", "Korrektur"):
            raise ValueError("Ungültige Buchungsart.")
        try:
            gruppe, aid = request.form.get("artikel", "").split(":")
            artikel = hole_artikel(gruppe, int(aid))
        except (ValueError, TypeError):
            artikel = None
        if artikel is None:
            raise ValueError("Bitte ein Mittel auswählen.")
        menge = _zahl(request.form.get("menge"), "Menge", erlaube_leer=False,
                      erlaube_negativ=(art == "Korrektur"))
        if art == "Zugang" and menge <= 0:
            raise ValueError("Die Menge muss grösser als 0 sein.")
        if menge == 0:
            raise ValueError("Eine Korrektur von 0 ändert nichts.")
        return {
            "gruppe": gruppe, "artikel_id": artikel.id, "art": art, "bewirtschafter_id": lager_aus_formular(),
            "datum": _datum(request.form.get("datum")), "menge": menge,
            "einheit": artikel_einheit(gruppe, artikel),
            "beleg": request.form.get("beleg", "").strip() or None,
            "bemerkung": request.form.get("bemerkung", "").strip() or None,
        }

    @app.route("/lager/buchung/neu", methods=["GET", "POST"])
    @login_required
    def lager_buchung_neu():
        werte, artikel_liste = buchung_formular()
        if request.method == "POST":
            try:
                daten = buchung_aus_formular()
            except ValueError as e:
                flash(str(e), "error")
                return render_template("lager_buchung_form.html", modus="neu", werte=werte, artikel_liste=artikel_liste)
            b = Lagerbewegung(mitarbeiter_id=current_user.id, **daten)
            db.session.add(b)
            db.session.commit()
            flash(f"{b.art} gebucht: {format_menge(b.menge)} {b.einheit}.", "success")
            if request.form.get("weiter") == "1":
                return redirect(url_for("lager_buchung_neu", art=b.art))
            return redirect(url_for("lager_verlauf", gruppe=b.gruppe, artikel_id=b.artikel_id))
        return render_template("lager_buchung_form.html", modus="neu", werte=werte, artikel_liste=artikel_liste)

    @app.route("/lager/buchung/<int:bid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def lager_buchung_bearbeiten(bid):
        b = db.session.get(Lagerbewegung, bid) or abort(404)
        if b.automatisch or b.art not in ("Zugang", "Korrektur"):
            flash("Automatische Buchungen (Verbrauch, Inventur) werden über die Behandlung, Düngung bzw. Inventur geändert.", "error")
            return redirect(url_for("lager_verlauf", gruppe=b.gruppe, artikel_id=b.artikel_id))
        werte, artikel_liste = buchung_formular(b)
        if request.method == "POST":
            try:
                daten = buchung_aus_formular()
            except ValueError as e:
                flash(str(e), "error")
                return render_template("lager_buchung_form.html", modus="bearbeiten", werte=werte,
                                       artikel_liste=artikel_liste, bewegung=b)
            for k, v in daten.items():
                setattr(b, k, v)
            db.session.commit()
            flash("Buchung wurde aktualisiert.", "success")
            return redirect(url_for("lager_verlauf", gruppe=b.gruppe, artikel_id=b.artikel_id))
        return render_template("lager_buchung_form.html", modus="bearbeiten", werte=werte,
                               artikel_liste=artikel_liste, bewegung=b)

    @app.route("/lager/buchung/<int:bid>/loeschen", methods=["POST"])
    @login_required
    def lager_buchung_loeschen(bid):
        b = db.session.get(Lagerbewegung, bid) or abort(404)
        ziel = url_for("lager_verlauf", gruppe=b.gruppe, artikel_id=b.artikel_id)
        if b.automatisch:
            flash("Automatische Buchungen können hier nicht gelöscht werden.", "error")
            return redirect(ziel)
        db.session.delete(b)
        db.session.commit()
        flash("Buchung wurde gelöscht.", "success")
        return redirect(ziel)

    # -- Pflanzenschutz-Behandlungen -----------------------------------------
    def behandlung_aus_formular(f=None):
        f = request.form if f is None else f
        psm_id = _optional_id(f.get("psm_id"), Pflanzenschutzmittel, "Pflanzenschutzmittel")
        if psm_id is None:
            raise ValueError("Bitte ein Pflanzenschutzmittel auswählen.")
        datum = _datum(f.get("datum"))
        parzelle_id, kultur_id, sorte_id = parzelle_und_kultur_aus_formular(f, datum)
        flaeche = _zahl(f.get("flaeche_ha"), "Fläche")
        if flaeche is None and parzelle_id:
            flaeche = db.session.get(Parzelle, parzelle_id).flaeche_ha
        menge, pro_ha = menge_aus_formular(f, flaeche, "dosis_pro_ha")
        return {
            "datum": datum, "psm_id": psm_id, "parzelle_id": parzelle_id,
            "kultur_id": kultur_id, "sorte_id": sorte_id,
            "flaeche_ha": flaeche, "dosis_pro_ha": pro_ha, "menge": menge,
            "mitarbeiter_id": _optional_id(f.get("mitarbeiter_id"), Mitarbeiter, "Ausgeführt von") or current_user.id,
            "bemerkung": f.get("bemerkung", "").strip() or None,
        }

    app.extensions["lager_formulare"] = {"behandlung": behandlung_aus_formular}

    def behandlung_render(modus, werte, behandlung=None):
        from arbeitsvorgaenge import _eigene_zuerst
        # inaktive Mittel nur zeigen, wenn die bearbeitete Behandlung sie schon verwendet
        mittel = [m for m in _eigene_zuerst(Pflanzenschutzmittel, PsmBehandlung, "psm_id")
                  if m.aktiv or str(m.id) == str(werte.get("psm_id") or "")]
        return render_template("behandlung_form.html", modus=modus, werte=werte, behandlung=behandlung,
                               mittel=mittel, **auswahl_kontext())

    @app.route("/behandlungen")
    @login_required
    def behandlung_liste():
        jahr = _listen_jahr()
        q = PsmBehandlung.query
        if jahr:
            q = q.filter(PsmBehandlung.datum >= date(jahr, 1, 1), PsmBehandlung.datum <= date(jahr, 12, 31))
        alle = q.order_by(PsmBehandlung.datum.desc(), PsmBehandlung.id.desc()).all()
        from eintrag_tabellen import tankmischungen
        return render_template("behandlung_liste.html", behandlungen=alle, listen_jahr=jahr,
                               gruppen=tankmischungen(alle, neueste_zuerst=True))

    @app.route("/behandlungen/neu", methods=["GET", "POST"])
    @login_required
    def behandlung_neu():
        if request.method == "POST":
            try:
                daten = behandlung_aus_formular()
            except ValueError as e:
                flash(str(e), "error")
                return behandlung_render("neu", dict(request.form))
            bh = PsmBehandlung(**daten)
            db.session.add(bh)
            db.session.flush()
            gebucht = sync_verbrauch_behandlung(bh)
            db.session.commit()
            flash(f"Behandlung gespeichert, Verbrauch {format_menge(bh.menge)} {artikel_einheit('psm', bh.psm)} "
                  f"„{bh.psm.name}“ automatisch gebucht{lager_zusatz(gebucht)}.", "success")
            return redirect(url_for("behandlung_liste"))
        werte = {"datum": date.today().isoformat(), "mitarbeiter_id": current_user.id, "psm_id": request.args.get("psm_id", "")}
        # Vorbelegung, z. B. aus einem offenen Handy-Eintrag (Übersicht)
        for k in ("datum", "parzelle_id", "kultur_id", "flaeche_ha", "dosis_pro_ha", "bemerkung"):
            if request.args.get(k):
                werte[k] = request.args.get(k)
        return behandlung_render("neu", werte)

    @app.route("/behandlungen/<int:bid>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def behandlung_bearbeiten(bid):
        bh = db.session.get(PsmBehandlung, bid) or abort(404)
        if request.method == "POST":
            try:
                daten = behandlung_aus_formular()
            except ValueError as e:
                flash(str(e), "error")
                return behandlung_render("bearbeiten", dict(request.form), bh)
            if not request.form.get("mitarbeiter_id"):   # nicht gewählt: Person des Eintrags bleibt
                daten["mitarbeiter_id"] = bh.mitarbeiter_id
            for k, v in daten.items():
                setattr(bh, k, v)
            db.session.flush()
            db.session.refresh(bh)
            sync_verbrauch_behandlung(bh)
            db.session.commit()
            flash("Behandlung aktualisiert" + (" (historischer Eintrag, ohne Lagerbuchung)." if bh.ohne_lager else ", Lagerverbrauch angepasst."), "success")
            return redirect(url_for("behandlung_liste"))
        werte = {"datum": bh.datum.isoformat(), "mitarbeiter_id": bh.mitarbeiter_id or "", "psm_id": bh.psm_id, "parzelle_id": bh.parzelle_id or "",
                 "kultur_id": bh.kultur_id or "", "sorte_id": bh.sorte_id or "", "flaeche_ha": bh.flaeche_ha if bh.flaeche_ha is not None else "",
                 "dosis_pro_ha": bh.dosis_pro_ha if bh.dosis_pro_ha is not None else "",
                 "menge": bh.menge, "bemerkung": bh.bemerkung or ""}
        return behandlung_render("bearbeiten", werte, bh)

    @app.route("/behandlungen/<int:bid>/loeschen", methods=["POST"])
    @login_required
    def behandlung_loeschen(bid):
        bh = db.session.get(PsmBehandlung, bid) or abort(404)
        loesche_verbrauch(behandlung_id=bh.id)
        db.session.delete(bh)
        db.session.commit()
        flash("Behandlung gelöscht, Lagerverbrauch zurückgebucht.", "success")
        return redirect(_zurueck_mobil() or url_for("behandlung_liste"))

    # -- Düngungen -------------------------------------------------------------
    def duengung_aus_formular(f=None):
        f = request.form if f is None else f
        dm_id = _optional_id(f.get("duengemittel_id"), Duengemittel, "Düngemittel")
        if dm_id is None:
            raise ValueError("Bitte ein Düngemittel auswählen.")
        datum = _datum(f.get("datum"))
        parzelle_id, kultur_id, sorte_id = parzelle_und_kultur_aus_formular(f, datum)
        flaeche = _zahl(f.get("flaeche_ha"), "Fläche")
        if flaeche is None and parzelle_id:
            flaeche = db.session.get(Parzelle, parzelle_id).flaeche_ha
        menge, pro_ha = menge_aus_formular(f, flaeche, "menge_pro_ha")
        return {
            "datum": datum, "duengemittel_id": dm_id, "parzelle_id": parzelle_id,
            "kultur_id": kultur_id, "sorte_id": sorte_id,
            "flaeche_ha": flaeche, "menge_pro_ha": pro_ha, "menge": menge,
            "mitarbeiter_id": _optional_id(f.get("mitarbeiter_id"), Mitarbeiter, "Ausgeführt von") or current_user.id,
            "bemerkung": f.get("bemerkung", "").strip() or None,
        }

    app.extensions["lager_formulare"]["duengung"] = duengung_aus_formular

    def duengung_render(modus, werte, duengung=None):
        from arbeitsvorgaenge import _eigene_zuerst
        # inaktive Dünger nur zeigen, wenn die bearbeitete Düngung sie schon verwendet
        mittel = [m for m in _eigene_zuerst(Duengemittel, Duengung, "duengemittel_id")
                  if m.aktiv or str(m.id) == str(werte.get("duengemittel_id") or "")]
        return render_template("duengung_form.html", modus=modus, werte=werte, duengung=duengung,
                               mittel=mittel, **auswahl_kontext())

    @app.route("/duengungen")
    @login_required
    def duengung_liste():
        jahr = _listen_jahr()
        q = Duengung.query
        if jahr:
            q = q.filter(Duengung.datum >= date(jahr, 1, 1), Duengung.datum <= date(jahr, 12, 31))
        alle = q.order_by(Duengung.datum.desc(), Duengung.id.desc()).all()
        return render_template("duengung_liste.html", duengungen=alle, listen_jahr=jahr)

    @app.route("/duengungen/neu", methods=["GET", "POST"])
    @login_required
    def duengung_neu():
        if request.method == "POST":
            try:
                daten = duengung_aus_formular()
            except ValueError as e:
                flash(str(e), "error")
                return duengung_render("neu", dict(request.form))
            dg = Duengung(**daten)
            db.session.add(dg)
            db.session.flush()
            gebucht = sync_verbrauch_duengung(dg)
            db.session.commit()
            einheit = artikel_einheit("duenger", dg.duengemittel)
            if gebucht:
                flash(f"Düngung gespeichert, Verbrauch {format_menge(dg.menge)} {einheit} automatisch gebucht{lager_zusatz(gebucht)}.", "success")
            else:
                flash("Düngung gespeichert (Dünger wird nicht inventarisiert — kein Lagerverbrauch gebucht).", "success")
            return redirect(url_for("duengung_liste"))
        werte = {"datum": date.today().isoformat(), "mitarbeiter_id": current_user.id, "duengemittel_id": request.args.get("duengemittel_id", "")}
        # Vorbelegung, z. B. aus einem offenen Handy-Eintrag (Übersicht)
        for k in ("datum", "parzelle_id", "kultur_id", "flaeche_ha", "menge_pro_ha", "bemerkung"):
            if request.args.get(k):
                werte[k] = request.args.get(k)
        return duengung_render("neu", werte)

    @app.route("/duengungen/<int:did>/bearbeiten", methods=["GET", "POST"])
    @login_required
    def duengung_bearbeiten(did):
        dg = db.session.get(Duengung, did) or abort(404)
        if request.method == "POST":
            try:
                daten = duengung_aus_formular()
            except ValueError as e:
                flash(str(e), "error")
                return duengung_render("bearbeiten", dict(request.form), dg)
            if not request.form.get("mitarbeiter_id"):   # nicht gewählt: Person des Eintrags bleibt
                daten["mitarbeiter_id"] = dg.mitarbeiter_id
            for k, v in daten.items():
                setattr(dg, k, v)
            db.session.flush()
            db.session.refresh(dg)
            sync_verbrauch_duengung(dg)
            db.session.commit()
            flash("Düngung aktualisiert" + (" (historischer Eintrag, ohne Lagerbuchung)." if dg.ohne_lager else ", Lagerverbrauch angepasst."), "success")
            return redirect(url_for("duengung_liste"))
        werte = {"datum": dg.datum.isoformat(), "mitarbeiter_id": dg.mitarbeiter_id or "", "duengemittel_id": dg.duengemittel_id,
                 "parzelle_id": dg.parzelle_id or "", "kultur_id": dg.kultur_id or "", "sorte_id": dg.sorte_id or "",
                 "flaeche_ha": dg.flaeche_ha if dg.flaeche_ha is not None else "",
                 "menge_pro_ha": dg.menge_pro_ha if dg.menge_pro_ha is not None else "",
                 "menge": dg.menge, "bemerkung": dg.bemerkung or ""}
        return duengung_render("bearbeiten", werte, dg)

    @app.route("/duengungen/<int:did>/loeschen", methods=["POST"])
    @login_required
    def duengung_loeschen(did):
        dg = db.session.get(Duengung, did) or abort(404)
        loesche_verbrauch(duengung_id=dg.id)
        db.session.delete(dg)
        db.session.commit()
        flash("Düngung gelöscht, Lagerverbrauch zurückgebucht.", "success")
        return redirect(_zurueck_mobil() or url_for("duengung_liste"))

    # -- Inventuren ------------------------------------------------------------
    @app.route("/inventuren")
    @login_required
    def inventur_liste():
        alle = Inventur.query.order_by(Inventur.stichtag.desc(), Inventur.bewirtschafter_id, Inventur.id.desc()).all()
        return render_template("inventur_liste.html", inventuren=alle)

    @app.route("/inventuren/neu", methods=["GET", "POST"])
    @login_required
    def inventur_neu():
        heute = date.today()
        if request.method == "POST":
            try:
                stichtag = _datum(request.form.get("stichtag"), "Stichtag")
                lager = lager_aus_formular()
            except ValueError as e:
                flash(str(e), "error")
                return render_template("inventur_neu.html", werte=dict(request.form))
            gruppen = [g for g in LAGER_GRUPPEN if request.form.get(f"gruppe_{g}") == "on"]
            if not gruppen:
                flash("Bitte mindestens eine Gruppe (Pflanzenschutzmittel/Düngemittel) wählen.", "error")
                return render_template("inventur_neu.html", werte=dict(request.form))
            offen = Inventur.query.filter_by(status="offen", bewirtschafter_id=lager).first()
            if offen:
                flash(f"In diesem Lager ist noch eine Inventur offen („{offen.bezeichnung}“). Bitte zuerst abschliessen oder löschen.", "error")
                return redirect(url_for("inventur_detail", iid=offen.id))
            bezeichnung = request.form.get("bezeichnung", "").strip() or f"Inventur {stichtag.year}"
            inv = inventur_anlegen(bezeichnung, stichtag, gruppen, current_user.id, lager)
            db.session.commit()
            flash(f"Inventur „{inv.bezeichnung}“ angelegt ({len(inv.positionen)} Positionen). Jetzt zählen und Mengen eintragen.", "success")
            return redirect(url_for("inventur_detail", iid=inv.id))
        return render_template("inventur_neu.html", werte={
            "lager": gewaehltes_lager() or 0,
            "stichtag": date(heute.year, 12, 31).isoformat() if heute.month == 12 else heute.isoformat(),
            "bezeichnung": f"Inventur {heute.year}", "gruppe_psm": "on", "gruppe_duenger": "on"})

    @app.route("/inventuren/<int:iid>", methods=["GET", "POST"])
    @login_required
    def inventur_detail(iid):
        inv = db.session.get(Inventur, iid) or abort(404)
        verbrauch_zuordnen()
        inventur_ergaenzen(inv)
        gruppe = request.args.get("gruppe") or ""
        if request.method == "POST":
            if inv.status != "offen":
                flash("Abgeschlossene Inventuren können nicht mehr geändert werden (Admin: wieder öffnen).", "error")
                return redirect(url_for("inventur_detail", iid=iid))
            fehler = []
            for pos in inv.positionen:
                key = f"gezaehlt_{pos.id}"
                if key not in request.form:
                    continue
                try:
                    pos.gezaehlt_menge = _zahl(request.form.get(key), pos.name)
                except ValueError as e:
                    fehler.append(str(e))
            if fehler:
                db.session.rollback()
                flash(" ".join(fehler[:5]), "error")
                return redirect(url_for("inventur_detail", iid=iid, gruppe=gruppe))
            if request.form.get("aktion") == "abschliessen":
                fehlermeldung = inventur_abschliessen(inv, current_user.id)
                if fehlermeldung:
                    # Zählungen trotzdem speichern
                    for pos in inv.positionen:
                        key = f"gezaehlt_{pos.id}"
                        if key in request.form:
                            pos.gezaehlt_menge = _zahl(request.form.get(key), pos.name)
                    db.session.commit()
                    flash(fehlermeldung, "error")
                    return redirect(url_for("inventur_detail", iid=iid, gruppe=gruppe))
                db.session.commit()
                flash("Inventur abgeschlossen. Die gezählten Mengen sind jetzt der neue Anfangsbestand.", "success")
                return redirect(url_for("inventur_differenzen", iid=iid))
            db.session.commit()
            flash("Zählung gespeichert.", "success")
            return redirect(url_for("inventur_detail", iid=iid, gruppe=gruppe))
        zeilen = differenzliste(inv, gruppe or None)
        gezaehlt = sum(1 for z in zeilen if z["ist"] is not None)
        return render_template("inventur_detail.html", inv=inv, zeilen=zeilen, gruppe=gruppe, gezaehlt=gezaehlt)

    @app.route("/inventuren/<int:iid>/differenzen")
    @login_required
    def inventur_differenzen(iid):
        inv = db.session.get(Inventur, iid) or abort(404)
        verbrauch_zuordnen()
        inventur_ergaenzen(inv)
        gruppe = request.args.get("gruppe") or ""
        nur_diff = request.args.get("nur_diff") == "1"
        zeilen = differenzliste(inv, gruppe or None)
        if nur_diff:
            zeilen = [z for z in zeilen if z["differenz"] is not None and abs(z["differenz"]) > 1e-9]
        return render_template("inventur_differenzen.html", inv=inv, zeilen=zeilen, gruppe=gruppe, nur_diff=nur_diff)

    @app.route("/inventuren/<int:iid>/differenzen.csv")
    @login_required
    def inventur_differenzen_csv(iid):
        inv = db.session.get(Inventur, iid) or abort(404)
        verbrauch_zuordnen()
        gruppe = request.args.get("gruppe") or None
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(["Inventur", "Bewirtschafter", "Stichtag", "Gruppe", "Mittel", "Einheit", "Soll", "Ist (gezählt)",
                    "Differenz", "Differenz %"])

        def zahl(x):
            return "" if x is None else f"{x:.3f}".replace(".", ",")
        for z in differenzliste(inv, gruppe):
            w.writerow([inv.bezeichnung, inv.bewirtschafter.name if inv.bewirtschafter else "", inv.stichtag.strftime("%d.%m.%Y"), z["gruppe_name"], z["name"],
                        z["einheit"], zahl(z["soll"]), zahl(z["ist"]), zahl(z["differenz"]),
                        "" if z["prozent"] is None else f"{z['prozent']:.1f}".replace(".", ",")])
        dateiname = f"inventur_{inv.stichtag.isoformat()}_lager{inv.bewirtschafter_id or 0}_differenzen.csv"
        # BOM, damit Excel die Umlaute korrekt anzeigt
        return Response("﻿" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{dateiname}"'})

    @app.route("/inventuren/<int:iid>/wieder-oeffnen", methods=["POST"])
    @admin_required
    def inventur_wieder_oeffnen_route(iid):
        inv = db.session.get(Inventur, iid) or abort(404)
        if inv.status == "abgeschlossen":
            inventur_wieder_oeffnen(inv)
            db.session.commit()
            flash("Inventur wieder geöffnet. Die Inventur-Buchungen wurden zurückgenommen.", "success")
        return redirect(url_for("inventur_detail", iid=iid))

    @app.route("/inventuren/<int:iid>/loeschen", methods=["POST"])
    @admin_required
    def inventur_loeschen(iid):
        inv = db.session.get(Inventur, iid) or abort(404)
        if inv.status != "offen":
            flash("Nur offene Inventuren können gelöscht werden (zuerst wieder öffnen).", "error")
            return redirect(url_for("inventur_detail", iid=iid))
        db.session.delete(inv)
        db.session.commit()
        flash("Inventur gelöscht.", "success")
        return redirect(url_for("inventur_liste"))
