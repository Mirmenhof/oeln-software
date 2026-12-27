"""Datenmodelle für die Betriebssoftware.

Aktueller Umfang (Kernstruktur):
  - Mitarbeiter: Login-fähige Benutzerkonten mit Rolle (admin/mitarbeiter)
  - Kultur: Stammdaten der angebauten Kulturen, mit Sorten (1:n)
  - Parzelle: versionierte Stammdaten der Betriebsflächen (Gültigkeit,
    Teilung/Zusammenlegung, Schlaggrenze als GeoJSON), siehe parzellen.py
  - Maschine: Maschinen- und Gerätepark des Betriebs
  - Duengemittel: Nährstoffgehalte (Grund- und Mikronährstoffe) sowie
    Kalkwirkung der eingesetzten Dünger
  - Pflanzenschutzmittel: Zulassungsdaten, Auflagen, Konzentrationen sowie
    ein manuell gepflegter Bewilligungsstatus (siehe README, Abschnitt
    "Bewilligungsstatus prüfen" — es gibt keine offizielle Live-Schnittstelle
    des BLV/psm.admin.ch, siehe dort für Details)

  - Arbeitsvorgang: Aussaat, Bodenbearbeitung, Ernte, Pflege je Datum,
    Parzelle(n), Kultur, Maschine und Mitarbeiter (Düngung und Pflanzen-
    schutz sind eigene Tabellen mit Lagerbuchung), siehe arbeitsvorgaenge.py
"""
from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

from extensions import db

ROLLEN = ("admin", "mitarbeiter")
BEWIRTSCHAFTUNGSFORMEN = ("konventionell", "IP", "Bio")
MASCHINENTYPEN = ("Anbaugerät", "Selbstfahrer", "Zugmaschine", "Sonstiges")
DUENGERTYPEN = ("Mineralisch", "Organisch", "Gülle", "Mist", "Blattdünger", "Fertigation", "Sonstiges")
DUENGER_EINHEITEN = ("%", "kg/t", "kg/m³")
LAGEREINHEITEN = ("kg", "t", "l", "m³", "Sack")

PSM_KATEGORIEN = (
    "Herbizid", "Fungizid", "Insektizid", "Bakterizid", "Akarizid",
    "Molluskizid", "Sonstige", "Zusatzstoff", "Dünger", "Unbekannt",
)
# Es gibt keine offizielle, live abfragbare Schnittstelle des BLV/psm.admin.ch
# (Stand Recherche: August 2026 — nur eine statische PDF-Liste über
# opendata.swiss, zuletzt aktualisiert Mai 2022). Der Status wird deshalb
# manuell nach eigener Prüfung auf psm.admin.ch gepflegt, siehe README.
PSM_BEWILLIGUNGSSTATUS = ("gültig", "abgelaufen", "unbekannt", "ohne Nummer")
PSM_ADMIN_SUCHE_URL = "https://www.psm.admin.ch/de/produkte"


def _now():
    return datetime.now(timezone.utc)


