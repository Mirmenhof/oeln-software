"""Für welche Kulturen ein Pflanzenschutzmittel zugelassen ist (Wunsch 26.12.2026).

Im Schnell erfassen und in der Planung erscheinen nur Mittel, die für die Kultur zugelassen sind, bei mehreren
Kulturen nur die gemeinsamen. Grundlage sind die Anwendungen im Pflanzenschutzmittelverzeichnis des BLV
(www.psm.admin.ch), abgefragt am 26.12.2026, Stand 10.12.2026. Mittel, die später neu erfasst werden, fragt
nachladen() beim Speichern ab und legt sie in instance/blv_kulturen.json ab.
"""
import json
import re
from datetime import date
from pathlib import Path

ABLAGE = Path(__file__).resolve().parent / "instance" / "blv_kulturen.json"

# Kultur der Software (klein geschrieben) -> (Anwendungsgebiet, Bezeichnungen beim BLV). Übergeordnete Einträge
# gehören dazu: Steinobst und «Obstbau allg.» gelten auch für Kirschen, Getreide auch für Weizen.
# None statt Bezeichnungen: alle Einträge des Gebiets (gemischtes Gemüse, Zulassung je Gemüse prüfen).
_STEIN = ["Steinobst", "Obstbau allg."]
_FELD = ["Feldbau allg."]
_KOHL = ["Kohlarten", "Blumenkohle", "Gemüsebau allg."]
_BFF = ("Ö", ["Grünfläche"])        # Biodiversitätsförderflächen
KULTUREN = {
    "kirsche": ("O", ["Kirsche"] + _STEIN),
    "zwetschge/pflaume": ("O", ["Zwetschge / Pflaume", "Zwetschge", "Pflaume"] + _STEIN),
    "aprikose": ("O", ["Aprikose"] + _STEIN),
    "pfirsich/nektarine": ("O", ["Pfirsich / Nektarine", "Pfirsich", "Nektarine"] + _STEIN),
    "zuckerrübe": ("F", ["Zuckerrübe", "Futter- und Zuckerrüben"] + _FELD),
    "winterweizen": ("F", ["Winterweizen", "Weizen", "Weichweizen", "Getreide"] + _FELD),
    "wintergerste": ("F", ["Wintergerste", "Gerste", "Getreide"] + _FELD),
    "silomais": ("F", ["Silomais", "Mais"] + _FELD),
    "winterraps": ("F", ["Winterraps", "Raps"] + _FELD),
    "kartoffeln": ("F", ["Kartoffeln", "Speise- und Futterkartoffeln"] + _FELD),
    "naturwiese/-weide": ("F", ["Wiesen und Weiden"] + _FELD),
    "kunstwiese intensiv": ("F", ["Wiesen und Weiden", "Kunstwiese"] + _FELD),
    "weide": ("F", ["Wiesen und Weiden"] + _FELD),
    "zwischenfutter": ("F", ["Wiesen und Weiden", "Zwischenfutter"] + _FELD),
    "gründüngungsmischungen": ("F", ["Gründüngung"] + _FELD),
    "extensiv genutzte wiese": _BFF,
    "hecken-, feld- und ufergehölze": _BFF,
    "grünspargel": ("G", ["Spargel", "Grünspargel", "Gemüsebau allg."]),
    "blumenkohl": ("G", ["Blumenkohl"] + _KOHL),
    "broccoli": ("G", ["Broccoli"] + _KOHL),
    "winterzwiebeln": ("G", ["Zwiebeln", "Speisezwiebel", "Gemüsebau allg."]),
    "div. gemüse kleinflächen": ("G", None),
    "gemüsekulturen in gewächshäusern mit festem fundament": ("GH", None),
}

# Kulturen mit Aufbrauchfrist: Nummer -> (Anwendungen, letzter Tag)
AUFBRAUCHEN = {}

# Zulassungsnummer -> Anwendungen, z. B. "F:Gerste|F:Hafer". Leer: nachladen() holt sie beim Speichern eines Mittels.
DATEN = {}


