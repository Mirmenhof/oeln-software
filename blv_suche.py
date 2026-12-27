"""Live-Anbindung an das öffentliche Pflanzenschutzmittel-Register des BLV
(psm.admin.ch) für die Namens-Vorschlagsliste beim Anlegen neuer Produkte.

Wichtig — bitte lesen, bevor an diesem Modul etwas geändert wird:

Es gibt keine offizielle, dokumentierte API von psm.admin.ch (siehe README,
Abschnitt "Bewilligungsstatus prüfen"). Was hier passiert, ist ein Live-Abruf
und -Parsen der öffentlichen HTML-Seiten des Registers — und zwar bei JEDER
Eingabe im Namensfeld neu, ohne Zwischenspeicherung. Das war eine bewusste
Entscheidung des Nutzers (immer aktueller Registerstand statt schnellerer,
aber ggf. veralteter lokaler Kopie), auch wenn es dadurch etwas langsamer ist
und psm.admin.ch häufiger angefragt wird.

Eine Volltextsuche nach eingetipptem Text wurde auf psm.admin.ch nicht
gefunden (nur eine umfangreiche Formularseite /de/suche mit vielen
Dropdown-Feldern, deren genaue Submit-Logik nicht zuverlässig ermittelt
werden konnte). Stattdessen wird die alphabetische Übersicht
/de/produkte/bs/<Buchstabe-oder-Ziffer> verwendet (bestätigt funktionierend)
und lokal nach dem eingegebenen Text gefiltert. Das bedeutet: die
Vorschlagsliste erscheint zuverlässig nur, wenn der Produktname von Anfang an
eingetippt wird (übliches Verhalten für eine Namens-Vorschlagsliste).

Das Parsen der Detailseite orientiert sich an den angezeigten
Feldbezeichnungen (z. B. "Zulassungsnummer", "Produktkategorie", "Kultur",
"Dosierungshinweise", "Auflagen" ...) und an der Tabellen-/Listenstruktur,
nicht an festen HTML-Positionen — das ist robuster gegenüber kleinen
Layout-Änderungen, aber NICHT unverwundbar. Wird die Seite grundlegend neu
gestaltet, kann dieses Modul stillschweigend leere oder unvollständige
Ergebnisse liefern, ohne einen Fehler zu werfen. Deshalb: jedes automatisch
übernommene Feld ist ein Vorschlag, keine geprüfte Angabe — das Formular
bleibt normal bearbeitbar, es wird nichts automatisch gespeichert.

Ablaufdatum der Bewilligung und Bewilligungsstatus werden hier bewusst NICHT
automatisch gesetzt (Entscheidung des Nutzers) — diese bleiben manuell, siehe
README.

Getestet wurde dieses Modul gegen selbst nachgebaute Beispielseiten, die die
recherchierte Struktur des echten Registers nachbilden (siehe
test_blv_suche.py) — ein Livetest gegen die echte psm.admin.ch-Seite war aus
der Entwicklungsumgebung heraus nicht möglich (kein Netzwerkzugriff auf diese
Domain von dort aus). Bitte die Funktion einmal mit echten Produktnamen
ausprobieren, sobald die Software auf einem Rechner mit normalem
Internetzugang läuft, und bei Bedarf hier nachbessern.
"""
from __future__ import annotations

import re
from datetime import date, datetime

import requests
from bs4 import BeautifulSoup

from models import PSM_KATEGORIEN

BASIS_URL = "https://www.psm.admin.ch"
ZEITLIMIT_SUCHE = 6  # Sekunden
ZEITLIMIT_DETAIL = 8  # Sekunden
MAX_TREFFER = 20

_PFAD_MUSTER = re.compile(r"^/de/produkte/[A-Za-z0-9\-]+$")

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (compatible; OELN-Aufzeichnungssoftware/1.0; "
        "interne Betriebssoftware, Live-Namensvorschlag beim Anlegen "
        "neuer Pflanzenschutzmittel)"
    ),
}