class Mitarbeiter(UserMixin, db.Model):
    __tablename__ = "mitarbeiter"

    id = db.Column(db.Integer, primary_key=True)
    benutzername = db.Column(db.String(64), unique=True, nullable=False, index=True)
    vorname = db.Column(db.String(80), nullable=False)
    nachname = db.Column(db.String(80), nullable=False)
    passwort_hash = db.Column(db.String(255), nullable=False)
    rolle = db.Column(db.String(20), nullable=False, default="mitarbeiter")
    aktiv = db.Column(db.Boolean, nullable=False, default=True)
    # Aus wessen Lager die Arbeiten dieser Person abgebucht werden (Wunsch 25.12.2026);
    # leer = Lager des Bewirtschafters der Parzelle
    bewirtschafter_id = db.Column(db.Integer, db.ForeignKey("bewirtschafter.id"), nullable=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    def set_passwort(self, klartext: str) -> None:
        self.passwort_hash = generate_password_hash(klartext)

    def check_passwort(self, klartext: str) -> bool:
        return check_password_hash(self.passwort_hash, klartext)

    @property
    def voller_name(self) -> str:
        return f"{self.vorname} {self.nachname}".strip()

    @property
    def is_admin(self) -> bool:
        return self.rolle == "admin"

    # Flask-Login verlangt is_active; wir koppeln es an unser aktiv-Feld,
    # damit deaktivierte Konten sich nicht mehr anmelden können.
    @property
    def is_active(self) -> bool:  # type: ignore[override]
        return self.aktiv

    def __repr__(self) -> str:
        return f"<Mitarbeiter {self.benutzername}>"


class Kultur(db.Model):
    __tablename__ = "kultur"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    gruppe = db.Column(db.String(80), nullable=True)
    bemerkung = db.Column(db.Text, nullable=True)
    # Düngungsnorm (Soll) in kg/ha, z. B. aus GRUD 2017; leer = nicht hinterlegt
    norm_n = db.Column(db.Float, nullable=True)
    norm_p2o5 = db.Column(db.Float, nullable=True)
    norm_k2o = db.Column(db.Float, nullable=True)
    norm_mg = db.Column(db.Float, nullable=True)
    norm_quelle = db.Column(db.String(200), nullable=True)
    # Ungefähre Kulturdauer (Saat bis Ernte) in Wochen, für die Zeitlinie; Dauerkultur = bleibt stehen
    kulturdauer_wochen = db.Column(db.Integer, nullable=True)
    dauerkultur = db.Column(db.Boolean, nullable=False, default=False)
    erstellt_am = db.Column(db.DateTime, default=_now)

    parzellen = db.relationship("Parzelle", back_populates="aktuelle_kultur")
    sorten = db.relationship("Sorte", back_populates="kultur", cascade="all, delete-orphan",
                             order_by="Sorte.name")

    def __repr__(self) -> str:
        return f"<Kultur {self.name}>"


class Sorte(db.Model):
    """Sorte einer Kultur (1 Kultur : n Sorten)."""
    __tablename__ = "sorte"
    __table_args__ = (db.UniqueConstraint("kultur_id", "name", name="uq_sorte_kultur_name"),)

    id = db.Column(db.Integer, primary_key=True)
    kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    bemerkung = db.Column(db.Text, nullable=True)
    aktiv = db.Column(db.Boolean, nullable=False, default=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    kultur = db.relationship("Kultur", back_populates="sorten")

    def __repr__(self) -> str:
        return f"<Sorte {self.name}>"


# ------------------------------------------------------------- Parzellen --
# Parzellen sind versioniert: jede Version hat einen Gültigkeitszeitraum
# (gueltig_von .. gueltig_bis, beide inklusive; leer = unbegrenzt). Beim
# Teilen wird die Ausgangsparzelle historisch (gueltig_bis = Teilungsdatum − 1)
# und die Teile entstehen als neue, aktuelle Parzellen; beim Zusammenlegen
# umgekehrt. Vorgänger/Nachfolger werden über parzelle_herkunft verknüpft.
# Behandlungen und Düngungen zeigen immer auf die Version, die an ihrem Datum
# gültig war — die Historie bleibt so unverändert erhalten.
NUTZUNGSARTEN = (
    "Ackerfläche", "Kunstwiese", "Dauergrünland", "Naturwiese", "Weide",
    "Dauerkultur", "Spezialkultur/Obst", "Reben", "Gemüse",
    "Hecken-, Feld- und Ufergehölze", "Streuefläche", "Wald", "Übrige",
)
INTENSITAETEN = ("intensiv", "wenig intensiv", "extensiv")
BFF_TYPEN = (
    "extensiv genutzte Wiese", "wenig intensiv genutzte Wiese", "extensive Weide",
    "Streuefläche", "Buntbrache", "Rotationsbrache", "Saum auf Ackerfläche",
    "Ackerschonstreifen", "Hecke, Feld- und Ufergehölz", "Blühstreifen",
    "Uferwiese entlang von Fliessgewässern",
    "Rebfläche mit natürlicher Artenvielfalt", "Sonstige",
)
ENTSTEHUNGSARTEN = ("Erstanlage", "Teilung", "Zusammenlegung")

parzelle_herkunft = db.Table(
    "parzelle_herkunft",
    db.Column("vorgaenger_id", db.Integer, db.ForeignKey("parzelle.id"), primary_key=True),
    db.Column("nachfolger_id", db.Integer, db.ForeignKey("parzelle.id"), primary_key=True),
)


class Parzelle(db.Model):
    __tablename__ = "parzelle"

    # Umriss aus den Kantonsflächen auf Wunsch zu einer Fläche verschmolzen (auch über Spalten)
    umriss_verschmolzen = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    # Umriss von Hand gezeichnet/korrigiert: wird nicht mehr automatisch aus den Kantonsflächen gebildet.
    umriss_manuell = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    id = db.Column(db.Integer, primary_key=True)
    # Name ist bewusst NICHT eindeutig (gleiche Namen kommen in der Praxis
    # vor, und nach einer Zusammenlegung trägt die neue Version oft den Namen
    # der früheren). Eindeutig unter den aktuellen Parzellen ist die Nummer.
    name = db.Column(db.String(120), nullable=False)
    nummer = db.Column(db.String(30), nullable=False, default="")
    aktiv = db.Column(db.Boolean, nullable=False, default=True)
    nutzungsart = db.Column(db.String(80), nullable=True)
    flaeche_ha = db.Column(db.Float, nullable=False)          # bewirtschaftete Fläche
    intensitaet = db.Column(db.String(30), nullable=True)
    geo_flaeche_ha = db.Column(db.Float, nullable=True)       # geographische Fläche
    bff = db.Column(db.String(80), nullable=True)             # Biodiversitätsförderfläche
    geometrie = db.Column(db.Text, nullable=True)             # Schlaggrenze als GeoJSON (WGS84)
    bewirtschaftung = db.Column(db.String(20), nullable=True)
    aktuelle_kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=True)
    kultur_start = db.Column(db.Date, nullable=True)          # Start der aktuellen Kultur (z. B. Saat)
    bemerkung = db.Column(db.Text, nullable=True)             # „Notizen“
    gueltig_von = db.Column(db.Date, nullable=True)           # leer = seit jeher
    gueltig_bis = db.Column(db.Date, nullable=True)           # leer = aktuell
    entstehung = db.Column(db.String(20), nullable=False, default="Erstanlage")
    erstellt_am = db.Column(db.DateTime, default=_now)

    aktuelle_kultur = db.relationship("Kultur", back_populates="parzellen")
    vorgaenger = db.relationship(
        "Parzelle", secondary=parzelle_herkunft,
        primaryjoin=lambda: Parzelle.id == parzelle_herkunft.c.nachfolger_id,
        secondaryjoin=lambda: Parzelle.id == parzelle_herkunft.c.vorgaenger_id,
        backref="nachfolger", order_by=lambda: Parzelle.nummer)

    @property
    def status(self) -> str:
        return "Historisch" if self.gueltig_bis is not None else "Aktuell"

    @property
    def ist_aktuell(self) -> bool:
        return self.gueltig_bis is None

    @property
    def ist_schlag(self) -> bool:
        """Durch Teilung entstandener Schlag einer Parzelle."""
        return self.entstehung == "Teilung"

    def im_unterbruch(self, tag) -> bool:
        return any(u.von <= tag and (u.bis is None or u.bis >= tag) for u in self.unterbrueche)

    def gueltig_am(self, tag) -> bool:
        return ((self.gueltig_von is None or self.gueltig_von <= tag)
                and (self.gueltig_bis is None or self.gueltig_bis >= tag)
                and not self.im_unterbruch(tag))

    @property
    def anzeige(self) -> str:
        return f"{self.nummer} {self.name}".strip() if self.nummer else self.name

    @property
    def karten_flaeche_ha(self):
        return self.geo_flaeche_ha if self.geo_flaeche_ha is not None else self.flaeche_ha

    def __repr__(self) -> str:
        return f"<Parzelle {self.nummer} {self.name}>"


class ParzellenUnterbruch(db.Model):
    """Zeitraum, in dem eine Parzelle in Schläge geteilt war und darum selbst
    nicht galt (sie war inaktiv, die Schläge aktiv). Entsteht, wenn die Schläge
    wieder zur ursprünglichen Parzelle zusammengeführt werden: dieselbe
    Parzelle wird dann wieder aktiv, ihre Historie bleibt an einem Ort."""
    __tablename__ = "parzelle_unterbruch"

    id = db.Column(db.Integer, primary_key=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=False, index=True)
    von = db.Column(db.Date, nullable=False)
    bis = db.Column(db.Date, nullable=False)

    parzelle = db.relationship("Parzelle", back_populates="unterbrueche")


class ParzellenEinteilungJahr(db.Model):
    """Jahr, für das die Schlageinteilung einer Parzelle ausdrücklich gespeichert wurde
    (auch wenn sie gleich aussieht wie im Vorjahr). Eine Änderung eines früheren Jahrs
    wirkt nur bis vor das nächste so gespeicherte Jahr."""
    __tablename__ = "parzelle_einteilung_jahr"

    id = db.Column(db.Integer, primary_key=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=False, index=True)
    jahr = db.Column(db.Integer, nullable=False)

    __table_args__ = (db.UniqueConstraint("parzelle_id", "jahr"),)


class ParzellenKulturJahr(db.Model):
    """Kultur einer Parzelle bzw. eines Schlags in einem Bewirtschaftungsjahr, von Hand
    gespeichert oder aus der Kantonsdeklaration übernommen (wenn keine Einträge die
    Kultur ergeben)."""
    __tablename__ = "parzelle_kultur_jahr"

    id = db.Column(db.Integer, primary_key=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=False, index=True)
    jahr = db.Column(db.Integer, nullable=False)
    kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=False)
    quelle = db.Column(db.String(120), nullable=True)
    start = db.Column(db.Date, nullable=True)        # Kulturstart von Hand (ersetzt den Beginn aus den Einträgen)
    # Jahr nicht selbst bewirtschaftet (abgetauscht/abgegeben): wer die Fläche bewirtschaftet hat
    # (optional, Name/Notiz). Die Kultur zählt dann nur für die Fruchtfolge, nicht für Flächen/ÖLN.
    durch = db.Column(db.String(120), nullable=True)
    kultur = db.relationship("Kultur")

    __table_args__ = (db.UniqueConstraint("parzelle_id", "jahr"),)


