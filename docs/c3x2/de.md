# BTicino Classe 300X2 mit Home Assistant

[English guide](1-setup.md) · [Konfigurationsübersicht](configuration.md) · [Fehlersuche](3-troubleshooting.md)

Die Integration unterstützt ausschließlich die C3X2 mit Firmware
1.2.1. Du brauchst Home Assistant ab 2026.12.3 und einen autorisierten
SSH-Zugang als root.

## Einrichten

1. Sichere Home Assistant. Entpacke `bticino_c3x2.zip` direkt nach
   `custom_components/bticino_c3x2/`. Dort müssen `manifest.json`,
   `device_agent/` und `c3x2-panel` liegen. Starte Home Assistant neu.
2. Öffne **Einstellungen → Geräte & Dienste → Integration hinzufügen**.
   Wähle **BTicino C3X2** oder öffne den erkannten Eintrag. Gib die Adresse
   der Station und die SSH-Zugangsdaten ein. Prüfe bei einem geänderten
   Hostschlüssel zuerst die Identität der Station.
3. Prüfe vor dem Bestätigen die beiden standardmäßig aktiven Freigaben.
   Jeder am Display kann Bedienelemente wie Türöffnertasten hinzufügen und
   den Sprachassistenten verwenden. HA kann das Mikrofon auch bei geschlossenem
   Panel öffnen. Cloud-Dienste können Sprache und Text erhalten. Du kannst
   beide Funktionen einzeln ausschalten.
   Aktiviere das Livebild und wähle das Rufziel für neue Türrufe.
   Die Innenstation klingelt weiterhin. Warte, bis die Station verfügbar ist.
4. Füge im Dashboard die Karte **BTicino C3X2 Türklingel** hinzu. Prüfe die
   Zuordnung der Eingänge, bevor du die Tür bedienst. **Die Schlosstaste
   kann die Tür tatsächlich öffnen.** Eine Befehlsbestätigung sagt nichts
   über die Stellung der Tür aus.

## Bild und Gespräch

| Ziel | Bedienung |
| --- | --- |
| Eingang ansehen | **Eingang zeigen** wählen und mit **Beenden** schließen. |
| Klingeln in HA annehmen | Bei eingeschaltetem Livebild auf der Geräteseite der Station unter **Rufziel** Home Assistant wählen. Beim nächsten Ruf auf der Karte annehmen und anschließend auflegen. |
| Gegensprechen | HA über HTTPS öffnen und im Browser das Mikrofon freigeben. |
| Innenstation anrufen | **Innenstation anrufen** wählen. Die Person an der Innenstation nimmt ab. |
| Smart Home anzeigen | Unter **Smart Home** Seiten und Kacheln auswählen. Den ersten Favoriten nur auf einer HA-Instanz aktivieren. |

Die lokale Verbindung benötigt ein erreichbares IPv4-Netz. Wenn der Agent
antwortet, aber das Bild fehlt, prüfe auch die UDP-Verbindung zwischen
Station und HA sowie zwischen HA und Browser. Für Sprachausgabe oder
Bildbeschreibungen können ausgewählte Anbieter das Internet nutzen.

## Einstellungen finden

Öffne **Konfigurieren** beim Eintrag der Station.

1. **Geräte und Tasten** – Lies zuerst die Außenstellen ein und ordne Schloss und Licht zu.
2. **Video** – Schalte das Livebild ein und passe Bildqualität, Besucherbilder und den Videokanal an. Das Rufziel wählst du auf der Geräteseite der Station.
3. **Ton und Gegensprechen** – Bei aktiviertem Livebild stellst du den Besucherton und dein Mikrofon getrennt ein.
4. **Smart Home** – Gestalte Seiten und Kacheln und lege die Bedienrechte fest. Unter der Seitenliste kannst du Skripte zuweisen und Dashboard-Kacheln übernehmen.
5. **Sprache und KI** – Wähle Dienste für Schnellantworten, Transkription und Bildbeschreibungen.
6. **System und Wartung** – Unter **Speicher und Flash-Schutz** legst du fest, wo Besucheraufnahmen, WLAN-Einstellungen und Protokolle bleiben.