_ABSCHWEMM_STICHWORTE = (
    "abschwemm", "oberflächengewässer", "pufferzone", "gewässerschutz", "spe 3", "spe3",
)
_ABDRIFT_STICHWORTE = ("abdrift", "drift")
_SICHERHEIT_STICHWORTE = (
    "psa", "schutzhandschuh", "schutzbrille", "schutzanzug", "atemschutz",
    "bienen", "spe 8", "spe8", "sp 1", "sp1", "sicherheitsdatenblatt",
)

# Erkennt eine Zahl gefolgt von einer Mengeneinheit. Bewusst nicht auf eine
# feste Liste exakter Einheiten-Schreibweisen beschränkt (z. B. "l/ha" vs.
# "l / ha" vs. "L/ha"), sondern zwei Muster: bekannte Einheiten mit
# flexiblen Leerzeichen um den Schrägstrich, plus eine generische
# Kurz-Wort/Kurz-Wort-Form (z. B. "g/Are", "ml/m²", "kg/100l") als Fallback.
_EINHEIT_BEKANNT = (
    "l/ha", "kg/ha", "dt/ha", "t/ha", "g/l", "l/hl", "kg/hl", "ml/hl", "g/hl",
    "g/are", "l/are", "ml/are", "ml/m2", "g/m2", "ml/m²", "g/m²",
    "l/100l", "kg/100l", "ml/100l", "g/100l",
)


def _einheit_muster_teil(einheit: str) -> str:
    # Leerzeichen um den Schrägstrich zulassen, z. B. "l / ha" statt "l/ha".
    return re.escape(einheit).replace(r"\/", r"\s*/\s*")


_ZAHL_MUSTER = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*("
    r"%|‰|"
    + "|".join(_einheit_muster_teil(e) for e in _EINHEIT_BEKANNT)
    + r"|[A-Za-zµ]{1,4}\s*/\s*[A-Za-zµ0-9²]{1,5}"  # generischer Fallback, z. B. "g/Are"
    r")",
    re.IGNORECASE,
)


class BlvFehler(Exception):
    """Wird geworfen, wenn der Live-Abruf beim BLV fehlschlägt. Wird von den
    Flask-Routen abgefangen und als verständliche Fehlermeldung ans Formular
    zurückgegeben, statt die Seite abstürzen zu lassen."""


def _zulassungsnummer_aus_pfad(pfad: str) -> str:
    """Leitet die Zulassungsnummer direkt aus dem URL-Pfad ab, statt sie von
    der Seite abzulesen — zuverlässiger, weil das Format der Registerseite
    dafür bestätigt konsistent ist: rein numerische Pfade (z. B. „6098",
    ggf. mit Suffix wie „6940-1") gehören zu Schweizer Zulassungen und
    bekommen das Präfix „W-" vorangestellt; Pfade mit eigenem Buchstaben-
    präfix (z. B. „I-4041", „D-4883", „F-7512", „A-7513", „B-7511" für
    Parallelimporte) werden unverändert übernommen, da sie die
    Zulassungsnummer schon vollständig enthalten."""
    segment = pfad.rsplit("/", 1)[-1]
    if re.match(r"^[A-Za-z]-", segment):
        return segment.upper()
    return f"W-{segment}"


def _bucket_fuer(suchtext: str) -> str | None:
    zeichen = suchtext.strip()[:1]
    if not zeichen:
        return None
    if zeichen.isalpha():
        return zeichen.upper()
    if zeichen.isdigit():
        return zeichen
    return None


def _get(url: str, zeitlimit: int) -> str:
    try:
        antwort = requests.get(url, timeout=zeitlimit, headers=_HEADERS)
        antwort.raise_for_status()
    except requests.RequestException as e:
        raise BlvFehler(f"BLV-Register aktuell nicht erreichbar ({e.__class__.__name__}).") from e
    return antwort.text