Parzelle.einteilung_jahre = db.relationship(ParzellenEinteilungJahr, cascade="all, delete-orphan")
Parzelle.kultur_jahre = db.relationship(ParzellenKulturJahr, cascade="all, delete-orphan")


class ParzelleNichtBewirtschaftet(db.Model):
    """Jahr, in dem eine Parzelle bzw. ein Schlag nicht selbst bewirtschaftet wird
    (z. B. abgetauscht oder abgegeben). Zählt im Jahr nicht zur Betriebsfläche."""
    __tablename__ = "parzelle_nicht_bewirtschaftet"

    id = db.Column(db.Integer, primary_key=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=False, index=True)
    jahr = db.Column(db.Integer, nullable=False)
    grund = db.Column(db.String(200), nullable=True)

    __table_args__ = (db.UniqueConstraint("parzelle_id", "jahr"),)


Parzelle.nicht_bewirtschaftet_jahre = db.relationship(ParzelleNichtBewirtschaftet, cascade="all, delete-orphan")
Parzelle.unterbrueche = db.relationship(
    ParzellenUnterbruch, back_populates="parzelle", cascade="all, delete-orphan",
    order_by=ParzellenUnterbruch.von)


# ----------------------------------------------------------- Bodenproben --
# Eine Bodenprobe kann mehrere (kleine, ähnliche) Parzellen abdecken. Sie wird
# mit der Parzellen-Version verknüpft, die am Probedatum gültig war; Schläge
# und spätere Versionen „erben“ die Proben ihrer Vorgänger (siehe
# bodenproben.proben_fuer_parzelle).
VERSORGUNGSKLASSEN = {
    "A": "arm", "B": "mässig", "C": "genügend", "D": "Vorrat", "E": "angereichert",
}
EXTRAKTIONSMETHODEN = ("H2O10", "CO2", "AAE10", "CaCl2", "andere")
BODENARTEN = (
    "Sand", "lehmiger Sand", "sandiger Lehm", "Lehm", "toniger Lehm",
    "lehmiger Ton", "Ton", "Schluff", "schluffiger Lehm", "humusreich/organisch",
)
# Nährstoffe, die mit Wert, Methode, Klasse (und bei P/K Korrekturfaktor)
# erfasst werden. (Schlüssel, Anzeige, Standard-Einheit)
BODEN_NAEHRSTOFFE = (
    ("p", "Phosphor (P)", "mg P/kg"),
    ("k", "Kalium (K)", "mg K/kg"),
    ("mg", "Magnesium (Mg)", "mg Mg/kg"),
    ("ca", "Calcium (Ca)", "mg Ca/kg"),
    ("b", "Bor (B)", "mg B/kg"),
    ("mn", "Mangan (Mn)", "mg Mn/kg"),
    ("cu", "Kupfer (Cu)", "mg Cu/kg"),
    ("zn", "Zink (Zn)", "mg Zn/kg"),
    ("fe", "Eisen (Fe)", "mg Fe/kg"),
)

bodenprobe_parzelle = db.Table(
    "bodenprobe_parzelle",
    db.Column("bodenprobe_id", db.Integer, db.ForeignKey("bodenprobe.id"), primary_key=True),
    db.Column("parzelle_id", db.Integer, db.ForeignKey("parzelle.id"), primary_key=True),
)


