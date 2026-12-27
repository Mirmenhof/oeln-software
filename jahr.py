"""Bewirtschaftungsjahr: globale Jahresauswahl (oben in der Navigation, in der Session).

Parzellenliste, Karte, Parzellenseite und die Listen mit Datum zeigen standardmässig
den Stand im gewählten Jahr:
* Stichtag = heute (laufendes Jahr) bzw. 31.12. des Jahres (Vorjahre) bzw. 1.1. (Folgejahr).
* Kultur des Jahres nach der Erntejahr-Regel (arbeitsvorgaenge.kultur_im_jahr).
"""
from datetime import date, timedelta
from urllib.parse import urlparse

from flask import session, request, redirect, url_for

from extensions import db


def gewaehltes_jahr():
    try:
        return int(session.get("jahr") or date.today().year)
    except (TypeError, ValueError):
        return date.today().year


def stichtag(jahr=None):
    """Tag, an dem die Parzellen-Versionen des Jahres angezeigt werden."""
    jahr = jahr or gewaehltes_jahr()
    heute = date.today()
    if jahr == heute.year:
        return heute
    return date(jahr, 12, 31) if jahr < heute.year else date(jahr, 1, 1)


def jahre():
    """Auswählbare Jahre: vom frühesten Datum in der Datenbank bis nächstes Jahr."""
    from models import Arbeitsvorgang, Duengung, PsmBehandlung, Bodenprobe, Parzelle
    frueheste = [date.today().year]
    for spalte in (Arbeitsvorgang.datum, Duengung.datum, PsmBehandlung.datum, Bodenprobe.datum, Parzelle.gueltig_von):
        d = db.session.query(db.func.min(spalte)).scalar()
        if d:
            frueheste.append(d.year if hasattr(d, "year") else int(str(d)[:4]))
    # Ende: nächstes Jahr – oder, sobald für ein späteres Jahr schon geplant/eingeteilt/bestimmt
    # wurde, ein Jahr darüber hinaus (Wunsch 13.12.2026: weiteres Jahr freigeben). Höchstens +5.
    from models import KulturPlan, ParzellenKulturJahr, ParzellenEinteilungJahr
    spaeteste = [date.today().year]
    for spalte in (Arbeitsvorgang.datum, Duengung.datum, PsmBehandlung.datum, KulturPlan.saat, KulturPlan.ernte,
                   ParzellenKulturJahr.jahr, ParzellenEinteilungJahr.jahr):
        d = db.session.query(db.func.max(spalte)).scalar()
        if d:
            spaeteste.append(d if isinstance(d, int) else (d.year if hasattr(d, "year") else int(str(d)[:4])))
    ende = min(max(spaeteste) + 1, date.today().year + 5)
    gewaehlt = gewaehltes_jahr() if request else date.today().year
    return list(range(min(frueheste), max(ende, date.today().year + 1, min(gewaehlt, date.today().year + 5)) + 1))


# ------------------------------------------------------------ Kennzahlen ----

def _naehrstoff_kg(d, feld):
    """kg Nährstoff einer Düngung aus Lagermenge und Gehalt (None = nicht berechenbar)."""
    dm = d.duengemittel
    gehalt = getattr(dm, feld, 0) or 0
    if not gehalt:
        return 0.0
    # Ohne Lagereinheit gilt kg (wie in den Formularen) – sonst fehlten z. B. viele LANDOR-Dünger in der Bilanz
    le = (dm.lagereinheit or "kg").lower().replace("³", "3")
    ein = (dm.einheit or "").lower().replace("³", "3")
    menge = d.menge or 0
    if ein == "%":
        kg = {"kg": menge, "t": menge * 1000, "dt": menge * 100}.get(le)
        return None if kg is None else kg * gehalt / 100
    if ein == "kg/t":
        t = {"t": menge, "kg": menge / 1000, "dt": menge / 10, "m3": menge}.get(le)
        return None if t is None else t * gehalt
    if ein == "kg/m3":
        m3 = {"m3": menge, "l": menge / 1000}.get(le)
        return None if m3 is None else m3 * gehalt
    return None