Mit **Zurück** wechselst du eine Ebene nach oben. **Fertig** übernimmt alle Änderungen gemeinsam.
**RAM-Modus beenden** wirkt direkt nach eigener Bestätigung.

## Brummen reduzieren

Wähle am Gerät einer Außenstelle mit Video **Brummfilter anlernen · Gerät** oder
**Brummfilter anlernen · Home Assistant**. Halte den Eingang rund 20 Sekunden
ruhig. Die Messung öffnet eine Ansicht mit Empfangston und beendet sie
automatisch. Sie speichert keine Tonaufnahme.

- **Gerät** wählt Natürlich oder Stark für die gesamte Station.
- **Home Assistant** speichert schmale Filter für diesen Eingang. Bei
  aktivem HA-Filter ist der Gerätefilter aus. Beide Messergebnisse können
  gespeichert bleiben.

Unter **Ton und Gegensprechen → Was ich von Besuchern höre → Brummen, Rauschen und Wind** wechselst du den Filter. Zum gezielten Löschen
öffne **Ton und Gegensprechen → Audio-Standardwerte wiederherstellen**. Wähle nur die
gewünschten Messungen und lass das vollständige Zurücksetzen ausgeschaltet.
Erst **Fertig** im Hauptmenü übernimmt die Änderungen.

## Besucherbilder

Öffne **Video → Besucherbilder**.

- **Originalfoto der Station** bestimmt, wann die Station auslöst und wie stark sie das Original komprimiert. Das betrifft auch die Hersteller-App. Für ein späteres Motiv ändere hier die Aufnahmezeit.
- **Gespeicherte Bilder in Home Assistant** bestimmt, wann HA bei einer manuellen Liveansicht nach dem Foto sucht. Bei 3 Sekunden Aufnahmezeit und 5 Sekunden Wartezeit prüft HA nach 5 Sekunden. Beim Klingeln entfällt diese Wartezeit. Fehlt bei der Liveansicht das Original, kann HA ein Bild aus dem Stream verwenden.

Die JPEG-Qualität in HA gilt für Bilder, die HA selbst erzeugt. Eine höhere Qualität kann verlorene Details im Original nicht wiederherstellen.

Das Speichern von Besucherbildern und das Aufzeichnen von Bild und Ton können je nach Wohnort geregelt sein. Prüfe vorher, was für dich gilt; siehe den [Datenschutzhinweis](../../PRIVACY.md). Das Projekt gibt keine Rechtsberatung.

Besucherbilder bleiben standardmäßig 14 Tage, höchstens 1.000 Bilder und 128 MB je Gerät. Die Dateien liegen im Medienordner von Home Assistant: Jeder HA-Benutzer kann sie unter **Medien** öffnen. Nach dem Entfernen des Eintrags bleiben die übrigen Besucherbilder, Klingelaufnahmen, Kartenkacheln, Sprachdateien im Cache und die Blueprints erhalten; der Datenschutzhinweis nennt die Orte.

Meldet Home Assistant einen fehlenden oder ungültigen TLS-Schlüssel, wähle
im Menü des Eintrags **Neu konfigurieren** und bestätige den SSH-Zugang.
Home Assistant erstellt einen neuen Schlüssel und behält deine Einstellungen.

Die Verbindung zum Agenten ist mit TLS 1.3 und einem eigenen Schlüssel je Station geschützt. Betreibe Station und Home Assistant trotzdem in einem vertrauenswürdigen lokalen Netz und gib den Agenten-Port nicht ins Internet frei.

## Klingel und Besucher