class Bodenprobe(db.Model):
    __tablename__ = "bodenprobe"

    id = db.Column(db.Integer, primary_key=True)
    datum = db.Column(db.Date, nullable=False, index=True)      # Probenahme
    labor = db.Column(db.String(120), nullable=True)
    probennummer = db.Column(db.String(60), nullable=True)      # Auftrags-/Probennummer des Labors
    tiefe_von_cm = db.Column(db.Integer, nullable=True, default=0)
    tiefe_bis_cm = db.Column(db.Integer, nullable=True, default=20)
    bodenart = db.Column(db.String(40), nullable=True)
    ton_prozent = db.Column(db.Float, nullable=True)
    humus_prozent = db.Column(db.Float, nullable=True)
    ph = db.Column(db.Float, nullable=True)                     # pH (H2O)
    kalkbedarf = db.Column(db.String(60), nullable=True)        # z. B. „20 dt CaO/ha“

    # Je Nährstoff: Wert, Einheit, Methode, Versorgungsklasse (A–E),
    # bei P und K zusätzlich der Korrekturfaktor für die Düngungsnorm.
    p_wert = db.Column(db.Float); p_einheit = db.Column(db.String(20)); p_methode = db.Column(db.String(10))
    p_klasse = db.Column(db.String(1)); p_korrektur = db.Column(db.Float)
    k_wert = db.Column(db.Float); k_einheit = db.Column(db.String(20)); k_methode = db.Column(db.String(10))
    k_klasse = db.Column(db.String(1)); k_korrektur = db.Column(db.Float)
    mg_wert = db.Column(db.Float); mg_einheit = db.Column(db.String(20)); mg_methode = db.Column(db.String(10))
    mg_klasse = db.Column(db.String(1))
    ca_wert = db.Column(db.Float); ca_einheit = db.Column(db.String(20)); ca_methode = db.Column(db.String(10))
    ca_klasse = db.Column(db.String(1))
    b_wert = db.Column(db.Float); b_einheit = db.Column(db.String(20)); b_methode = db.Column(db.String(10))
    b_klasse = db.Column(db.String(1))
    mn_wert = db.Column(db.Float); mn_einheit = db.Column(db.String(20)); mn_methode = db.Column(db.String(10))
    mn_klasse = db.Column(db.String(1))
    cu_wert = db.Column(db.Float); cu_einheit = db.Column(db.String(20)); cu_methode = db.Column(db.String(10))
    cu_klasse = db.Column(db.String(1))
    zn_wert = db.Column(db.Float); zn_einheit = db.Column(db.String(20)); zn_methode = db.Column(db.String(10))
    zn_klasse = db.Column(db.String(1))
    fe_wert = db.Column(db.Float); fe_einheit = db.Column(db.String(20)); fe_methode = db.Column(db.String(10))
    fe_klasse = db.Column(db.String(1))

    bericht_datei = db.Column(db.String(255), nullable=True)    # Dateiname in instance/uploads/bodenproben
    bericht_name = db.Column(db.String(255), nullable=True)     # ursprünglicher Dateiname
    bemerkung = db.Column(db.Text, nullable=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    parzellen = db.relationship("Parzelle", secondary=bodenprobe_parzelle, backref="bodenproben",
                                order_by="Parzelle.nummer")

    @property
    def tiefe_text(self) -> str:
        if self.tiefe_von_cm is None and self.tiefe_bis_cm is None:
            return "–"
        return f"{self.tiefe_von_cm or 0}–{self.tiefe_bis_cm if self.tiefe_bis_cm is not None else '?'} cm"

    @property
    def flaeche_ha(self) -> float:
        return sum(p.flaeche_ha or 0 for p in self.parzellen)

    def __repr__(self) -> str:
        return f"<Bodenprobe {self.datum} {self.probennummer or ''}>"


class Maschine(db.Model):
    __tablename__ = "maschine"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    typ = db.Column(db.String(30), nullable=True)
    kosten_pro_stunde = db.Column(db.Float, nullable=True)
    bemerkung = db.Column(db.Text, nullable=True)
    # Wunsch (24.12.2026): Maschine bringt auch Dünger bzw. Pflanzenschutz aus (z. B. Sämaschine mit
    # Düngerstreuer, Hackgerät mit Bandspritze). Beim Schnell erfassen erscheinen dann die passenden Felder.
    fuer_duengung = db.Column(db.Boolean, nullable=False, default=False)
    fuer_psm = db.Column(db.Boolean, nullable=False, default=False)
    erstellt_am = db.Column(db.DateTime, default=_now)

    def __repr__(self) -> str:
        return f"<Maschine {self.name}>"


class Duengemittel(db.Model):
    __tablename__ = "duengemittel"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), unique=True, nullable=False)
    typ = db.Column(db.String(20), nullable=False, default="Mineralisch")

    # Bezugseinheit der unten stehenden Nährstoffgehalte: "%" (Massenanteil,
    # üblich bei Mineraldüngern), "kg/t" (üblich bei Festmist) oder "kg/m³"
    # (üblich bei Gülle und Flüssigdüngern).
    einheit = db.Column(db.String(10), nullable=False, default="%")

    lagereinheit = db.Column(db.String(10), nullable=True)
    dichte = db.Column(db.Float, nullable=True)  # kg/l, v.a. für Flüssigdünger
    chf_pro_einheit = db.Column(db.Float, nullable=True, default=0)

    # Grundnährstoffe
    nges = db.Column(db.Float, nullable=False, default=0)
    p2o5 = db.Column(db.Float, nullable=False, default=0)
    k2o = db.Column(db.Float, nullable=False, default=0)
    mg = db.Column(db.Float, nullable=False, default=0)  # elementar
    ca = db.Column(db.Float, nullable=False, default=0)  # elementar

    # Mikronährstoffe
    schwefel_s = db.Column(db.Float, nullable=False, default=0)
    mangan_mn = db.Column(db.Float, nullable=False, default=0)
    bor_b = db.Column(db.Float, nullable=False, default=0)
    selen_se = db.Column(db.Float, nullable=False, default=0)
    kupfer_cu = db.Column(db.Float, nullable=False, default=0)
    eisen_fe = db.Column(db.Float, nullable=False, default=0)
    zink_zn = db.Column(db.Float, nullable=False, default=0)
    natrium_na = db.Column(db.Float, nullable=False, default=0)

    # Kalkwirkung (Neutralisationswert), als % CaO-Äquivalent
    kalkwirkung = db.Column(db.Float, nullable=True)

    bemerkung = db.Column(db.Text, nullable=True)
    quelle = db.Column(db.Text, nullable=True)
    # Link zum Sicherheitsdatenblatt beim Hersteller (Wunsch 24.12.2026)
    sicherheitsdatenblatt = db.Column(db.Text, nullable=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    # Wird der Dünger im Lager/Inventar geführt? Hofdünger (Gülle/Mist)
    # standardmässig nicht, siehe NICHT_INVENTARISIERTE_DUENGERTYPEN.
    inventarisieren = db.Column(db.Boolean, nullable=False, default=True)
    # Inaktive Dünger bleiben in alten Düngungen und Plänen, erscheinen aber nicht mehr in der Auswahl.
    aktiv = db.Column(db.Boolean, nullable=False, default=True)

    def __repr__(self) -> str:
        return f"<Duengemittel {self.name}>"


class Pflanzenschutzmittel(db.Model):
    __tablename__ = "pflanzenschutzmittel"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), unique=True, nullable=False)
    zulassungsnummer = db.Column(db.String(30), nullable=True)
    kategorie = db.Column(db.String(20), nullable=False, default="Unbekannt")

    wirkstoffe = db.Column(db.Text, nullable=True)
    kulturen_indikationen = db.Column(db.Text, nullable=True)

    # Konzentration je nach Produkt in % oder z. B. l/ha, kg/ha —
    # Bezugsgrösse steht im Feld konzentration_einheit.
    konzentration_empfohlen = db.Column(db.Float, nullable=True)
    konzentration_maximal = db.Column(db.Float, nullable=True)
    konzentration_einheit = db.Column(db.String(20), nullable=True)

    abschwemmauflagen = db.Column(db.Text, nullable=True)
    abdriftauflagen = db.Column(db.Text, nullable=True)
    sicherheitsauflagen = db.Column(db.Text, nullable=True)

    ablaufdatum_bewilligung = db.Column(db.Date, nullable=True)

    # Kein Live-Abgleich möglich (siehe PSM_BEWILLIGUNGSSTATUS oben) — Status
    # und Prüfdatum werden von Hand nachgetragen, nachdem auf psm.admin.ch
    # nachgeschaut wurde.
    bewilligung_status = db.Column(db.String(20), nullable=False, default="unbekannt")
    bewilligung_geprueft_am = db.Column(db.Date, nullable=True)

    bemerkung = db.Column(db.Text, nullable=True)
    quelle = db.Column(db.Text, nullable=True)
    # Link zum Sicherheitsdatenblatt beim Hersteller (Wunsch 24.12.2026)
    sicherheitsdatenblatt = db.Column(db.Text, nullable=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    # Lager-/Inventareinheit (in dieser Einheit werden Zugänge, Verbräuche und
    # Inventurmengen geführt), z. B. "l" oder "kg".
    lagereinheit = db.Column(db.String(10), nullable=True, default="l")
    # Bruttopreis vor Rabatt, inkl. MwSt, pro Lagereinheit (CHF/l bzw. CHF/kg); leer = unbekannt.
    chf_pro_einheit = db.Column(db.Float, nullable=True)
    # Alte Mittel werden nicht gelöscht, sondern inaktiv gesetzt: sie stehen weiter in alten
    # Schlagblättern, erscheinen aber nicht mehr in der Auswahl (Wunsch 24.12.2026).
    aktiv = db.Column(db.Boolean, nullable=False, default=True)

    def __repr__(self) -> str:
        return f"<Pflanzenschutzmittel {self.name}>"


# ------------------------------------------------------- Lager / Inventar --
# Ein gemeinsames Lagerbuch für Pflanzenschutzmittel UND Düngemittel. Ein
# Artikel wird über (gruppe, artikel_id) angesprochen, gruppe ist "psm" oder
# "duenger". So bleiben beide Produkttabellen unverändert und das Lagerbuch
# kann später um weitere Gruppen (z. B. Saatgut) erweitert werden.
LAGER_GRUPPEN = {"psm": "Pflanzenschutzmittel", "duenger": "Düngemittel"}
BEWEGUNGSARTEN = ("Inventur", "Zugang", "Verbrauch", "Korrektur")
INVENTUR_STATUS = ("offen", "abgeschlossen")
PSM_LAGEREINHEITEN = ("l", "kg")
# Hofdünger werden in der Regel nicht zugekauft/inventarisiert. Neue oder
# bestehende Dünger dieser Typen werden deshalb standardmässig NICHT ins
# Inventar aufgenommen (pro Dünger umstellbar).
NICHT_INVENTARISIERTE_DUENGERTYPEN = ("Gülle", "Mist")


class Lagerbewegung(db.Model):
    """Eine Zeile im Lagerbuch.

    menge ist bei Zugang/Verbrauch/Inventur immer positiv; die Richtung ergibt
    sich aus der Art (Zugang +, Verbrauch −). Bei Inventur ist menge der
    gezählte Bestand am Stichtag (setzt den Bestand neu). Korrektur darf
    negativ sein.
    """
    __tablename__ = "lagerbewegung"

    id = db.Column(db.Integer, primary_key=True)
    gruppe = db.Column(db.String(10), nullable=False, index=True)
    artikel_id = db.Column(db.Integer, nullable=False, index=True)
    datum = db.Column(db.Date, nullable=False, index=True)
    art = db.Column(db.String(12), nullable=False)
    menge = db.Column(db.Float, nullable=False)
    einheit = db.Column(db.String(10), nullable=True)
    beleg = db.Column(db.String(200), nullable=True)  # Lieferant / Lieferschein / Rechnung
    bemerkung = db.Column(db.Text, nullable=True)
    mitarbeiter_id = db.Column(db.Integer, db.ForeignKey("mitarbeiter.id"), nullable=True)
    behandlung_id = db.Column(db.Integer, db.ForeignKey("psm_behandlung.id"), nullable=True, unique=True)
    duengung_id = db.Column(db.Integer, db.ForeignKey("duengung.id"), nullable=True, unique=True)
    inventur_id = db.Column(db.Integer, db.ForeignKey("inventur.id"), nullable=True)
    # Lager des Bewirtschafters (Wunsch 25.12.2026: Lager getrennt); leer = nicht zugeteilt
    bewirtschafter_id = db.Column(db.Integer, db.ForeignKey("bewirtschafter.id"), nullable=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    mitarbeiter = db.relationship("Mitarbeiter")
    bewirtschafter = db.relationship("Bewirtschafter")

    @property
    def wirkung(self) -> float:
        """Veränderung des Bestands durch diese Bewegung (ohne Inventur)."""
        if self.art == "Zugang":
            return self.menge
        if self.art == "Verbrauch":
            return -self.menge
        if self.art == "Korrektur":
            return self.menge
        return 0.0

    @property
    def automatisch(self) -> bool:
        return bool(self.behandlung_id or self.duengung_id or self.inventur_id)


class PsmBehandlung(db.Model):
    """Minimale Pflanzenschutz-Behandlung. Bucht automatisch einen Verbrauch.

    Bewusst schlank gehalten, damit sie später in die Arbeitsvorgänge
    (Mitarbeiter + Parzelle + Maschine + Datum) aufgehen kann.
    """
    __tablename__ = "psm_behandlung"

    id = db.Column(db.Integer, primary_key=True)
    datum = db.Column(db.Date, nullable=False)
    psm_id = db.Column(db.Integer, db.ForeignKey("pflanzenschutzmittel.id"), nullable=False)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=True)
    kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=True)
    sorte_id = db.Column(db.Integer, db.ForeignKey("sorte.id"), nullable=True)
    flaeche_ha = db.Column(db.Float, nullable=True)
    dosis_pro_ha = db.Column(db.Float, nullable=True)
    menge = db.Column(db.Float, nullable=False)  # aufgewendete Gesamtmenge in Lagereinheit
    mitarbeiter_id = db.Column(db.Integer, db.ForeignKey("mitarbeiter.id"), nullable=True)
    bemerkung = db.Column(db.Text, nullable=True)
    # Historischer Eintrag (z. B. Import alter Parzellenblätter): keine Lagerbuchung.
    ohne_lager = db.Column(db.Boolean, nullable=False, default=False)
    erstellt_am = db.Column(db.DateTime, default=_now)

    psm = db.relationship("Pflanzenschutzmittel")
    parzelle = db.relationship("Parzelle")
    kultur = db.relationship("Kultur")
    sorte = db.relationship("Sorte")
    mitarbeiter = db.relationship("Mitarbeiter")