VORBEREITUNG_TAGE = 60


def _kulturbeginn(p, jahr):
    """Beginn des Kulturjahrs der Hauptkultur(en) mit Aussaat, deren Ernte ins Jahr fällt.
    None = keine solche Kultur (dann Kalenderjahr).
    * Grundsätzlich 1.1., bei Saat im Vorjahr (Winterkultur) die Saat.
    * Wurde die Kultur des Vorjahrs im Vorjahr geerntet, beginnt es schon am Tag nach dieser Ernte
      (Arbeiten nach der Ernte gehören zur Folgekultur, z. B. Zuckerrübe 23.12.2025 → Weizen ab 24.12.).
    * Hat das Vorjahr eine Kultur ohne Ernte (z. B. von Hand bestimmt) oder dauert sie über die Saat
      hinaus (mehrjährige Wiese), bleibt es beim 1.1. bzw. der Saat."""
    from arbeitsvorgaenge import kultur_im_jahr
    haupt = [x for x in kultur_im_jahr(p, jahr) if not x["zwischen"] and x.get("von") and not x.get("ohne_aussaat")]
    if not haupt:
        return None
    saat = min(x["von"] for x in haupt)
    beginn = min(saat, date(jahr, 1, 1))
    vor = [x for x in kultur_im_jahr(p, jahr - 1) if not x["zwischen"]]
    if not vor and not kultur_text(p, jahr - 1)["haupt"]:
        # Vorjahr ohne Hauptkultur (z. B. 07-00 2025): die Vorbereitung vor der Saat (Mist,
        # Bodenbearbeitung) gehört zur neuen Kultur – bis 60 Tage vor der Saat, nicht vor der letzten Ernte
        from arbeitsvorgaenge import kultur_perioden
        ernten = [x["bis"] for x in kultur_perioden(p) if not x["zwischen"] and x["bis"] and x["bis"] < saat]
        grenzen = [saat - timedelta(days=VORBEREITUNG_TAGE), date(jahr - 1, 1, 1)]
        if ernten:
            grenzen.append(max(ernten) + timedelta(days=1))
        return min(saat, max(grenzen))
    offen = any(x["bis"] is None for x in vor) or (not vor and kultur_text(p, jahr - 1)["haupt"]
                                                    and not kultur_text(p, jahr - 1).get("geplant"))
    ernten = [x["bis"] for x in vor if x["bis"]]
    if ernten and not offen:
        ernte = max(ernten)
        if ernte < saat and ernte.year == jahr - 1:
            beginn = min(beginn, ernte + timedelta(days=1))
    return beginn


def kulturjahr_zeitraum(p, jahr):
    """(von, bis) der Einträge, die zur Kultur des Jahres gehören (Parzellenblatt, Düngebilanz).
    Wunsch (13.12.2026): pro Kultur statt Kalenderjahr – z. B. Winterweizen 2026 ab der Ernte
    der Vorkultur 23.12.2025 (Saat 24.12.2025) bis vor den Beginn der nächsten Kultur.
    Dauerkulturen und Jahre ohne gesäte Hauptkultur: Kalenderjahr. Lückenlos und ohne Überschneidung:
    das Ende ist der Tag vor dem Beginn des nächsten Kulturjahrs."""
    if ist_dauerkultur(p):
        return date(jahr, 1, 1), date(jahr, 12, 31)
    von = _kulturbeginn(p, jahr) or date(jahr, 1, 1)
    naechste = _kulturbeginn(p, jahr + 1)
    if naechste is None:
        # Folgekultur nur auf Schlägen (Parzelle ab Herbst geteilt): diese Kultur endet mit ihrer Ernte
        from arbeitsvorgaenge import kultur_im_jahr, kultur_perioden
        haupt = [x for x in kultur_im_jahr(p, jahr) if not x["zwischen"]]
        if haupt and all(x["bis"] for x in haupt) and any(
                x["jahr"] == jahr + 1 and not x["zwischen"] for x in kultur_perioden(p)):
            naechste = max(x["bis"] for x in haupt) + timedelta(days=1)
    bis = (naechste - timedelta(days=1)) if naechste else date(jahr, 12, 31)
    return von, max(bis, von)