Wähle für eine Automation die Stationsklingel oder den Klingeltaster
einer bestimmten Außenstelle. Beide können denselben Besuch melden.
Die Etagenklingel ist standardmäßig deaktiviert und startet keine Kamera.
Der Zähler für verpasste Rufe zählt Einträge im gespeicherten Verlauf.
Eine andere Station kann denselben Ruf angenommen haben, ohne dass diese Station davon erfährt.
Ein Besuch verschwindet aus dem Zähler, wenn seine Aufbewahrungsfrist endet.

Die automatische Antwort nimmt den Ruf an und legt nach der Ansage auf.
Wähle dafür Home Assistant als Rufziel. Nach Ablauf der Wartezeit
muss HA die Ansage noch erzeugen. Endet der Ruf vorher,
bleibt die Ansage aus. Ein externer Sprachdienst erhält den Ansagetext.

## Smart Home auf der Station

Richte das Panel auf einer HA-Instanz ein. Beginne mit wenigen Favoriten.
Die Besucherseite ist standardmäßig sichtbar. Die Bearbeitung am
Wanddisplay ist standardmäßig eingeschaltet: Wer am Display steht, kann
dann Entitäten suchen, hinzufügen und bedienen, auch Kameras, Skripte,
Garagentore und die Knöpfe dieser Integration für Türöffner, Treppenlicht
und Neustart der Station. Die Suche lässt versteckte, Diagnose- und
Konfigurations-Entitäten sowie Passwort-Textfelder weg. Schloss- und
Alarmfreigaben bleiben geschützt; alles, was als Knopf, Schalter,
Abdeckung oder Skript angeboten wird, gehört nicht dazu. Ist die
Bearbeitung ausgeschaltet, sind nur die freigegebenen Kameras und die
zugewiesenen Skripte erreichbar. Prüfe deshalb die Freigaben vor dem
ersten Start.

Unter **Smart Home → Seiten auf dem Display** wählst du eine Standardseite
oder gibst den Namen einer eigenen Seite ein. Ziehe die Seiten in die gewünschte
Reihenfolge und bestätige. Wähle anschließend pro Seite passende Entitäten.
Für **Beschattung** stehen nur Rollläden und andere Abdeckungen zur Wahl.
**Energie** und **Besucherverlauf** brauchen keine Auswahl. Über **Raum hinzufügen**
übernimmst du passende Entitäten eines HA-Bereichs. Die Vorschau zeigt das
passende Raster. Unter **Seitenlayout** kannst du es anpassen. Bleibt die Seite
leer, prüfe die Bereichszuordnung in HA. Versteckte, deaktivierte, Diagnose- und
Konfigurationsentitäten bleiben außen vor. Ein Raum übernimmt Lichter,
Abdeckungen (auch Garagentore und Tore), Klimageräte, Warmwasserbereiter,
Luftbefeuchter, Ventile, Ventilatoren, Mediaplayer, Schalter, Eingabeschalter,
Saugroboter, Timer, Zähler, Personen, Wetter, Sensoren, Binärsensoren,
Luftqualität, Kalender, To-do-Listen sowie Zahlen- und Auswahlfelder des
Bereichs. Dazu gehören auch die Entitäten der Station ohne Kategorie, etwa
Rufziel, Nicht stören und Anrufbeantworter, wenn das Stationsgerät in dem
Bereich liegt. Schlösser, Alarmanlagen, Kameras, Knöpfe und Skripte kommen nie
automatisch dazu; du fügst sie durch Auswahl hinzu. Jeder am Display kann die
Kacheln ohne Anmeldung bedienen, auch wenn die Wandbearbeitung aus ist. Später
dem Bereich zugeordnete Geräte erscheinen beim nächsten Öffnen. Bis zu 16 Kacheln folgen dem Bereich automatisch. Änderst du die
Liste oder den Kartentyp in HA, bleibt deine Auswahl fest. Beim Wechsel auf
eine Karte ohne Raster übernimmt das Formular maximal acht Kacheln. Es kürzt
nur automatische Vorschläge. Hast du selbst mehr als acht ausgewählt, reduziere
die Auswahl vor dem Wechsel. Größere Räume werden
auf feste Seiten mit je bis zu 16 Kacheln verteilt. Insgesamt sind fünf eigene
Seiten möglich. Erst **Fertig** übernimmt die Änderungen. Unter **Smart Home → Bedienbare Schlösser und Alarmanlagen** gibst du einzelne Geräte frei.
Die **Alarmo-Erweiterung** findest du direkt auf der Seite **Alarm**.