class Duengung(db.Model):
    """Minimale Düngung. Bucht automatisch einen Verbrauch (falls der Dünger
    inventarisiert wird). Grundlage für die spätere Düngerbilanz."""
    __tablename__ = "duengung"

    id = db.Column(db.Integer, primary_key=True)
    datum = db.Column(db.Date, nullable=False)
    duengemittel_id = db.Column(db.Integer, db.ForeignKey("duengemittel.id"), nullable=False)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=True)
    kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=True)
    sorte_id = db.Column(db.Integer, db.ForeignKey("sorte.id"), nullable=True)
    flaeche_ha = db.Column(db.Float, nullable=True)
    menge_pro_ha = db.Column(db.Float, nullable=True)
    menge = db.Column(db.Float, nullable=False)  # Gesamtmenge in Lagereinheit
    mitarbeiter_id = db.Column(db.Integer, db.ForeignKey("mitarbeiter.id"), nullable=True)
    bemerkung = db.Column(db.Text, nullable=True)
    # Historischer Eintrag (z. B. Import alter Parzellenblätter): keine Lagerbuchung.
    ohne_lager = db.Column(db.Boolean, nullable=False, default=False)
    erstellt_am = db.Column(db.DateTime, default=_now)

    duengemittel = db.relationship("Duengemittel")
    parzelle = db.relationship("Parzelle")
    kultur = db.relationship("Kultur")
    sorte = db.relationship("Sorte")
    mitarbeiter = db.relationship("Mitarbeiter")