def suche_produkte(suchtext: str) -> list[dict]:
    """Liefert Namens-Vorschläge vom BLV-Register für den Anfangsbuchstaben/
    die Anfangsziffer von `suchtext`, live geladen und lokal gefiltert
    (Teilstring-Suche innerhalb der passenden Buchstaben-/Ziffernseite)."""
    bucket = _bucket_fuer(suchtext)
    if bucket is None:
        return []
    html = _get(f"{BASIS_URL}/de/produkte/bs/{bucket}", ZEITLIMIT_SUCHE)
    suppe = BeautifulSoup(html, "html.parser")

    gefunden = {}
    suchtext_klein = suchtext.strip().lower()
    for link in suppe.find_all("a", href=True):
        href = link["href"]
        pfad = href if href.startswith("/de/produkte/") else None
        if pfad is None or not _PFAD_MUSTER.match(pfad):
            continue
        name = link.get_text(strip=True)
        if not name or len(name) < 2:
            continue
        if suchtext_klein not in name.lower():
            continue
        zulassungsnummer = _zulassungsnummer_aus_pfad(pfad)
        gefunden[(name, pfad)] = {"name": name, "pfad": pfad, "zulassungsnummer": zulassungsnummer}

    treffer = sorted(gefunden.values(), key=lambda t: (t["name"], t["zulassungsnummer"]))
    treffer = treffer[:MAX_TREFFER]

    # Gibt es denselben Namen mehrfach (unterschiedliche Zulassungsnummern,
    # z. B. Schweizer Zulassung + Parallelimporte, oder mehrere eigenständige
    # Zulassungen), wird die Zulassungsnummer im Anzeigetext ergänzt, damit
    # in der Auswahl unterscheidbar ist, welches Produkt gemeint ist. Bei
    # einem eindeutigen Namen bleibt der Anzeigetext einfach der Produktname.
    namen_anzahl: dict[str, int] = {}
    for t in treffer:
        namen_anzahl[t["name"]] = namen_anzahl.get(t["name"], 0) + 1
    for t in treffer:
        if namen_anzahl[t["name"]] > 1:
            t["anzeige"] = f"{t['name']} ({t['zulassungsnummer']})"
        else:
            t["anzeige"] = t["name"]

    return treffer


def _wert_nach_eigenstaendigem_label(text_bereich: str, label_stichworte) -> str | None:
    """Sucht in einem zeilenweise heruntergebrochenen Text (BeautifulSoup
    get_text mit "\\n" als Trenner zwischen Blockelementen) eine Zeile, die
    (bis auf einen Doppelpunkt) genau einem der Stichworte entspricht — das
    bestätigte Muster dieser Registerseite: die Beschriftung („Produktkategorie:",
    „Gehalt:", „Bewilligungsinhaber:", „Formulierungscode:" ...) steht allein auf
    einer eigenen Zeile, der Wert folgt erst auf der/den nächsten Zeile(n), NICHT
    auf derselben Zeile wie die Beschriftung. Sammelt bis zu drei Folgezeilen ein
    und bricht ab, sobald eine Zeile selbst wieder wie eine kurze Beschriftung
    mit Doppelpunkt aussieht (nächstes Feld)."""
    zeilen = [z.strip() for z in text_bereich.split("\n")]
    for i, zeile in enumerate(zeilen):
        zeile_klein = zeile.lower().rstrip(":").strip()
        if zeile_klein not in label_stichworte:
            continue
        gesammelt = []
        for folgezeile in zeilen[i + 1:]:
            if not folgezeile:
                continue
            if folgezeile.endswith(":") and len(folgezeile) < 40:
                break
            gesammelt.append(folgezeile)
            if len(gesammelt) >= 3:
                break
        if gesammelt:
            return " ".join(gesammelt)
    return None


def _finde_tabelle_mit_spalte(suppe: BeautifulSoup, spalten_stichwort: str):
    for tabelle in suppe.find_all("table"):
        kopfzeile = tabelle.find("tr")
        if not kopfzeile:
            continue
        kopf_zellen = [z.get_text(strip=True) for z in kopfzeile.find_all(["th", "td"])]
        if any(spalten_stichwort.lower() in k.lower() for k in kopf_zellen):
            return tabelle, kopf_zellen
    return None, None