Klappe in **Smart Home** eine Seite auf und tippe auf den Stift neben der Entität.
**Übernehmen** ändert den Entwurf auf allen Seiten mit dieser Entität.
**Zurücksetzen** stellt überall die Standardkachel wieder her. Der Papierkorb
entfernt die Entität nur von dieser Seite. Speichere das Formular und wähle **Fertig**.

Eine Timerliste zeigt die Restzeiten. **Aktualisieren** liest sie neu. Tippe
auf einen Timer für seine Aktionen. **Neuer Timer** startet einen mit der
eingegebenen Dauer. **Abbrechen** beendet einen Timer still, **Jetzt beenden**
kann ihn auslösen. Entfernte Timer verschwinden aus der Liste.

Für einen genauen Wert öffnest du die Kachel und tippst in der Detailansicht
auf die Werttaste. Dort gibst du Solltemperatur, Helligkeit, Farbtemperatur,
Luftfeuchte, Drehzahl, Behang- oder Ventilposition, Lamellenwinkel oder
Lautstärke ein. Die Tastatur zeigt Bereich und Schrittweite. Ventilatoren mit
gebrochenen Stufen nutzen den Schieberegler.

Für ein Auswahlfeld wählst du in den Kachelfunktionen **Direktauswahl**. Bis
zu drei Optionen erscheinen direkt auf der Kachel. Bei längeren Listen
erscheinen die vorige und die nächste Option und eine Taste für die ganze
Liste. **Auswahl öffnen** öffnet immer die Liste.

Öffne **Alarmanlage** für die Anlage und die Zusatzaktion. Am Wanddisplay öffnest du
die Alarmseite und tippst auf den Stift. Wähle **Alarmanlage** und optional
**Zusatzaktion ohne PIN**. Jeder am Display kann diese Aktion auslösen. Erst
**Speichern** übernimmt den Entwurf. Die Bedienfreigaben bleiben in HA.
Öffne die Einstellungen erneut, um Änderungen vom Display zu sehen.