# --------------------------------------------------------- Arbeitsvorgänge --
# Aussaat, Bodenbearbeitung, Ernte und Pflege. Düngung und Pflanzenschutz
# haben eigene Tabellen (mit Lagerbuchung) und werden in der Übersicht
# „Arbeitsvorgänge“ zusammen mit diesen angezeigt, siehe arbeitsvorgaenge.py.
ARBEITSVORGANG_ARTEN = ("Aussaat", "Bodenbearbeitung", "Ernte", "Pflege")
ALLE_VORGANG_ARTEN = ("Aussaat", "Bodenbearbeitung", "Düngung", "Ernte", "Pflanzenschutz", "Pflege")

arbeitsvorgang_parzelle = db.Table(
    "arbeitsvorgang_parzelle",
    db.Column("arbeitsvorgang_id", db.Integer, db.ForeignKey("arbeitsvorgang.id"), primary_key=True),
    db.Column("parzelle_id", db.Integer, db.ForeignKey("parzelle.id"), primary_key=True),
)


class Arbeitsvorgang(db.Model):
    __tablename__ = "arbeitsvorgang"

    id = db.Column(db.Integer, primary_key=True)
    art = db.Column(db.String(30), nullable=False, index=True)      # siehe ARBEITSVORGANG_ARTEN
    datum = db.Column(db.Date, nullable=False, index=True)
    flaeche_ha = db.Column(db.Float, nullable=True)                 # leer = Summe der Parzellen
    kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=True)
    sorte_id = db.Column(db.Integer, db.ForeignKey("sorte.id"), nullable=True)
    maschine_id = db.Column(db.Integer, db.ForeignKey("maschine.id"), nullable=True)
    mitarbeiter_id = db.Column(db.Integer, db.ForeignKey("mitarbeiter.id"), nullable=True)
    arbeit = db.Column(db.String(120), nullable=True)               # z. B. Pflügen, Mulchen, Schnitt
    tiefe_cm = db.Column(db.Float, nullable=True)                   # Bodenbearbeitung
    menge = db.Column(db.Float, nullable=True)                      # Saatmenge bzw. Ertrag
    einheit = db.Column(db.String(30), nullable=True)               # z. B. kg/ha, Körner/m², dt/ha, Ballen
    bemerkung = db.Column(db.Text, nullable=True)
    # Aussaat als Zwischenkultur (z. B. Kunstwiese im August vor der nächsten Hauptkultur)
    zwischenkultur = db.Column(db.Boolean, nullable=False, default=False)
    erstellt_am = db.Column(db.DateTime, default=_now)

    parzellen = db.relationship("Parzelle", secondary=arbeitsvorgang_parzelle, backref="arbeitsvorgaenge",
                                order_by="Parzelle.nummer")
    kultur = db.relationship("Kultur")
    sorte = db.relationship("Sorte")
    maschine = db.relationship("Maschine")
    mitarbeiter = db.relationship("Mitarbeiter")

    @property
    def flaeche_effektiv(self):
        if self.flaeche_ha is not None:
            return self.flaeche_ha
        return round(sum(p.flaeche_ha or 0 for p in self.parzellen), 4) if self.parzellen else None

    def __repr__(self) -> str:
        return f"<Arbeitsvorgang {self.art} {self.datum}>"