def _spalten_index(kopf_zellen, stichworte):
    for i, zelle in enumerate(kopf_zellen):
        if any(s in zelle.lower() for s in stichworte):
            return i
    return None


def _auflagen_zeilen(suppe: BeautifulSoup) -> list[str]:
    ueberschrift = None
    for tag in suppe.find_all(["h1", "h2", "h3", "h4", "strong", "b"]):
        if "auflage" in tag.get_text(strip=True).lower():
            ueberschrift = tag
            break
    zeilen = []
    if ueberschrift is not None:
        liste = ueberschrift.find_next(["ol", "ul"])
        if liste is not None:
            zeilen = [li.get_text(" ", strip=True) for li in liste.find_all("li")]
    if not zeilen:
        # Fallback: gesamte Seite nach Listenelementen absuchen, die wie eine
        # nummerierte Auflage aussehen oder einen SPe-/SP-Code enthalten.
        for li in suppe.find_all("li"):
            txt = li.get_text(" ", strip=True)
            if re.match(r"^\d{1,2}[.\)]", txt) or re.search(r"\bSPe?\s?\d\b", txt):
                zeilen.append(txt)
    if not zeilen:
        # Letzter Fallback: Fliesstext nach nummerierten Absätzen durchsuchen.
        text = suppe.get_text("\n", strip=True)
        zeilen = [z.strip() for z in re.split(r"\n(?=\d{1,2}[.\)]\s)", text) if re.match(r"^\d{1,2}[.\)]", z.strip())]
    return zeilen


def _kuerzen(zeilen: list[str], maxlaenge: int = 600) -> str:
    verbund = " / ".join(dict.fromkeys(zeilen))  # Duplikate entfernen, Reihenfolge behalten
    if len(verbund) > maxlaenge:
        verbund = verbund[:maxlaenge].rsplit(" ", 1)[0] + " […]"
    return verbund


def _bewilligung_aus_text(text: str) -> dict:
    """Status, Ablaufdatum (= Aufbrauchsfrist) und Prüfdatum aus dem Seitentext. Ist die Bewilligung beendet,
    zeigt das Verzeichnis oben Ausverkaufs- und Aufbrauchsfrist; bis zur Aufbrauchsfrist gilt das Mittel als gültig."""
    if "Handelsbezeichnung" not in text:
        raise BlvFehler("Die Seite des BLV konnte nicht gelesen werden. Bitte von Hand prüfen.")
    frist = re.search(r"Aufbrauchsfrist:\s*(\d{1,2}\.\d{1,2}\.\d{4})", text)
    ablauf = datetime.strptime(frist.group(1), "%d.%m.%Y").date() if frist else None
    beendet = "Bewilligung beendet" in text
    status = "abgelaufen" if (ablauf is not None and ablauf < date.today()) or (beendet and ablauf is None) else "gültig"
    return {
        "bewilligung_status": status,
        "ablaufdatum_bewilligung": ablauf.isoformat() if ablauf else None,
        "bewilligung_geprueft_am": date.today().isoformat(),
    }


def hole_bewilligung(nummer: str) -> dict:
    """Bewilligung zu einer Zulassungsnummer (z. B. W-6613 oder D-6016) live nachschauen."""
    segment = re.sub(r"^W-", "", nummer.strip().upper())
    pfad = f"/de/produkte/{segment}"
    if not re.match(r"^([A-Z]-)?\d+(-\d+)?$", segment):
        raise BlvFehler("Bitte zuerst eine Zulassungsnummer eintragen, z. B. W-6613.")
    text = BeautifulSoup(_get(f"{BASIS_URL}{pfad}", ZEITLIMIT_DETAIL), "html.parser").get_text("\n", strip=True)
    if "Es wurde kein Produkt gefunden" in text:
        raise BlvFehler(f"{nummer} steht nicht im Verzeichnis des BLV. Nummer prüfen. Stimmt sie, ist das Mittel "
                        "nicht mehr zugelassen: Status auf „abgelaufen“ setzen.")
    ergebnis = _bewilligung_aus_text(text)
    name = re.search(r"Handelsbezeichnung:\s*(.+)", text)
    ergebnis["name"] = name.group(1).strip() if name else None
    return ergebnis