Mit **Smart Home → Kopfzeile und Anzeige → Sprachassistent an der Station**
wird die Station zum Sprachsatelliten von Home Assistant, und die Kopfzeile
zeigt neben dem Stift eine Sprechtaste. Standardmäßig ist das ein; schaltest
du es aus, verschwinden Sprechtaste und Assist-Satellit. Ein
Aktivierungswort gibt es nicht: Tippen, sprechen, die Antwort kommt aus dem
Lautsprecher der Station; ein Tipp auf die Leiste bricht ab. Der gewählte
Assistent braucht Spracherkennung und Sprachausgabe; fehlt eine, nennt die
Leiste nach dem Tippen, was fehlt. Jeder am
Display kann den Assistenten ohne Anmeldung nutzen und damit alles, was in
Home Assistant für ihn freigegeben ist. Solange **Neue Entitäten verfügbar machen**
an ist, wie in Home Assistant voreingestellt, gibt Home Assistant neue
Klimageräte, Abdeckungen (auch Garagentore und Tore), Ventilatoren,
Luftbefeuchter, Lichter, Mediaplayer, Szenen, Schalter, To-do-Listen,
Saugroboter und Warmwasserbereiter frei, dazu Binärsensoren für Türen,
Garagentore, Fenster, Öffnungen, Bewegung, Anwesenheit und Schlosszustand sowie
Sensoren für Temperatur, Luftfeuchte, Kohlenmonoxid, Kohlendioxid,
Luftqualitätsindex, PM2,5, PM10 und flüchtige organische Verbindungen. Schlösser, Alarmanlagen, Knöpfe und
Skripte sind nur freigegeben, wenn du sie hinzufügst. Prüfe
**Einstellungen → Sprachassistenten → Verfügbarkeit**, bevor du den
Sprachassistenten eingeschaltet lässt. Das Gesprochene aller, die an der
Station sprechen, auch von Mitbewohnern, Gästen und Kindern, geht an die
Spracherkennung und den Gesprächsdienst des gewählten Assistenten; sag es
ihnen und nutze bevorzugt lokale Dienste. Home Assistant behält Text und
Antworten der letzten Läufe in seiner Assist-Fehlersuche und gesprochene
Antworten im Sprachausgabe-Cache. Fragt der Assistent zurück, öffnet das
Mikrofon nach der Antwort erneut, jeweils höchstens eine Minute. Auch
**Mit Assist sprechen** in Home Assistant, Gespräche und Fragen aus Home
Assistant öffnen das Mikrofon; bei geschlossenem Panel oder offenem
Wandeditor zeigt die Station das nicht an, und **Mit Assist sprechen**
spielt keinen Ton. Das kann jeder HA-Benutzer, der diesen Knopf oder den
Assist-Satelliten bedienen darf, und jede Automation;
`assist_satellite.ask_question` gibt die erkannten Worte zurück. Ist das
nicht gewollt, schalte den Sprachassistenten aus oder beschränke diese
Entitäten. Ein
Klingeln oder ein Gespräch beendet den Assistenten sofort. Details stehen
unter [Voice assistant](smart-home.md#voice-assistant).

Unter **Smart Home → Bearbeiten am Wanddisplay erlauben**
kannst du den Stift in der Kopfzeile ausschalten. Standardmäßig ist er aktiv.
Jeder am Gerät kann dann Entitäten suchen und Bedienelemente hinzufügen.
Schloss- und Alarmfreigaben bleiben in HA. Der Stift öffnet die aktuelle Seite. Ziehe Kacheln im Raster oder Seiten
in der unteren Leiste an ihren neuen Platz. Ziehe eine Kachel auf den
Namen der Zielseite oder auf einen Pfeil oben, um sie in den nächsten
Rasterabschnitt zu verschieben. Ein Tipp auf eine Kachel öffnet
ihre Einstellungen. Über **Auf Seite verschieben** und **Auf Seite kopieren**
erreichst du auch passende Seiten außerhalb der sichtbaren Leiste.
Kopien teilen sich dieselben Kacheleinstellungen. Bei mehr als acht
Seiten kannst du einen Reiter auf den Pfeil neben der Leiste ziehen und
die Zielposition auswählen. Mit **+** im Raster oder oben suchst du Entitäten nach
Namen oder ID oder wählst einen Kartentyp. Die Klimaseite zeigt beispielsweise
Thermostate und Warmwassergeräte. Unten fügt **+** eine Seite hinzu. Der
Papierkorb entfernt nach Bestätigung die aktuelle Seite aus dem Entwurf.
**Auto** kennzeichnet automatisch ergänzte Kacheln. Tippe auf die Kachel
und wähle **Fixieren und bearbeiten**, bevor du sie verschiebst. Bei der
automatischen Alarmseite wird die ganze Liste fixiert. Freigaben bleiben
unverändert.
Tippe beim Schreiben auf einen Vorschlag oder bestätige für die Trefferliste.
Neben den Kacheleinstellungen siehst du die Vorschau. Unter kompakten
Kacheln rücken weitere Kacheln derselben Spalte nach. **Fertig** führt
zur Seite zurück. Erst hier speicherst du alle Änderungen gemeinsam.
Für eine eigene Akzentfarbe gib unter **Inhalt** einen Wert wie `#3388ff` ein.
Markdown bearbeitest du unter **Karte und Bereich → Text bearbeiten**.
Lange Zeilen erscheinen in Abschnitten mit bis zu 96 Zeichen. **Zeile
fortsetzen** und **Neue Zeile** erweitern den Text bis auf 1.024 Zeichen.
Abschnitte mit Zeichen außerhalb des Tastaturumfangs bleiben schreibgeschützt.

Nach **Speichern** und Bestätigung erscheint die geänderte Seite direkt
im offenen Panel. Die Integration bleibt geladen. Ein Ruf oder eine Unterbrechung verwirft ungespeicherte Änderungen.
[Anleitung zum Bearbeiten](smart-home.md#edit-on-the-wall-display).

Ziehe am Wanddisplay die Seiten unten in die gewünschte Reihenfolge.
Mit **+** erstellst du eine eigene Seite oder eine Raumseite aus einem HA-Bereich.
Unten siehst du nur aktive Seiten. Über **+** kannst du fehlende
Standardseiten hinzufügen oder entfernte Seiten wiederherstellen.
Füge einer leeren Standardseite die erste Kachel hinzu.
Der Papierkorb unten entfernt die gewählte Seite. Eigene Seiten werden
beim Speichern gelöscht.

**Energie** übernimmt die Stromquellen aus dem Energie-Dashboard in HA.
Leistungssensoren liefern die aktuellen Wattwerte, Energiezähler die
Tagesbilanz und den stündlichen Hausverbrauch. Unter **Besucher** kannst
du die Anzeige auf verpasste Besuche beschränken. Das Journal bleibt erhalten.
Den Wiedergabemodus änderst du über den Seitenstift unter **Kameras**.

Ein Tipp auf eine Personen- oder Tracker-Kachel zeigt die aktuelle Position
auf einer Karte, wenn eine bekannt ist. Jeder am Display sieht diesen
Standort. Ziehe, um die Karte zu verschieben, oder zoome mit zwei Fingern.
Die Ansicht aktualisiert sich, wenn du die Finger hebst.

Mit dem Stift auf **Energie** oder unter **Energie** in der HA-Seitenliste
wählst du die Startansicht und schaltest einzelne Ansichten an oder aus:
**Übersicht**, **Leistungsprofil**, **Leistungsfluss** und **Bilanz**. Ist die
Startansicht aus, öffnet sich die erste aktive. Mindestens eine bleibt an.
**Leistungsfluss** zeigt Bereichs- und Gerätenamen mit ihren Werten für jeden
am Display. Schalte die Ansicht aus, wenn sie dort nicht erscheinen sollen.

Ziehe die untere Leiste, um weitere Reiter zu sehen. Mit Schwung läuft sie
weiter, eine Berührung hält sie an. Ein Tipp auf einen Reiter öffnet ihn.

Über **Inhalt → Entität wechseln** ersetzt du die Entität auf dieser Seite.
Die Kachel bleibt am selben Platz und verwendet die Einstellungen der neuen Entität.
Gemeinsame Kacheln ändern sich auf allen Seiten. Berechtigungen und
Verknüpfungen auf dem Startbildschirm verwaltest du in den Integrationsoptionen.

- Tippe auf die Temperatur für Wettervorhersage oder Sensorverlauf.
- Wische nach oben für ältere Besuche und nach unten für neuere. Mit Schwung läuft die Übersicht weiter, eine Berührung hält sie an.
  Mit ▶ öffnest du gespeicherte Besuchervideos direkt auf der Karte oder im Vollbild.
  Aufnahmen mit Ton nutzen den freien Innenlautsprecher. Stopp führt zurück zum Foto.
- Öffne eine Kamera für das Vollbild. Mit Zurück beendest du diese Ansicht.
  Ein anderer Betrachter kann die Quelle weiterhin offen halten.
- Für geringe Last lass regelmäßige Kameravorschauen aus. Wähle bei
  hochauflösenden Kameras möglichst einen kleineren Videostream.

## Speicher und Rückbau

HA startet den Agenten im RAM. Ein Neustart der Station verwirft Änderungen
in der geschützten Kopie. WLAN, Protokolle und Besucheraufnahmen liegen
standardmäßig auf dem Gerätespeicher. [Speicheroptionen](1-setup.md#what-stays-on-the-device)
gelten beim nächsten Neuaufbau nach einem Stationsneustart.

Für ein Update beende Gespräche und Livebilder, sichere HA und ersetze das
gesamte Paket. Starte HA neu. Bei Problemen kannst du die vorherige
HA-Sicherung wiederherstellen. Um den Agenten zu entfernen und den
Eintrag zu deaktivieren,
deaktiviere weitere HA-Instanzen für dieselbe Station und wähle
**System und Wartung → RAM-Modus beenden**. Kontrolliere das Ergebnis.
Der Schutz bleibt bis zum manuellen Neustart der Station erhalten.

## Diagnose

Lade über das Menü des Integrationseintrags die Diagnose herunter.
Unter `data.session.outdoor_calls` stehen die letzten acht abgeschlossenen
Türrufe seit dem Verbindungsaufbau. `confirmed` steht für eine in HA
bestätigte Annahme. `inferred` bezeichnet die aus mehreren Signalen
abgeleitete Annahme in der App oder am Display. Ein leeres Feld lässt die
Quelle offen. Sichere die Diagnose vor einem Neustart.

## Seiten, Aktionen und Diagnose

Unter **Smart Home → Seiten auf dem Display** verschiebst
du auch Räume, Energie und Besucher. Klappe den jeweiligen Abschnitt auf,
um die Kacheln zu ändern. Bei Räumen siehst du auch automatisch ergänzte Kacheln.
Über **Fertig** übernimmst du alle Änderungen gemeinsam.

- **Treppenlichtdauer** unter den Ereignisfiltern setzt eine Schätzung in
  Sekunden. Null schaltet sie aus. Die Karte zählt nach jeder erkannten
  Betätigung lokal herunter. Das ist keine Rückmeldung der Lampe.
- **Smart-Home-Nachricht** über `notify.send_message` weckt das freie Panel
  und zeigt 1 bis 48 Zeichen für zwölf Sekunden.
- Beim Klingeln prüft `bticino_c3x2.unlock_call` die Ruf-ID, Außenstelle
  und Türtaste. Die Aktion öffnet die echte Tür.
- `start_live_view` und `stop_live_view` halten das Bild für weitere
  Zuschauer offen. `start_home_call` und `stop_home_call` rufen die
  Innenstation ohne Mikrofon an. Beide Startaktionen laufen standardmäßig
  30 Sekunden, mit `duration_seconds` zwischen 1 und 600 Sekunden.
- Die Integrationsdiagnose enthält `media_readiness`. Die optionale
  WebRTC-Statistik in der Karte zeigt den Empfang im Browser. Das
  Debugprotokoll vergleicht höchstens alle zehn Minuten die Zahl der Tasks und
  Python-Objekte der Integration.

## Rechtliches

Unabhängiges Community-Projekt ohne Verbindung zu BTicino, Legrand, Netatmo,
Home Assistant, Nabu Casa, OpenAI oder Anthropic. Das Projekt liefert keine Firmware,
APKs oder Herstellerdateien und rootet keine Station.

Die Nutzung erfolgt auf eigenes Risiko. Die Integration führt eigene Software
auf der Innenstation aus. Das kann Garantie oder Support des Herstellers
berühren. Rufe, Türöffner und Display können bei Einrichtung, Updates und
Fehlern unterbrochen werden. Kommen die Rufdienste der Station nach etwa drei
Minuten nicht zurück, startet der Installer die Station neu; dabei geht alles
im RAM verloren. Verlasse dich nicht allein darauf, um eine Tür zu öffnen oder
erreichbar zu sein.

Lizenz: Apache 2.0 ohne Gewährleistung und Haftung (Abschnitte 7 und 8).
Entwickelt mit KI-Unterstützung, unter anderem Codex und Claude. Die Kamerabilder in den
Karten-Screenshots der README sind KI-generiert. Siehe
[Rechtliche Hinweise](../legal.md) und [Sicherheit](../../SECURITY.md).