def _abgelegt():
    try:
        return json.loads(ABLAGE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _nummer(text):
    return (text or "").strip().upper()


def _zerlegen(eintrag):
    """«O:Freiland: Steinobst [Stockausschläge]» -> (Gebiet, Ort, Kultur, Einschränkung)."""
    gebiet, _, rest = eintrag.partition(":")
    m = re.match(r"^((?:Freiland|Gewächshaus)(?:, (?:Freiland|Gewächshaus))*): (.*)$", rest)
    ort, rest = (m.group(1), m.group(2)) if m else ("", rest)
    m = re.match(r"^(.*?)\s*\[(.*)\]$", rest)
    return (gebiet, ort) + ((m.group(1), m.group(2)) if m else (rest, ""))


def _regel(kultur):
    """(Gebiet, Bezeichnungen) zur Kultur; neu erfasste Kulturen über den genau gleichen Namen beim BLV."""
    name = kultur.name.strip().lower()
    if name in KULTUREN:
        return KULTUREN[name]
    name = re.sub(r"\s*/\s*", " / ", name)
    allgemein = {"F": _FELD, "G": ["Gemüsebau allg."], "O": ["Obstbau allg."], "B": ["Beerenbau allg."], "W": []}
    for liste in DATEN.values():
        for e in liste.split("|"):
            gebiet, _ort, k, _nur = _zerlegen(e)
            if gebiet in allgemein and k.lower() == name:
                return gebiet, [k] + allgemein[gebiet]
    return None


def _zulassung(eintraege, regel):
    """None = nicht zugelassen, "" = zugelassen, sonst zugelassen mit dieser Einschränkung (z. B. «Junganlagen»)."""
    gebiet, namen = regel
    geschuetzt = gebiet == "GH"
    nur = []
    for e in eintraege:
        g, ort, k, einschraenkung = _zerlegen(e)
        if g != ("G" if geschuetzt else gebiet) or (namen is not None and k not in namen):
            continue
        if ort and ("Gewächshaus" if geschuetzt else "Freiland") not in ort:
            continue
        if not einschraenkung or namen is None:
            return ""
        if einschraenkung not in nur:
            nur.append(einschraenkung)
    return ", ".join(nur) if nur else None


def tabelle(mittel, kulturen):
    """({Mittel-ID: {Kultur-ID: Einschränkung}}, {IDs der zugeordneten Kulturen},
    {Mittel-ID: {Kultur-ID: letzter Tag}} bei Aufbrauchfristen einzelner Kulturen). Mittel ohne Angabe
    (Hilfsstoffe ohne Zulassungsnummer, noch nicht abgefragt) haben None statt eines Dicts."""
    regeln = {k.id: r for k in kulturen if (r := _regel(k)) is not None}
    abgelegt = _abgelegt()
    aus, fristen = {}, {}
    for m in mittel:
        n = _nummer(m.zulassungsnummer)
        eintraege = abgelegt.get(n) or (DATEN[n].split("|") if n in DATEN else None)
        if eintraege is None:
            aus[m.id] = None
            continue
        aus[m.id] = {kid: z for kid, r in regeln.items() if (z := _zulassung(eintraege, r)) is not None}
        if n in AUFBRAUCHEN:
            liste, bis = AUFBRAUCHEN[n]
            for kid, r in regeln.items():
                if kid not in aus[m.id] and (z := _zulassung(liste.split("|"), r)) is not None:
                    aus[m.id][kid] = z
                    fristen.setdefault(m.id, {})[kid] = bis
    return aus, set(regeln), fristen


def fuer_planung(mittel, kulturen, jahr):
    """[(Mittel, Hinweis)] der Mittel, die im Jahr für alle Kulturen zugelassen sind; ohne Angabe am Schluss.
    Dazu die Namen der Kulturen, nach denen gefiltert wurde (leer = nicht gefiltert)."""
    mittel = [m for m in mittel if m.aktiv]
    tab, bekannt, fristen = tabelle(mittel, kulturen)
    ks = [k for k in kulturen if k.id in bekannt]
    if not ks:
        return [(m, "") for m in mittel], []
    gut, offen = [], []
    for m in mittel:
        bis = min((t for t in [m.ablaufdatum_bewilligung] + [fristen.get(m.id, {}).get(k.id) for k in ks] if t),
                  default=None)
        if m.bewilligung_status == "abgelaufen" or (bis and bis < date(jahr, 1, 1)):
            continue
        z = tab[m.id]
        if z is None:
            offen.append((m, "ohne Kulturangabe" if m.zulassungsnummer else "Hilfsstoff ohne Zulassungsnummer"))
        elif all(k.id in z for k in ks):
            hinweise = [f"nur {t}" for t in dict.fromkeys(z[k.id] for k in ks) if t]
            if bis and bis <= date(jahr, 12, 31):
                hinweise.append(f"nur bis {bis:%d.%m.%Y}")
            gut.append((m, ", ".join(hinweise)))
    return gut + offen, [k.name for k in ks]


def nachladen(nummer):
    """Kulturen eines neu erfassten Mittels beim BLV holen. Fehler sind nicht schlimm: das Mittel erscheint
    dann mit «ohne Kulturangabe», und das nächste Speichern versucht es nochmals."""
    n = _nummer(nummer)
    if not re.match(r"^[A-Z]-\d+(-\d+)?$", n) or n in DATEN or n in _abgelegt():
        return
    try:
        import blv_suche
        from bs4 import BeautifulSoup
        html = blv_suche._get(f"{blv_suche.BASIS_URL}/de/produkte/{re.sub('^W-', '', n)}", blv_suche.ZEITLIMIT_DETAIL)
        eintraege = _aus_seite(BeautifulSoup(html, "html.parser"))
        if eintraege:
            alle = _abgelegt()
            alle[n] = eintraege
            ABLAGE.write_text(json.dumps(alle, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        print(f"Kulturen zu {n} nicht abgefragt: {e}")


def _aus_seite(suppe):
    gefunden = set()
    for t in suppe.find_all("table"):
        if not (t.caption and "Anwendungen" in t.caption.get_text() and t.tbody):
            continue
        for zeile in t.tbody.find_all("tr", recursive=False):
            zellen = zeile.find_all("td", recursive=False)
            if len(zellen) < 2:
                continue
            for a in zellen[1].get_text("\n").split("\n"):
                if a.strip():
                    gefunden.add(f"{zellen[0].get_text(strip=True)}:{' '.join(a.split())}")
    return sorted(gefunden)