def hole_produktdetails(pfad: str) -> dict:
    """Lädt eine Produkt-Detailseite live und leitet daraus Formularwerte ab.
    Liefert immer ein vollständiges Dict; nicht gefundene Felder sind None.
    Wirft BlvFehler nur, wenn der Pfad ungültig ist oder der Abruf komplett
    fehlschlägt — einzelne nicht auffindbare Felder führen NICHT zum Abbruch."""
    if not _PFAD_MUSTER.match(pfad):
        raise BlvFehler("Ungültiger Produktpfad.")
    url = f"{BASIS_URL}{pfad}"
    html = _get(url, ZEITLIMIT_DETAIL)
    suppe = BeautifulSoup(html, "html.parser")

    ergebnis = {
        "zulassungsnummer": None,
        "kategorie": "Unbekannt",
        "wirkstoffe": None,
        "kulturen_indikationen": None,
        "konzentration_empfohlen": None,
        "konzentration_maximal": None,
        "konzentration_einheit": None,
        "abschwemmauflagen": None,
        "abdriftauflagen": None,
        "sicherheitsauflagen": None,
        "quelle": url,
        "bemerkung": None,
    }
    hinweise = []

    # -- Zulassungsnummer -----------------------------------------------------
    # Wird aus dem URL-Pfad abgeleitet (siehe _zulassungsnummer_aus_pfad), nicht
    # von der Seite abgelesen — das Format ist dafür bestätigt zuverlässig,
    # während das Auffinden der passenden Tabellenzeile auf der echten Seite
    # sich als nicht robust genug erwiesen hat.
    ergebnis["zulassungsnummer"] = _zulassungsnummer_aus_pfad(pfad)

    # Für den oberen Infobereich (Kategorie, Wirkstoffe, Gehalt) gilt bestätigt
    # (per Screenshot der echten Seite): jede Beschriftung steht ALLEIN auf
    # einer eigenen Zeile, der Wert folgt erst auf der/den nächsten Zeile(n) —
    # NICHT "Beschriftung: Wert" auf derselben Zeile, wie ursprünglich
    # angenommen. Deshalb wird hier zeilenweise heruntergebrochener Text
    # verwendet (siehe _wert_nach_eigenstaendigem_label) statt einer Suche über
    # Tabellenspalten. Auf "Anwendungen" abgeschnitten, damit spätere Treffer
    # in der grossen Anwendungen-Tabelle nicht versehentlich mit eingelesen
    # werden.
    ganzer_text = suppe.get_text("\n", strip=True)
    ergebnis.update(_bewilligung_aus_text(ganzer_text))
    anwendungen_treffer = re.search(r"\bAnwendungen\b", ganzer_text, re.IGNORECASE)
    kopf_text = ganzer_text[: anwendungen_treffer.start()] if anwendungen_treffer else ganzer_text

    # -- Kategorie ------------------------------------------------------------
    roh = _wert_nach_eigenstaendigem_label(kopf_text, ["produktkategorie"])
    if not roh or not any(k.lower() in roh.lower() for k in PSM_KATEGORIEN):
        # Auf der echten Seite stehen zuerst alle Beschriftungen und dann alle Werte: Zeilen suchen, die mit
        # einer bekannten Kategorie beginnen («Zusatzstoffe» gehört zu «Zusatzstoff»).
        roh = "\n".join(z for z in kopf_text.split("\n") if z.startswith(PSM_KATEGORIEN)) or roh
    if roh:
        # Reihenfolge, wie im Register angezeigt, nicht Reihenfolge von PSM_KATEGORIEN.
        treffer_mit_position = sorted(
            ((roh.lower().index(k.lower()), k) for k in PSM_KATEGORIEN if k.lower() in roh.lower())
        )
        kategorien_gefunden = [k for _, k in treffer_mit_position]
        if kategorien_gefunden:
            ergebnis["kategorie"] = kategorien_gefunden[0]
            if len(kategorien_gefunden) > 1:
                hinweise.append(f"Mehrere Kategorien im Register: {', '.join(kategorien_gefunden)}.")
        else:
            hinweise.append(f"Kategorie im Register nicht eindeutig zuordenbar (dort: „{roh.strip()}“).")

    # -- Wirkstoffe (inkl. Gehalt, falls vorhanden) ---------------------------
    # Direkt nach Zeilen suchen, die mit "Wirkstoff:" beginnen (bestätigtes
    # Format: "Wirkstoff: Acetamiprid" steht als eigene Zeile im Wertblock
    # unter der Beschriftung "Stoff(e):") — robuster als über "Stoff(e):" als
    # Anker zu gehen, dessen eigene Zeile keinen Wert enthält.
    wirkstoff_zeilen = re.findall(r"^\s*Wirkstoff\b\s*:?\s*(.+?)\s*$", kopf_text, re.IGNORECASE | re.MULTILINE)
    namen = [w.strip(" :") for w in wirkstoff_zeilen if w.strip(" :")]
    gehalt_roh = _wert_nach_eigenstaendigem_label(kopf_text, ["gehalt"])
    if namen:
        if gehalt_roh:
            werte = _ZAHL_MUSTER.findall(gehalt_roh)
            if werte and len(namen) == 1:
                einheit_normalisiert = re.sub(r"\s+", "", werte[0][1])
                namen[0] = f"{namen[0]} {werte[0][0]} {einheit_normalisiert}"
            elif werte:
                hinweise.append(f"Gehalt laut Register: {gehalt_roh.strip()}.")
        ergebnis["wirkstoffe"] = ", ".join(namen)
        if "beistoff" in kopf_text.lower():
            hinweise.append("Register nennt zusätzlich deklarationspflichtige Beistoffe (siehe Quelle).")

    # -- Anwendungen: Kulturen + Dosierungshinweise --------------------------
    # Nur Freiland-Anwendungen werden übernommen (Wunsch des Nutzers). Bestätigt
    # (per Screenshot): das steht NICHT im Kultur-Text selbst, sondern als
    # eigener Buchstaben-Code "F" in der ersten Spalte "A" der Anwendungen-
    # Tabelle (andere Codes wie Z/B/G stehen für andere Anwendungsbereiche,
    # z. B. Gewächshaus). Es wird deshalb exakt auf Spalte "A" == "F" gefiltert,
    # nicht mehr über eine Textsuche nach dem Wort "Freiland".
    tabelle, kopf = _finde_tabelle_mit_spalte(suppe, "Kultur")
    if tabelle is not None:
        kultur_idx = _spalten_index(kopf, ["kultur"])
        dosier_idx = _spalten_index(kopf, ["dosier", "aufwandmenge"])
        a_idx = None
        for i, zelle in enumerate(kopf):
            bereinigt = zelle.strip().upper()
            if bereinigt == "A" or (bereinigt.startswith("A") and len(bereinigt) <= 3):
                a_idx = i
                break
        kulturen, dosierungen = [], []
        zeilen_gesamt = tabelle.find_all("tr")[1:]
        if a_idx is not None:
            freiland_zeilen = [
                z for z in zeilen_gesamt
                if len(z.find_all(["td", "th"])) > a_idx
                and z.find_all(["td", "th"])[a_idx].get_text(strip=True).upper() == "F"
            ]
            zeilen_zu_verwenden = freiland_zeilen
            if not freiland_zeilen:
                hinweise.append(
                    "Spalte „A“ der Anwendungen-Tabelle gefunden, aber keine Zeile mit Code „F“ (Freiland) "
                    "— sicherheitshalber alle Anwendungen übernommen, bitte prüfen."
                )
                zeilen_zu_verwenden = zeilen_gesamt
        else:
            # Spalte "A" nicht gefunden (z. B. weil sich die Seite anders
            # aufbaut) -- als Rückfallebene nach dem Wort "Freiland" im
            # Zeilentext suchen, statt kommentarlos alles zu übernehmen.
            freiland_zeilen = [
                z for z in zeilen_gesamt
                if "freiland" in " ".join(c.get_text(" ", strip=True) for c in z.find_all(["td", "th"])).lower()
            ]
            zeilen_zu_verwenden = freiland_zeilen if freiland_zeilen else zeilen_gesamt
            if not freiland_zeilen:
                hinweise.append(
                    "Spalte „A“ (Freiland-Kennzeichnung) nicht gefunden — alle Anwendungen übernommen, bitte "
                    "prüfen, ob Gewächshaus-Anwendungen dabei sind."
                )
        for zeile in zeilen_zu_verwenden:
            zellen = zeile.find_all(["td", "th"])
            if kultur_idx is not None and kultur_idx < len(zellen):
                wert = zellen[kultur_idx].get_text(" ", strip=True)
                wert = re.sub(r"(?i)\bfreiland\b[-:\s]*", "", wert).strip(" -,")
                if wert and wert not in kulturen:
                    kulturen.append(wert)
            if dosier_idx is not None and dosier_idx < len(zellen):
                dosierungen.append(zellen[dosier_idx].get_text(" ", strip=True))
        if kulturen:
            ergebnis["kulturen_indikationen"] = ", ".join(kulturen[:15])
            if len(kulturen) > 15:
                hinweise.append("Weitere Kulturen im Register gelistet, hier auf 15 gekürzt.")
        if dosierungen:
            zahlen = []
            for text in dosierungen:
                for wert_txt, einheit_roh in _ZAHL_MUSTER.findall(text):
                    einheit = re.sub(r"\s+", "", einheit_roh).lower()
                    try:
                        zahlen.append((float(wert_txt.replace(",", ".")), einheit))
                    except ValueError:
                        continue
            if zahlen:
                einheiten = [e for _, e in zahlen]
                haeufigste = max(set(einheiten), key=einheiten.count)
                passende = [w for w, e in zahlen if e == haeufigste]
                ergebnis["konzentration_empfohlen"] = min(passende)
                ergebnis["konzentration_maximal"] = max(passende)
                ergebnis["konzentration_einheit"] = haeufigste
                if len(set(passende)) > 2:
                    hinweise.append(
                        "Dosierung ist im Register kultur-/schädlingsabhängig gestaffelt — hier eingetragen "
                        "ist die Gesamtspanne (kleinster bis grösster gefundener Wert über alle Freiland-"
                        "Anwendungen)."
                    )
            else:
                hinweise.append(
                    "Dosierungshinweise im Register gefunden, aber keine Zahl mit erkennbarer Einheit darin "
                    "— bitte Konzentration von Hand nachtragen (siehe Quelle)."
                )

    # -- Auflagen (Abschwemmung/Abdrift/Sicherheit) --------------------------
    zeilen = _auflagen_zeilen(suppe)
    abschwemm, abdrift, sicherheit = [], [], []
    for zeile in zeilen:
        tief = zeile.lower()
        if any(s in tief for s in _ABSCHWEMM_STICHWORTE):
            abschwemm.append(zeile)
        if any(s in tief for s in _ABDRIFT_STICHWORTE):
            abdrift.append(zeile)
        if any(s in tief for s in _SICHERHEIT_STICHWORTE):
            sicherheit.append(zeile)
    if abschwemm:
        ergebnis["abschwemmauflagen"] = _kuerzen(abschwemm)
    if abdrift:
        ergebnis["abdriftauflagen"] = _kuerzen(abdrift)
    if sicherheit:
        ergebnis["sicherheitsauflagen"] = _kuerzen(sicherheit)

    heute = date.today().isoformat()
    bemerkung = (
        f"Automatisch von psm.admin.ch übernommen am {heute} — bitte vor Gebrauch prüfen, "
        f"insbesondere Dosierung/Konzentration (kultur-/schädlingsabhängig, siehe Quelle) und "
        f"Auflagen (automatische Stichwort-Zuordnung, ggf. unvollständig)."
    )
    if hinweise:
        bemerkung += " " + " ".join(hinweise)
    ergebnis["bemerkung"] = bemerkung

    return ergebnis