def kultur_im_jahr_haupt(p, jahr):
    from arbeitsvorgaenge import kultur_im_jahr
    return [x for x in kultur_im_jahr(p, jahr) if not x["zwischen"]]


def kulturjahr_von_datum(p, tag):
    """Kulturjahr, zu dem ein Eintrag am ``tag`` gehört."""
    for j in (tag.year, tag.year + 1, tag.year - 1):
        von, bis = kulturjahr_zeitraum(p, j)
        if von <= tag <= bis:
            return j
    return tag.year


def jahreskennzahlen(p, jahr):
    """Kennzahlen der Parzelle p (inkl. Vorgänger/Schläge) im Jahr."""
    from arbeitsvorgaenge import alle_eintraege, kultur_im_jahr, verwandte_versionen
    from models import Duengung, PsmBehandlung
    ids = {q.id for q in verwandte_versionen(p)}
    von, bis = date(jahr, 1, 1), date(jahr, 12, 31)
    gueltig = (p.gueltig_von is None or p.gueltig_von <= bis) and (p.gueltig_bis is None or p.gueltig_bis >= von)
    von, bis = kulturjahr_zeitraum(p, jahr)          # Düngungen/Behandlungen pro Kultur
    haupt = kultur_im_jahr(p, jahr)
    zwischen = [x for x in kultur_im_jahr(p, jahr, zwischenkulturen=True) if x["zwischen"]]
    duengungen = Duengung.query.filter(Duengung.parzelle_id.in_(ids), Duengung.datum >= von, Duengung.datum <= bis).all()
    naehr, unbekannt = {"nges": 0.0, "p2o5": 0.0, "k2o": 0.0}, 0
    for d in duengungen:
        for f in naehr:
            kg = _naehrstoff_kg(d, f)
            if kg is None:
                unbekannt += 1
                break
            naehr[f] += kg
    flaeche = p.flaeche_ha or 0
    pro_ha = {f: (v / flaeche if flaeche else None) for f, v in naehr.items()}
    from eintrag_tabellen import anzahl_behandlungen      # Tankmischung = eine Behandlung
    behandlungen = anzahl_behandlungen(PsmBehandlung.query.filter(
        PsmBehandlung.parzelle_id.in_(ids), PsmBehandlung.datum >= von, PsmBehandlung.datum <= bis).all())
    ernten = [e for e in alle_eintraege(["Ernte"], jahr, p)]
    from bodenproben import proben_fuer_parzelle
    probe = next((b for b in proben_fuer_parzelle(p) if b.datum <= bis), None)
    return {"jahr": jahr, "gueltig": gueltig, "haupt": haupt, "zwischen": zwischen,
            "duengungen": len(duengungen), "naehrstoffe_ha": pro_ha, "naehrstoffe_unbekannt": unbekannt,
            "behandlungen": behandlungen, "ernten": ernten, "bodenprobe": probe}


# Nutzungen bzw. Kulturen, die über Jahre gleich bleiben: dort gilt die Kultur der Stammdaten
# (Feld „Kultur“ der Parzelle) in jedem Jahr.
DAUER_NUTZUNGEN = {"Dauergrünland", "Hecken-, Feld- und Ufergehölze", "Dauerkultur", "Weide", "Übrige",
                   "Gemüse", "Ökofläche"}
DAUER_GRUPPEN = {"Obst", "Dauergrünland", "Ökoflächen"}
DAUER_KULTUREN = {"Grünspargel", "Gemüsekulturen in Gewächshäusern mit festem Fundament",
                  "Gemüse geschützt, ohne festes Fundament"}


