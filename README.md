# NaMi-easyVerein-Sync

NaMi-easyVerein-Sync ist ein Windows-Programm, mit dem sich Mitglieder aus der
DPSG-Mitgliederverwaltung NaMi anzeigen und ihre DPSG-Mitgliedsnummern mit
Mitgliedschaften in easyVerein abgleichen lassen.

Der Abgleich ist **nur lesend**: Das Programm verändert weder NaMi noch
easyVerein und überträgt keine Daten zwischen den Systemen.

## Für wen und wofür?

Die Deutsche Pfadfinder*innenschaft Sankt Georg (DPSG) ist ein katholischer
Pfadfinder*innenverband. Ihre Mitglieder sind in lokalen Stämmen und
Altersstufen wie Wölflings-, Jungpfadfinder-, Pfadfinder- und Roverstufe
organisiert. Mehr über den Verband steht auf der
[DPSG-Website](https://dpsg.de/de/die-dpsg).

NaMi ist die Mitgliederverwaltung der DPSG. Das Programm zeigt die aus NaMi
abgerufenen Mitgliedsdaten übersichtlich an und hilft dabei, den Bestand mit
easyVerein abzugleichen.

## Funktionen

- Mitglieder aus der eigenen NaMi-Gruppierung laden und in einer Tabelle
  anzeigen.
- Nach Name und easyVerein-Abgleichstatus filtern; weitere Filter für NaMi-Stufe,
  NaMi-Status und Beitragsart bei Bedarf einblenden.
- Zu einem ausgewählten Mitglied die abgerufenen NaMi-Angaben ansehen, darunter
  Mitgliedsnummer, Name, Geburtsdatum, Stufen, Beitragsart und Adresse.
- Optional anhand des individuellen easyVerein-Felds `DPSG Mitglieds-Nr.`
  abgleichen.
- Fehlende oder nicht eindeutig zuordenbare easyVerein-Feldwerte gesondert
  anzeigen.

In der Tabelle stammen die Mitgliedsdaten aus NaMi. easyVerein liefert für die
Übersicht ausschließlich den Abgleichstatus; persönliche easyVerein-Daten wie
Name oder Adresse werden nicht angezeigt.

## easyVerein-Status verstehen

| Status | Bedeutung |
| --- | --- |
| Aktive Mitgliedschaft gefunden | Eine passende aktive Mitgliedschaft wurde gefunden. |
| Keine aktive Mitgliedschaft gefunden | Für die Nummer wurde keine aktive Mitgliedschaft gefunden. Das ist keine Freigabe zur Neuanlage. |
| Mehrere Treffer | Mehrere aktive Mitgliedschaften verwenden dieselbe Nummer. |
| Status nicht feststellbar | Der Treffer hat kein auswertbares Eintrittsdatum oder eine Feldzuordnung hat keine lesbare Mitgliedsreferenz. |
| Noch nicht geprüft | Für ein aktives NaMi-Mitglied mit Nummer liegt noch kein erfolgreicher Abgleich vor. |
| Mitgliedsnummer fehlt | Dem aktiven NaMi-Mitglied fehlt eine Nummer für den Abgleich. |
| Nicht abgeglichen (inaktiv) | Das NaMi-Mitglied ist inaktiv und wird nicht abgeglichen. |

Fehler beim Abruf werden nicht als „Keine aktive Mitgliedschaft gefunden“
gewertet. Die Übersichts-Kennzahlen beziehen sich auf aktive NaMi-Mitglieder
und den letzten erfolgreichen Abgleich.

## Voraussetzungen und Start

Das Programm ist für Windows vorgesehen. Benötigt werden Python 3.11 oder neuer,
`uv`, Git, eine Internetverbindung und ein berechtigter NaMi-Zugang. Für den
optionalen Abgleich wird zusätzlich ein easyVerein-API-Schlüssel benötigt.

1. Das Projektverzeichnis öffnen und einmalig die Umgebung einrichten:

   ```powershell
   uv sync
   ```

2. Das Programm per Doppelklick auf `start-nami-easyverein-sync.bat` starten.

Alternativ lässt es sich mit `uv run python app.py` starten.

## Zugangsdaten und Datenschutz

NaMi-Zugangsdaten und der easyVerein-API-Schlüssel werden über die
Windows-Anmeldeinformationsverwaltung des angemeldeten Benutzers gespeichert.
Sie werden nicht in der Projektdatei abgelegt. Der angezeigte Speicherstatus
bestätigt nicht, dass die Zugangsdaten noch gültig sind.

Der easyVerein-Abgleich ist optional. Er benötigt ein individuelles
Mitgliederfeld mit dem exakten Namen `DPSG Mitglieds-Nr.` sowie einen API-Schlüssel
mit Leserechten für Mitglieder und individuelle Mitgliederfelder. Die
Mitgliedsnummern werden als Text verglichen; führende Nullen bleiben daher
erhalten. Das Programm erstellt keine Mitglieder und exportiert keine Dateien.

Die geladenen NaMi-Daten bleiben bis zum Schließen des Programms im
Arbeitsspeicher. easyVerein-Daten werden nur für den Abgleich abgerufen und
nicht lokal gespeichert. Verwende das Programm ausschließlich für Daten, auf
die du zugriffsberechtigt bist.

## Lizenz

Der Quellcode dieses Projekts steht unter der MIT-Lizenz; die Bedingungen stehen
in [`LICENSE`](LICENSE). Abhängigkeiten haben eigene Lizenzbedingungen.
Insbesondere ist PyNaMi laut seinem Repository unter GPL-3.0 lizenziert. Vor
einer Weitergabe des Programms sollten die Lizenzbedingungen aller
Abhängigkeiten geprüft werden.
