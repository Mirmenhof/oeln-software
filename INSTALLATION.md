# Installation mit Docker

Die Anleitung gilt für jeden Rechner mit Docker. Für eine Synology gibt es unten einen eigenen Abschnitt.

## 1. Voraussetzungen

- Docker mit Docker Compose: unter Windows und macOS [Docker Desktop](https://docs.docker.com/get-started/get-docker/),
  unter Linux die Docker Engine mit dem Compose-Plugin
- Internetverbindung beim ersten Start, um die benötigten Pakete zu laden

## 2. Programm herunterladen

Mit Git:

```
git clone https://github.com/Mirmenhof/oeln-software.git
cd oeln-software
```

Ohne Git: auf GitHub «Code» → «Download ZIP» wählen, entpacken und ein Terminal in diesem Ordner öffnen.

## 3. Starten

```
docker compose up -d --build
```

Das erste Mal dauert das einige Minuten. Danach startet die Software auch nach einem Neustart des Rechners
wieder, sobald Docker läuft.

## 4. Einrichten

1. Im Browser <http://localhost:8050> öffnen, von einem anderen Gerät aus `http://ADRESSE-DES-RECHNERS:8050`.
2. Das Admin-Konto anlegen und sich damit anmelden.
3. Wer möchte, füllt die Liste der Kulturen und einige Beispielmaschinen ab:

```
docker compose exec oeln python seed_kulturen.py
docker compose exec oeln python seed_maschinen.py
```

Dünger, Pflanzenschutzmittel und Parzellen erfasst man in der Software.

Das Admin-Konto gleich nach dem Start anlegen: Solange es keines gibt, kann es jeder im selben Netz tun.

## Betrieb mit HTTPS

Für Passkeys und für den Zugriff von aussen braucht es einen Reverse Proxy mit HTTPS, der auf
`http://localhost:8050` zeigt und die Header `X-Forwarded-For`, `X-Forwarded-Proto` und `X-Forwarded-Host`
setzt. Im Programmordner eine Datei `.env` anlegen:

```
OELN_HINTER_PROXY=1
OELN_ADRESSE=https://oeln.example.ch
```

Danach `docker compose up -d` ausführen. Die Anmeldung geht ab jetzt nur noch über die HTTPS-Adresse.
Den Port 8050 im Router nicht weiterleiten.

## Synology

1. Im Paketzentrum den «Container Manager» installieren.
2. In der File Station im Ordner `docker` einen Ordner `oeln` anlegen und den Inhalt der entpackten ZIP-Datei
   hineinkopieren. `docker-compose.yml` muss direkt in `docker/oeln` liegen.
3. Container Manager → Projekt → Erstellen: Name `oeln`, Pfad `/docker/oeln`, die vorhandene
   `docker-compose.yml` verwenden und das Projekt starten.
4. `http://ADRESSE-DER-SYNOLOGY:8050` öffnen und weiter bei Schritt 4 oben.

Für HTTPS richtet man in der Systemsteuerung unter Anmeldeportal → Erweitert → Reverse Proxy einen Eintrag
mit dem Ziel `http://localhost:8050` ein und legt die Datei `.env` wie oben beschrieben an.

## Aktualisieren

Vorher in der Software unter «Stammdaten» → «Sicherung» eine Sicherung machen. Dann:

```
git pull
docker compose up -d --build
docker compose restart
```

Ohne Git die Dateien der neuen ZIP-Datei über die alten kopieren. Den Ordner `instance` und die Datei `.env`
dabei nicht löschen.

## Daten und Sicherung

Alle Daten liegen im Ordner `instance`: Datenbank, Berichte, Sicherungen und Mail-Einstellungen. Wer ihn löscht,
verliert alles. Die Software sichert täglich nach `instance/backups` und auf Wunsch wöchentlich per Mail. Eine
Kopie gehört auf ein anderes Gerät.

## Wenn etwas nicht klappt

| Problem | Lösung |
|---|---|
| Nach dem Anmelden erscheint wieder die Anmeldeseite | `OELN_HINTER_PROXY=1` ist gesetzt, die Seite wird aber ohne HTTPS geöffnet. HTTPS-Adresse verwenden oder die Zeile aus `.env` entfernen und `docker compose up -d` ausführen. |
| Port 8050 ist besetzt | In `docker-compose.yml` bei `"8050:8000"` die erste Zahl ändern. |
| Die Seite öffnet sich nicht | `docker compose ps` und `docker compose logs oeln` zeigen, ob der Container läuft und was er meldet. |