def ist_dauerkultur(p):
    k = p.aktuelle_kultur
    return k is not None and (p.nutzungsart in DAUER_NUTZUNGEN or k.gruppe in DAUER_GRUPPEN
                              or k.name in DAUER_KULTUREN)


def nicht_bewirtschaftet(p, jahr):
    """Eintrag „nicht bewirtschaftet“ für das Jahr (abgetauscht/abgegeben) oder None."""
    return next((x for x in p.nicht_bewirtschaftet_jahre if x.jahr == jahr), None)


def bewirtschaftet(p, jahr=None):
    """Wird die Parzelle im Jahr selbst bewirtschaftet? (Feld „aktiv“ und kein Jahres-Vermerk)"""
    return bool(p.aktiv) and nicht_bewirtschaftet(p, jahr or gewaehltes_jahr()) is None


def kultur_des_jahres(p, jahr):
    """Gespeicherte Kultur (ParzellenKulturJahr) der Parzelle im Jahr oder None."""
    return next((k for k in p.kultur_jahre if k.jahr == jahr), None)


# ------------------------------------------------ Bewirtschaftung durch Dritte --
# Wunsch (08.12.2026): Auch wenn eine Parzelle in einem Jahr nicht selbst bewirtschaftet wird
# (abgetauscht, abgegeben, inaktiv), soll die Kultur des Jahres erscheinen. Gespeichert wird sie wie
# jede Kultur des Jahres (ParzellenKulturJahr, optional „durch“ = wer bewirtschaftet hat).
# Sie zählt für die Fruchtfolge (Zeitlinie, ⚠ gleiche Kultur), aber NICHT für Flächen,
# ÖLN-Auswertung, Düngebilanz oder Hauptkultur-Flächen (die gehen über kultur_im_jahr und
# bewirtschaftet() und bleiben unverändert).

# Kantonale LNF-Codes → Kultur der App (für Vorschläge aus der Kantonsdeklaration)
LNF_KULTUR = {"0502": "Wintergerste", "0513": "Winterweizen", "0521": "Silomais", "0522": "Zuckerrübe",
              "0524": "Kartoffeln", "0527": "Winterraps", "0545": "Div. Gemüse Kleinflächen",
              "0601": "Kunstwiese intensiv", "0613": "Naturwiese/-weide"}


def fremd_bewirtschaftet(p, jahr):
    """Version gilt im Jahr, wird aber nicht selbst bewirtschaftet (abgetauscht/abgegeben/inaktiv)."""
    return p.gueltig_am(stichtag(jahr)) and not bewirtschaftet(p, jahr)


def fremd_grund(p, jahr):
    nb = nicht_bewirtschaftet(p, jahr)
    return (nb.grund if nb else None) or "nicht selbst bewirtschaftet"


def kultur_vorschlag(p, jahr, perioden=None):
    """(Kultur, Quelle) als Vorschlag für ein nicht selbst bewirtschaftetes Jahr – aus Einträgen des
    Jahres oder der Kantonsdeklaration desselben Jahres – sonst (None, None). Wird nicht gespeichert."""
    from models import KantonFlaeche, Kultur
    if perioden is None:
        from arbeitsvorgaenge import kultur_perioden
        perioden = kultur_perioden(p)
    haupt = [x for x in perioden if x["jahr"] == jahr and not x["zwischen"] and x["rolle"] != "Schlag"
             and x["parzelle"].id == p.id]
    if haupt:
        return haupt[0]["kultur"], f"Einträge {jahr}"
    ks = [k for k in KantonFlaeche.query.filter_by(parzelle_id=p.id, geteilt=False).all()
          if k.datenstand and k.datenstand.year == jahr]
    if ks:
        k = max(ks, key=lambda k: k.flaeche_m2 or 0)
        code = (k.nutzungsart or (k.nutzung or "")[:4]).strip()
        name = LNF_KULTUR.get(code)
        kultur = Kultur.query.filter_by(name=name).first() if name else None
        if kultur is None and k.nutzung:
            kultur = next((x for x in Kultur.query.all() if x.name.lower() in k.nutzung.lower()), None)
        if kultur:
            return kultur, f"Kantonsdeklaration {jahr}: {k.nutzung}"
    return None, None


