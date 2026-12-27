# Bedienung

Kurzanleitung für den Alltag. Wie man die Software installiert, steht in [INSTALLATION.md](INSTALLATION.md).

## Aufbau

Das Menü hat vier Bereiche:

| Bereich | Inhalt |
|---|---|
| **Übersicht** | Startseite mit Karte und offenen Einträgen, Parzellen, Zeitlinie |
| **Auswertungen** | Schlagblätter, Düngerliste und Listen aller Einträge |
| **Erfassen** | Schnell erfassen, Planung, Lager & Inventur |
| **Stammdaten** | Kulturen, Maschinen, Düngemittel, Pflanzenschutzmittel; für Admins auch Bewirtschafter, Mitarbeiter und Sicherung |
<img width="1444" height="521" alt="grafik" src="https://github.com/user-attachments/assets/5f250e47-923a-4dbd-b698-79243d49ff3d" />

Oben rechts wählt man das **Bewirtschaftungsjahr**. Parzellen, Kulturen und Auswertungen zeigen immer den Stand
dieses Jahres. Fehlt etwas in einer Liste, zuerst dort nachschauen.

## 1. Parzellen anlegen

Alles andere baut auf den Parzellen auf, darum kommen sie zuerst.

1. «Übersicht» → «Parzellen» → «Parzelle anlegen» wählen.
2. Name, Nummer (zum Beispiel `02-00`) und Nutzungsart eintragen.
3. Auf der Karte die Schlaggrenze zeichnen: links das Polygon-Werkzeug wählen, die Eckpunkte anklicken und mit
   einem Klick auf den ersten Punkt abschliessen. Über das Suchfeld findet man den Ort oder die
   Grundstücksnummer, oben rechts lassen sich Luftbild und Grundstücksgrenzen einblenden.
4. Die geographische Fläche wird aus der Grenze berechnet. Die bewirtschaftete Fläche selber eintragen oder mit
   «= geographische Fläche übernehmen» ausfüllen.
5. «Gültig ab» leer lassen, wenn man auch frühere Arbeiten nachtragen will. Dann «Parzelle anlegen» klicken.

Die Grenze kann man auch später zeichnen, über «Bearbeiten» auf der Seite der Parzelle.

## 2. Bei Bedarf in Schläge teilen

Das braucht es nur, wenn auf einer Parzelle im gleichen Jahr verschiedene Kulturen stehen.

1. Oben rechts das Jahr wählen und die Parzelle öffnen.
2. Bei «Schlageinteilung» auf «Einteilung für … ändern» klicken und «neu einteilen» wählen.
3. «Linie zeichnen» anklicken und die Schnittlinie Punkt für Punkt über die Parzelle ziehen, am besten etwas
   ausserhalb beginnen und enden. Ein Doppelklick beendet die Linie. Mehrere Linien ergeben mehrere Schläge.
4. Für jeden Schlag Name, Nummer, Fläche und Kultur prüfen und speichern.

Gut zu wissen:

- Die Einteilung gilt auch in den Folgejahren, bis man dort etwas anderes einträgt. Zur Auswahl stehen dann
  «ungeteilt», «wie Vorjahr» und «neu einteilen». Frühere Jahre bleiben unverändert.
- Wird die Kultur schon im Herbst des Vorjahres gesät, trägt man bei «Einteilung gilt ab» dieses Datum ein.
- Gibt es auf der Parzelle schon Einträge, fragt die Software, zu welchem Schlag sie gehören.

## 3. Stammdaten erfassen

Alles steht im Menü unter «Stammdaten».

### Kulturen

1. «Kultur anlegen»: Name und Gruppe eintragen, zum Beispiel Winterweizen, Getreide.
2. Kulturdauer in Wochen eintragen oder «Dauerkultur» ankreuzen (Obst, Spargel). Die Zeitlinie rechnet damit.
3. Die Düngungsnorm in kg/ha prüfen oder eintragen. Die Software vergleicht damit Bedarf und Düngung.
4. Über «Bearbeiten / Sorten» die Sorten ergänzen.

### Düngemittel

1. Name und Typ wählen. Gülle und Mist werden normalerweise nicht im Lager geführt.
2. Die Einheit der Nährstoffe wählen (%, kg/t oder kg/m³) und die Gehalte von der Etikette oder dem
   Produktdatenblatt abschreiben. Bei Hofdünger gelten die Richtwerte oder die eigene Analyse.
3. Die Lagereinheit wählen, zum Beispiel kg, und bei Bedarf den Preis eintragen.

### Pflanzenschutzmittel
<img width="1313" height="718" alt="grafik" src="https://github.com/user-attachments/assets/603cf1c2-cfc5-46f9-ba91-6c7727ac8bfb" />


1. Beim Anlegen den Namen eintippen. Die Software sucht im Pflanzenschutzmittelverzeichnis des Bundes. Einen
   Treffer anklicken, dann werden die gefundenen Angaben übernommen.
2. Alle Angaben mit dem Verzeichnis und der Etikette vergleichen, vor allem Zulassungsnummer, Dosierung und Auflagen.
3. «Bewilligung prüfen» holt Status und Ablaufdatum. Das von Zeit zu Zeit wiederholen, weil Bewilligungen auslaufen.
4. Lagereinheit wählen, wenn gewünscht den Link zum Sicherheitsdatenblatt eintragen, und speichern.

