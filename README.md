# ÖLN Aufzeichnungssoftware

Da mir die bestehenden Aufzeichnungsprogramme zu kompliziert, zu teuer und zu aufwendig sind, habe ich mich
entschlossen, eine eigene Software zu entwickeln:

- Sie ist schlank und macht nur das, was es für den ÖLN braucht.
- Die Daten bleiben privat.
- Das Backup läuft automatisch.
- Sie ist einfach zu installieren.
- Sie fragt die Bewilligung der Pflanzenschutzmittel beim BLV ab.
- Sie führt eine Lagerbuchhaltung für Pflanzenschutzmittel und Dünger.

Webanwendung für Schweizer Landwirtschaftsbetriebe, um die Aufzeichnungen für den ökologischen
Leistungsnachweis (ÖLN) zu führen. Gebaut mit Flask und SQLite, gedacht für den Betrieb im eigenen Netz,
zum Beispiel als Container auf einer Synology.

**Benutzung auf eigene Verantwortung, ohne Garantie und Haftung.** Siehe [unten](#keine-garantie-keine-haftung).

## Funktionen

- Parzellen mit Karte, Schlageinteilung, Historie und Schlagblatt
- Düngungen, Pflanzenschutzbehandlungen und Arbeitsvorgänge, auch schnell auf dem Handy
- Planung von Düngung und Pflanzenschutz pro Kultur und Parzelle
- Pflanzenschutzmittel mit Bewilligungsstatus (Suche auf psm.admin.ch) und zugelassenen Kulturen
- Lager und Inventur, getrennt pro Bewirtschafter
- Bodenproben und Düngebedarf
- Tägliche Sicherung, wöchentlich auch per Mail
- Anmeldung mit Passwort oder Passkey

## Anleitungen

- [INSTALLATION.md](INSTALLATION.md): installieren mit Docker, auch auf einer Synology
- [BEDIENUNG.md](BEDIENUNG.md): Parzellen, Schläge, Arbeiten erfassen, Planung, Lager und Auswertungen

## Starten mit Docker

```
docker compose up -d --build
```

Danach `http://localhost:8050` öffnen und das Admin-Konto anlegen. Die ausführliche Anleitung, auch für
Synology, HTTPS und Updates, steht in [INSTALLATION.md](INSTALLATION.md).

## Starten mit Python

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python app.py
```

Kulturen und Beispielmaschinen zum Ausprobieren: `python seed_kulturen.py` und `python seed_maschinen.py`.
Dünger und Pflanzenschutzmittel erfasst man in der Software unter «Stammdaten».

## Einstellungen (Umgebungsvariablen)

Bei Docker gehören sie in eine Datei `.env` neben `docker-compose.yml`.

| Variable | Bedeutung |
|---|---|
| `OELN_ADRESSE` | HTTPS-Adresse der Software, nötig für Passkeys, z. B. `https://oeln.example.ch` |
| `OELN_BETRIEBSNUMMERN` | eigene kantonale Betriebsnummern, durch Komma getrennt |
| `OELN_HINTER_PROXY` | `1`, wenn die Software hinter einem Reverse Proxy mit HTTPS läuft |
| `OELN_DB_URI` | andere Datenbank, z. B. für Tests (nur ohne Docker) |

## Daten

Datenbank, hochgeladene Berichte, Sicherungen, Anmeldeschlüssel und Mail-Einstellungen liegen in `instance/`.
Dieser Ordner gehört nie in das Repository.

## Keine Garantie, keine Haftung

Die Software wird kostenlos und so, wie sie ist, zur Verfügung gestellt. Es gibt keine Garantie, dass sie
fehlerfrei ist oder dass die Aufzeichnungen bei einer Kontrolle genügen. Für Schäden aus der Benutzung wird
nicht gehaftet, zum Beispiel für Datenverlust, falsche Berechnungen, Ernteausfälle oder gekürzte
Direktzahlungen. Das gilt, soweit es gesetzlich zulässig ist.

Angaben zu Zulassung, Dosierung, Auflagen und Nährstoffen vor der Anwendung immer selber prüfen. Verbindlich sind
die Etikette und das [Pflanzenschutzmittelverzeichnis](https://www.psm.admin.ch/de/produkte) des Bundes. Für
regelmässige Sicherungen ist jeder selber verantwortlich.

Rechtlich massgebend sind die Ziffern 15 bis 17 der [Lizenz](LICENSE). Dieser Hinweis fasst sie nur zusammen und
ändert sie nicht.

## Lizenz

[GNU General Public License, Version 3](LICENSE)