def fremd_jahre(p):
    """Jahre, in denen die Version gilt, aber nicht selbst bewirtschaftet wird."""
    jahre = {x.jahr for x in p.nicht_bewirtschaftet_jahre} | {k.jahr for k in p.kultur_jahre}
    if not p.aktiv:
        bis = (p.gueltig_bis or date.today()).year
        von = p.gueltig_von.year if p.gueltig_von else bis
        jahre |= set(range(max(von, bis - 10), bis + 1))
    return sorted(j for j in jahre if fremd_bewirtschaftet(p, j))


def fremd_kultur_zeilen(p):
    """Zeilen für die Kulturen-Tabelle (Parzellenseite): Kultur der nicht selbst bewirtschafteten
    Jahre dieser Parzelle, ihrer Vorgänger und Schläge – gespeichert oder als Vorschlag."""
    from arbeitsvorgaenge import verwandte_versionen, kultur_perioden
    zeilen = []
    for q in verwandte_versionen(p):
        jahre = fremd_jahre(q)
        if not jahre:
            continue
        perioden = None
        for j in jahre:
            kj = kultur_des_jahres(q, j)
            if kj:
                kultur, quelle, vorschlag = kj.kultur, kj.quelle or "gespeichert", False
            else:
                if perioden is None:
                    perioden = kultur_perioden(q)
                kultur, quelle = kultur_vorschlag(q, j, perioden)
                vorschlag = True
                if kultur is None:
                    continue
            zeilen.append({"jahr": j, "kultur": kultur, "sorte": None, "von": None, "bis": None,
                           "ende": fremd_grund(q, j), "parzelle": q, "rolle": "", "url": None,
                           "quelle": quelle, "zwischen": False, "fremd": True, "vorschlag": vorschlag,
                           "durch": kj.durch if kj else None})
    return zeilen


def gespeicherte_und_geplante_zeilen(p, vorhanden):
    """Wunsch (13.12.2026): auch von Hand bestimmte Kulturen (z. B. für das kommende Jahr) und
    in der Zeitlinie geplante Kulturen in der Kulturen-Tabelle zeigen – für Jahre, in denen es auf
    dieser Parzelle noch keine Hauptkultur aus Einträgen gibt."""
    from models import KulturPlan
    from arbeitsvorgaenge import verwandte_versionen
    # auch Schläge (z. B. 04-01 von Hand bestimmt, 04-02 abgetauscht) und frühere Versionen
    vorfahren, stapel = set(), list(p.vorgaenger)
    while stapel:
        v = stapel.pop()
        if v.id not in vorfahren:
            vorfahren.add(v.id)
            stapel.extend(v.vorgaenger)

    def rolle(q):
        return "" if q.id == p.id else ("vor Teilung" if q.id in vorfahren else "Schlag")
    belegt = {(x["parzelle"].id, x["jahr"]) for x in vorhanden if not x["zwischen"]}
    zeilen = []
    versionen = verwandte_versionen(p)
    # zuerst die Planung (mit Saat/Ernte) – eine für dasselbe Jahr von Hand bestimmte Kultur zeigt
    # dann keine zweite Zeile (Quelle „geplant“, Wunsch 13.12.2026)
    plaene = KulturPlan.query.filter(KulturPlan.parzelle_id.in_([q.id for q in versionen]),
                                     KulturPlan.erledigt.is_(False)).all()
    for k in sorted(plaene, key=lambda k: k.saat):
        q = k.parzelle
        j = k.ernte.year if k.ernte and not k.zwischen else k.saat.year
        if not k.zwischen and (q.id, j) in belegt:
            continue
        if not k.zwischen:
            belegt.add((q.id, j))
        zeilen.append({"jahr": j, "kultur": k.kultur, "sorte": None, "von": k.saat, "bis": k.ernte,
                       "ende": "geplant" + (f" bis {datum_de(k.ernte)}" if k.ernte else ""), "info": True,
                       "geplant": True, "parzelle": q, "rolle": rolle(q), "url": None,
                       "quelle": "geplant (Zeitlinie)", "zwischen": bool(k.zwischen)})
    for q in versionen:
        for kj in q.kultur_jahre:
            if (q.id, kj.jahr) in belegt or not bewirtschaftet(q, kj.jahr) or not q.gueltig_am(stichtag(kj.jahr)):
                continue
            belegt.add((q.id, kj.jahr))
            zeilen.append({"jahr": kj.jahr, "kultur": kj.kultur, "sorte": None, "von": None, "bis": None,
                           "ende": "bestimmt", "info": True, "parzelle": q, "rolle": rolle(q), "url": None,
                           "quelle": kj.quelle or "gespeichert", "zwischen": False})
    return zeilen