**Amtliche Quellen:**

- [Pflanzenschutzmittelverzeichnis](https://www.psm.admin.ch/de/produkte): alle zugelassenen Mittel mit
  Kulturen, Dosierung und Auflagen. Zuständig ist das Bundesamt für Lebensmittelsicherheit und Veterinärwesen (BLV).
- [Bundesamt für Landwirtschaft (BLW)](https://www.blw.admin.ch): Vorgaben zum ÖLN und zu den Direktzahlungen.

### Maschinen, Bewirtschafter und Mitarbeiter

- **Maschinen:** Bringt eine Maschine gleichzeitig Dünger oder Pflanzenschutz aus, das dort ankreuzen.
- **Bewirtschafter** (nur Admins): Jeder hat ein eigenes Lager. Wer eine Parzelle bewirtschaftet, trägt man auf der
  Seite der Parzelle ein.
- **Mitarbeiter** (nur Admins): Hier wählt man, von welchem Lager die Arbeiten dieser Person abgebucht werden.

Zum Schluss den Anfangsbestand im Lager eintragen, am besten mit einer Inventur (siehe unten).

## 4. Arbeiten erfassen
<img width="963" height="464" alt="grafik" src="https://github.com/user-attachments/assets/b0757a63-d3b6-4c2f-b62c-d7990a5d4b55" />

«Erfassen» → «Schnell erfassen» ist für das Handy gemacht, geht aber auch am PC:

1. Art der Arbeit wählen, zum Beispiel Düngung, Pflanzenschutz oder Ernte.
2. Eine oder mehrere Parzellen wählen, über die Liste, die Karte oder «Meine Position» (nur mit HTTPS).
3. Datum, Person und Maschine prüfen.
4. Mittel und Menge pro Hektare eintragen. Für eine Tankmischung «+ weiteres Mittel» antippen.
5. Kontrollieren und speichern.

- Beim Pflanzenschutz erscheinen nur Mittel, die für die Kultur zugelassen sind, und solche ohne Angabe. Die
  Etikette bleibt massgebend.
- Ist für die Parzelle etwas geplant, lässt es sich mit einem Tipp übernehmen.
- Fehlt ein Mittel, kann man es eintippen. Es erscheint danach auf der Startseite als offener Eintrag und wird dort
  fertig erfasst.
- Ohne Netz bleibt die Eingabe auf dem Handy. Sie wird gesendet, sobald wieder Verbindung besteht und die Seite
  offen ist.

**Auf den Startbildschirm:** Die Adresse der Software mit `/mobil` am Schluss öffnen. Dann auf Android im Menü ⋮
«Zum Startbildschirm hinzufügen», auf dem iPhone über den Teilen-Knopf «Zum Home-Bildschirm» wählen.

**Eintrag ändern oder löschen:** «Auswertungen» → «Arbeitsvorgänge» öffnen und den Eintrag anklicken. Das Lager
wird automatisch angepasst.

## 5. Planen

- **Kulturen:** In der «Zeitlinie» in die Zeile einer Ackerparzelle klicken und Kultur, Saat und Ernte eintragen.
- **Düngung und Pflanzenschutz:** «Erfassen» → «Planung». Der Plan gilt für alle Parzellen mit dieser Kultur und
  lässt sich pro Parzelle anpassen. Die «Bedarfsliste» zeigt, was im Lager fehlt.

Eine Planung ist noch kein Eintrag. Sie zählt nicht für den ÖLN und nicht für das Lager.

## 6. Lager und Inventur

Düngungen und Behandlungen werden automatisch vom Lager abgebucht. Von Hand bucht man nur:

- **Zugang buchen**, wenn Ware geliefert wird
- **Korrektur buchen**, wenn etwas nicht stimmt

Für eine **Inventur** «Inventuren» öffnen, eine neue anlegen und die gezählten Mengen eintragen. «Zählung
speichern» geht jederzeit. «Inventur abschliessen» erst wählen, wenn alles gezählt ist.

## 7. Für die ÖLN-Kontrolle

1. Oben rechts das Jahr wählen.
2. «Auswertungen» → «Schlagblätter» öffnen und drucken oder als PDF speichern. Ein Schlagblatt zeigt Fruchtfolge,
   Arbeiten, Düngung mit Bedarf und Pflanzenschutz.
3. «Düngerliste» drucken oder als CSV für Excel herunterladen.
4. Unter «Bodenproben» nachschauen, ob eine Probe fehlt oder bald fällig ist.

## 8. Sicherung

Unter «Stammdaten» → «Sicherung» sieht man, wann zuletzt gesichert wurde. Dort kann man jederzeit selber sichern,
einen früheren Stand wiederherstellen und die wöchentliche Kopie per Mail einrichten. Klappt eine Sicherung nicht,
erscheint für Admins oben eine rote Meldung.

## Gut zu wissen

- Mittel, die man nicht mehr braucht, «Inaktiv setzen» statt löschen. Sie bleiben so in alten Schlagblättern stehen.
- Löschen von Stammdaten können nur Admins.
- Unter «Passkey» oben rechts richtet man die Anmeldung mit Fingerabdruck oder Gesicht ein (nur mit HTTPS).
- Die Software wird ohne Garantie und Haftung zur Verfügung gestellt, siehe
  [README](README.md#keine-garantie-keine-haftung). Angaben zu Mitteln vor der Anwendung immer selber prüfen.