class Inventur(db.Model):
    __tablename__ = "inventur"

    id = db.Column(db.Integer, primary_key=True)
    bezeichnung = db.Column(db.String(120), nullable=False)
    stichtag = db.Column(db.Date, nullable=False)
    status = db.Column(db.String(15), nullable=False, default="offen")
    bemerkung = db.Column(db.Text, nullable=True)
    erstellt_von_id = db.Column(db.Integer, db.ForeignKey("mitarbeiter.id"), nullable=True)
    abgeschlossen_am = db.Column(db.DateTime, nullable=True)
    bewirtschafter_id = db.Column(db.Integer, db.ForeignKey("bewirtschafter.id"), nullable=True)   # wessen Lager
    erstellt_am = db.Column(db.DateTime, default=_now)

    bewirtschafter = db.relationship("Bewirtschafter")
    positionen = db.relationship("Inventurposition", back_populates="inventur",
                                 cascade="all, delete-orphan", order_by="Inventurposition.name")


class Inventurposition(db.Model):
    __tablename__ = "inventurposition"

    id = db.Column(db.Integer, primary_key=True)
    inventur_id = db.Column(db.Integer, db.ForeignKey("inventur.id"), nullable=False, index=True)
    gruppe = db.Column(db.String(10), nullable=False)
    artikel_id = db.Column(db.Integer, nullable=False)
    name = db.Column(db.String(150), nullable=False)   # Name zum Zeitpunkt der Inventur
    einheit = db.Column(db.String(10), nullable=True)
    soll_menge = db.Column(db.Float, nullable=True)     # beim Abschluss festgeschrieben
    gezaehlt_menge = db.Column(db.Float, nullable=True)
    differenz = db.Column(db.Float, nullable=True)

    inventur = db.relationship("Inventur", back_populates="positionen")


# ------------------------------------------------------------ Kantonsflächen --
# Landwirtschaftliche Kulturflächen des Kantons Zürich (OGD, Geolion 5072),
# je Nutzungsfläche ein Datensatz. Wird einer Parzellen-Version zugeordnet;
# deren Umriss (geometrie) ist dann die Vereinigung der zugeordneten Flächen.
class KantonFlaeche(db.Model):
    __tablename__ = "kanton_flaeche"

    id = db.Column(db.Integer, primary_key=True)
    geoid = db.Column(db.String(30), nullable=False, unique=True)
    betriebnr = db.Column(db.String(30), nullable=True, index=True)
    bewirtschaftungseinheit = db.Column(db.String(30), nullable=True)
    nutzungsart = db.Column(db.String(10), nullable=True)            # LNF-Code, z. B. 0513
    nutzung = db.Column(db.String(200), nullable=True)               # Klartext
    flaeche_m2 = db.Column(db.Float, nullable=True)
    geometrie = db.Column(db.Text, nullable=False)                   # GeoJSON in WGS84
    datenstand = db.Column(db.Date, nullable=True)
    quelle = db.Column(db.String(120), nullable=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=True, index=True)
    automatisch = db.Column(db.Boolean, nullable=False, default=False)   # Zuordnung vorgeschlagen, ungeprüft
    # In der App geteilt (z. B. ein Kantonsfeld über zwei Parzellen): die Originalfläche
    # bleibt erhalten (geteilt=True, ohne Zuordnung, ausgeblendet), die Teile verweisen auf sie.
    geteilt = db.Column(db.Boolean, nullable=False, default=False, server_default="0")
    teil_von_id = db.Column(db.Integer, db.ForeignKey("kanton_flaeche.id"), nullable=True, index=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    parzelle = db.relationship("Parzelle", backref="kanton_flaechen")
    teil_von = db.relationship("KantonFlaeche", remote_side=[id], backref="teile")

    @property
    def flaeche_ha(self):
        return None if self.flaeche_m2 is None else round(self.flaeche_m2 / 10000, 4)


class KulturPlan(db.Model):
    """Geplante Kultur (Zeitlinie/Fruchtfolge). Zählt nirgends als Kultur: keine ÖLN-Auswertung,
    keine Flächen, keine Hauptkultur – nur Planung."""
    __tablename__ = "kultur_plan"

    id = db.Column(db.Integer, primary_key=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=False, index=True)
    kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=False)
    saat = db.Column(db.Date, nullable=False)
    ernte = db.Column(db.Date, nullable=True)
    zwischen = db.Column(db.Boolean, nullable=False, default=False)
    bemerkung = db.Column(db.String(300), nullable=True)
    erledigt = db.Column(db.Boolean, nullable=False, default=False)     # umgesetzt/abgeschlossen
    erstellt_am = db.Column(db.DateTime, default=_now)
    parzelle = db.relationship("Parzelle")
    kultur = db.relationship("Kultur")