def datum_de(d):
    return d.strftime("%d.%m.%Y") if d else ""


def kulturen_tabelle(p):
    """Kulturhistorie (kultur_perioden) plus Kulturen der Jahre mit Bewirtschaftung durch Dritte."""
    from arbeitsvorgaenge import kultur_perioden
    alle = kultur_perioden(p) + fremd_kultur_zeilen(p)
    alle += gespeicherte_und_geplante_zeilen(p, alle)
    return sorted(alle, key=lambda x: (x["jahr"] or 0, x["von"] or date(x["jahr"] or 1, 1, 1)), reverse=True)


def kultur_jahr_setzen(p, jahr, kultur, quelle="von Hand", durch=None):
    """Kultur des Jahres speichern (kultur=None: entfernen). Committet nicht."""
    from models import ParzellenKulturJahr
    alt = kultur_des_jahres(p, jahr)
    if kultur is None:
        if alt:
            p.kultur_jahre.remove(alt)          # delete-orphan: wird gelöscht
        return None
    if alt is None:
        alt = ParzellenKulturJahr(parzelle_id=p.id, jahr=jahr, kultur_id=kultur.id)
        p.kultur_jahre.append(alt)
    alt.kultur_id, alt.kultur, alt.quelle = kultur.id, kultur, quelle
    alt.durch = (durch or "").strip() or None
    return alt


def kultur_text(p, jahr):
    """Kultur der Parzelle im Jahr. Reihenfolge:
    1. Dauerkultur/Dauernutzung (Hecke, Dauerwiese, Obst, Spargel, Gewächshaus): Kultur der Stammdaten,
    2. Hauptkultur aus den Einträgen des Jahres (Erntejahr-Regel),
    3. für das Jahr gespeicherte Kultur (von Hand oder aus der Kantonsdeklaration),
    sonst leer. Nie eine Kultur aus einem anderen Jahr; nichts, wenn die Version im Jahr nicht gilt."""
    from arbeitsvorgaenge import kultur_im_jahr
    leer = {"haupt": "", "zwischen": "", "saat": None, "quelle": "", "fremd": False}
    if not p.gueltig_am(stichtag(jahr)):
        # Am Stichtag schon geteilt (z. B. ab Herbst für die nächste Kultur), die Hauptkultur des Jahres
        # stand aber noch auf der ungeteilten Parzelle: diese zeigen (Wunsch 14.12.2026)
        eigene = [x for x in kultur_im_jahr(p, jahr) if not x["zwischen"] and not x["rolle"]
                  and x["parzelle"].id == p.id and x.get("von") and p.gueltig_am(x["von"])]
        if eigene:
            return dict(leer, haupt=", ".join(dict.fromkeys(x["kultur"].name for x in eigene)),
                        saat=min(x["von"] for x in eigene), quelle="Einträge (vor der Teilung)")
        return leer
    if not bewirtschaftet(p, jahr):
        # Bewirtschaftung durch Dritte: gespeicherte Kultur (nur Anzeige/Fruchtfolge) bzw. Vorschlag
        kj = kultur_des_jahres(p, jahr)
        aus = dict(leer, fremd=True, grund=fremd_grund(p, jahr), vorschlag=None, vorschlag_quelle="")
        if kj:
            aus["haupt"] = kj.kultur.name
            aus["quelle"] = "Bewirtschaftung durch Dritte" + (f" ({kj.durch})" if kj.durch else "") + \
                f" · {kj.quelle or 'gespeichert'}"
        else:
            k, q = kultur_vorschlag(p, jahr)
            aus["vorschlag"], aus["vorschlag_quelle"] = k, q or ""
        return aus
    alle = kultur_im_jahr(p, jahr, zwischenkulturen=True)
    haupt = list(dict.fromkeys(x["kultur"].name for x in alle if not x["zwischen"]))
    zw = list(dict.fromkeys(x["kultur"].name for x in alle if x["zwischen"]))
    saat = min((x["von"] for x in alle if not x["zwischen"] and x.get("von")), default=None)
    quelle = "Einträge"
    if ist_dauerkultur(p):
        if haupt != [p.aktuelle_kultur.name]:
            saat = None
        haupt, quelle = [p.aktuelle_kultur.name], "Dauerkultur (Stammdaten)"
    elif not haupt or (kultur_des_jahres(p, jahr) and all(
            x.get("ohne_aussaat") and x["kultur"].gruppe == "Futterbau" for x in alle if not x["zwischen"])):
        # keine Einträge, oder nur einzelne Schnitte/Erfassungen von Wiese ohne Saat: dann gilt die
        # für das Jahr gespeicherte Kultur (z. B. Kantonsdeklaration)
        gespeichert = kultur_des_jahres(p, jahr)
        if gespeichert:
            haupt, quelle, saat = [gespeichert.kultur.name], gespeichert.quelle or "gespeichert", None
        elif jahr == date.today().year and p.aktuelle_kultur:
            haupt, quelle = [p.aktuelle_kultur.name], "Stammdaten"
    geplant = False
    if not haupt:
        # Wunsch (13.12.2026): eine in der Zeitlinie geplante Kultur anzeigen, solange es für das
        # Jahr nichts anderes gibt (nur Anzeige – zählt nicht für Flächen/ÖLN, Markierung „geplant“)
        plan = geplante_kultur(p, jahr)
        if plan:
            haupt, quelle, saat, geplant = [plan.kultur.name], "geplant (Zeitlinie)", plan.saat, True
    return {"haupt": ", ".join(haupt), "zwischen": ", ".join(zw), "saat": saat,
            "quelle": quelle if haupt else "", "fremd": False, "geplant": geplant}


def geplante_kultur(p, jahr):
    """Offene Planung (KulturPlan) einer Hauptkultur mit Ernte im Jahr (ohne Ernte: Saatjahr) oder None."""
    from models import KulturPlan
    plaene = [k for k in KulturPlan.query.filter_by(parzelle_id=p.id, erledigt=False, zwischen=False).all()
              if (k.ernte.year if k.ernte else k.saat.year) == jahr]
    return min(plaene, key=lambda k: k.saat) if plaene else None


# ----------------------------------------------------------------- Routen ----