class Bewirtschafter(db.Model):
    """Wer eine Parzelle/einen Schlag in einem Jahr bewirtschaftet (Stammdaten)."""
    __tablename__ = "bewirtschafter"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    kurz = db.Column(db.String(10), nullable=False)
    farbe = db.Column(db.String(9), nullable=False, default="#4a6b3f")
    aktiv = db.Column(db.Boolean, nullable=False, default=True)
    erstellt_am = db.Column(db.DateTime, default=_now)


class ParzelleBewirtschafterJahr(db.Model):
    """Bewirtschafter einer Parzelle bzw. eines Schlags ab einem Jahr (gilt weiter, bis ein späteres
    Jahr etwas anderes sagt; Schläge ohne eigenen Eintrag erben von der Parzelle)."""
    __tablename__ = "parzelle_bewirtschafter_jahr"

    id = db.Column(db.Integer, primary_key=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=False, index=True)
    jahr = db.Column(db.Integer, nullable=False)
    bewirtschafter_id = db.Column(db.Integer, db.ForeignKey("bewirtschafter.id"), nullable=False)
    bewirtschafter = db.relationship("Bewirtschafter")

    __table_args__ = (db.UniqueConstraint("parzelle_id", "jahr"),)


Parzelle.bewirtschafter_jahre = db.relationship(ParzelleBewirtschafterJahr, cascade="all, delete-orphan",
                                                order_by=ParzelleBewirtschafterJahr.jahr)


# ------------------------------------------------- Offene Handy-Einträge --
# Düngung/Pflanzenschutz vom Handy mit einem Mittel, das (noch) nicht in den
# Stammdaten ist: wird hier zwischengespeichert und am PC fertig erfasst.

class MobilOffen(db.Model):
    __tablename__ = "mobil_offen"
    id = db.Column(db.Integer, primary_key=True)
    erstellt_am = db.Column(db.DateTime, default=_now)
    art = db.Column(db.String(30), nullable=False)          # Düngung | Pflanzenschutz
    datum = db.Column(db.Date, nullable=False)
    mitarbeiter_id = db.Column(db.Integer, db.ForeignKey("mitarbeiter.id"), nullable=True)
    parzellen_ids = db.Column(db.String(500), nullable=False)    # "12,15,17"
    flaeche_ha = db.Column(db.String(20), nullable=True)
    mittel_json = db.Column(db.Text, nullable=False)        # [{"id": 3 | null, "name": "...", "pro_ha": "1.5"}]
    bemerkung = db.Column(db.Text, nullable=True)
    erledigt = db.Column(db.Boolean, default=False, nullable=False)

    mitarbeiter = db.relationship("Mitarbeiter")


# ------------------------------------------------- Planung Düngung/PSM --
# Wunsch (17.12.2026): im Winter pro Kultur planen, was gedüngt und gespritzt wird.
# Zeile ohne parzelle_id = Plan der Kultur (gilt für alle Parzellen mit der Kultur im Jahr).
# Zeile mit parzelle_id = Anpassung für diese Parzelle: mit ersetzt_id ersetzt sie eine Massnahme
# des Kulturplans (weglassen=True: auf dieser Parzelle nicht), ohne ersetzt_id ist sie zusätzlich.

class PlanMassnahme(db.Model):
    __tablename__ = "plan_massnahme"
    id = db.Column(db.Integer, primary_key=True)
    jahr = db.Column(db.Integer, nullable=False, index=True)
    kultur_id = db.Column(db.Integer, db.ForeignKey("kultur.id"), nullable=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=True, index=True)
    ersetzt_id = db.Column(db.Integer, db.ForeignKey("plan_massnahme.id"), nullable=True)
    weglassen = db.Column(db.Boolean, nullable=False, default=False)
    duengemittel_id = db.Column(db.Integer, db.ForeignKey("duengemittel.id"), nullable=True)
    psm_id = db.Column(db.Integer, db.ForeignKey("pflanzenschutzmittel.id"), nullable=True)
    menge_pro_ha = db.Column(db.Float, nullable=True)
    monat = db.Column(db.Integer, nullable=True)             # 1–12
    zeitpunkt = db.Column(db.String(80), nullable=True)      # z. B. «BBCH 31», «nach der Blüte»
    bemerkung = db.Column(db.String(300), nullable=True)
    # Name der Tankmischung: Massnahmen mit gleichem Namen werden zusammen ausgebracht (Wunsch 25.12.2026)
    mischung = db.Column(db.String(40), nullable=True)
    erstellt_am = db.Column(db.DateTime, default=_now)

    kultur = db.relationship("Kultur")
    parzelle = db.relationship("Parzelle")
    duengemittel = db.relationship("Duengemittel")
    psm = db.relationship("Pflanzenschutzmittel")

    @property
    def mittel(self):
        return self.psm or self.duengemittel

    @property
    def mittel_name(self):
        m = self.mittel
        return m.name if m else "(gelöscht)"

    @property
    def einheit(self):
        if self.psm is not None:
            return self.psm.lagereinheit or "l"
        if self.duengemittel is not None:
            return self.duengemittel.lagereinheit or "kg"
        return ""

    @property
    def art(self):
        """Pflanzenschutz (auch Blattdünger, die mit der Spritze gehen) oder Düngung."""
        if self.psm_id or (self.duengemittel is not None and self.duengemittel.typ == "Blattdünger"):
            return "Pflanzenschutz"
        return "Düngung"


class PlanErledigt(db.Model):
    """Geplante Massnahme auf einer Parzelle ausgeführt (beim Schnell erfassen übernommen, Wunsch 25.12.2026)."""
    __tablename__ = "plan_erledigt"
    id = db.Column(db.Integer, primary_key=True)
    massnahme_id = db.Column(db.Integer, db.ForeignKey("plan_massnahme.id"), nullable=False, index=True)
    parzelle_id = db.Column(db.Integer, db.ForeignKey("parzelle.id"), nullable=False, index=True)
    datum = db.Column(db.Date, nullable=False)
    erstellt_am = db.Column(db.DateTime, default=_now)

    __table_args__ = (db.UniqueConstraint("massnahme_id", "parzelle_id"),)