def register_jahr(app):
    from flask import flash, abort
    from flask_login import login_required, current_user

    @app.route("/parzellen/<int:pid>/kultur/<int:jahr>", methods=["POST"])
    @login_required
    def parzelle_kultur_jahr(pid, jahr):
        from models import Parzelle, Kultur, ParzellenKulturJahr
        if not current_user.is_admin:
            abort(403)
        p = db.session.get(Parzelle, pid) or abort(404)
        kid = request.form.get("kultur_id", type=int)
        k = db.session.get(Kultur, kid) if kid else None
        fremd = not bewirtschaftet(p, jahr)
        bestaetigt = (request.form.get("vorschlag_quelle") or "").strip()
        quelle = (f"{bestaetigt}, bestätigt" if bestaetigt
                  else ("Bewirtschaftung durch Dritte, von Hand" if fremd else "von Hand"))
        if k is None:
            if kultur_des_jahres(p, jahr):
                kultur_jahr_setzen(p, jahr, None)
            flash(f"Gespeicherte Kultur {jahr} entfernt.", "success")
        else:
            kultur_jahr_setzen(p, jahr, k, quelle, request.form.get("durch") if fremd else None)
            flash(f"Kultur {jahr}: {k.name} gespeichert" + (" (Bewirtschaftung durch Dritte – zählt nur "
                                                             "für die Fruchtfolge)." if fremd else "."), "success")
        db.session.commit()
        return redirect(url_for("parzelle_detail", pid=p.id) + "#jahr")

    @app.route("/parzellen/<int:pid>/bewirtschaftung/<int:jahr>", methods=["POST"])
    @login_required
    def parzelle_bewirtschaftung_jahr(pid, jahr):
        from models import Parzelle, ParzelleNichtBewirtschaftet
        if not current_user.is_admin:
            abort(403)
        p = db.session.get(Parzelle, pid) or abort(404)
        alt = nicht_bewirtschaftet(p, jahr)
        if request.form.get("nicht_bewirtschaftet"):
            grund = request.form.get("grund", "").strip() or "nicht bewirtschaftet"
            if alt:
                alt.grund = grund
            else:
                db.session.add(ParzelleNichtBewirtschaftet(parzelle_id=p.id, jahr=jahr, grund=grund))
            flash(f"{p.anzeige}: {jahr} nicht bewirtschaftet ({grund}).", "success")
        elif alt:
            db.session.delete(alt)
            flash(f"{p.anzeige}: {jahr} wieder bewirtschaftet.", "success")
        # Kultur, die der andere Bewirtschafter angebaut hat (optional, gleiches Formular)
        if request.form.get("nicht_bewirtschaftet"):
            from models import Kultur
            kid = request.form.get("kultur_id", type=int)
            k = db.session.get(Kultur, kid) if kid else None
            if k is not None:
                kultur_jahr_setzen(p, jahr, k, "Bewirtschaftung durch Dritte, von Hand", request.form.get("durch"))
                flash(f"Kultur {jahr} (Bewirtschaftung durch Dritte): {k.name}.", "success")
        db.session.commit()
        return redirect(url_for("parzelle_detail", pid=p.id) + "#jahr")

    def alle_kulturen():
        from models import Kultur
        return Kultur.query.order_by(Kultur.name).all()
    app.jinja_env.globals["alle_kulturen"] = alle_kulturen

    @app.route("/jahr", methods=["POST"])
    def jahr_waehlen():
        try:
            j = (gewaehltes_jahr() + int(request.form["schritt"]) if request.form.get("schritt")
                 else int(request.form.get("jahr", "")))
            if 1990 <= j <= date.today().year + 5:
                session["jahr"] = j
        except ValueError:
            pass
        ziel = request.form.get("next") or url_for("dashboard")
        teile = urlparse(ziel)
        if teile.scheme or teile.netloc or not ziel.startswith("/"):
            ziel = url_for("dashboard")
        return redirect(ziel)

    app.jinja_env.globals.update(bjahr=gewaehltes_jahr, bjahre=jahre, bstichtag=stichtag,
                                 jahreskennzahlen=jahreskennzahlen, kultur_text=kultur_text,
                                 kultur_des_jahres=kultur_des_jahres, ist_dauerkultur=ist_dauerkultur,
                                 bewirtschaftet=bewirtschaftet, nicht_bewirtschaftet=nicht_bewirtschaftet,
                                 kulturen_tabelle=kulturen_tabelle, fremd_bewirtschaftet=fremd_bewirtschaftet)
