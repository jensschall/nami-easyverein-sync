# Entwicklung und Beiträge

Diese Datei beschreibt die technische Einrichtung, den Aufbau und die
Entwicklungsabläufe des Projekts. Informationen zur Bedienung stehen in der
[README](README.adoc).

## Voraussetzungen

- Windows
- Python 3.11 oder neuer
- [uv](https://docs.astral.sh/uv/)
- Git und Internetzugang (PyNaMi wird aus einem Git-Repository bezogen)

## Lokales Setup

Im Projektverzeichnis:

```powershell
uv sync
uv run python app.py
```

Alternativ startet `start-nami-easyverein-sync.bat` die Anwendung aus der
eingerichteten `.venv`. Der Paketstart ist mit
`uv run python -m nami_easyverein_sync` möglich.

## Projektstruktur

| Datei | Verantwortung |
| --- | --- |
| `app.py` | Kompatibilitätsstarter für den bisherigen Aufruf |
| `nami_easyverein_sync/__main__.py` | Einstiegspunkt für den Paketstart |
| `nami_easyverein_sync/oberflaeche/fenster.py` | Hauptfenster, Filter, Tabellen und Bedienungsrückmeldungen |
| `nami_easyverein_sync/oberflaeche/dialoge.py` | Dialoge für Anlage, Änderungen und Einstellungen |
| `nami_easyverein_sync/oberflaeche/hilfen.py` | Gemeinsame Hilfen für Fenster und Dialoge |
| `nami_easyverein_sync/nami_service.py` | NaMi-Zugangsdaten, Abruf und Aktualisierung von Mitgliedsdaten |
| `nami_easyverein_sync/easyverein_service.py` | easyVerein-API, Validierung der Antworten und Abgleichstatus |
| `nami_easyverein_sync/aenderungen.py` | Prüfung, Koordination und Nachkontrolle ausgewählter Änderungen |
| `nami_easyverein_sync/einstellungen.py` | Projektlokale Einstellungen und Stufenzuordnungen ohne Zugangsdaten |
| `nami_easyverein_sync/vergleich.py` | Lesender Vergleich der Mitgliedsdaten und Stufenzuordnungen |
| `tests/` | Tests für Oberfläche, Dienste, Einstellungen, Vergleich und Startwege |
| `pyproject.toml` | Projektmetadaten und direkte Abhängigkeiten |
| `uv.lock` | Reproduzierbare Abhängigkeitsversionen |
| `.github/workflows/tests.yml` | Automatischer Testlauf bei Pushes und Pull Requests |

## Architektur und wichtige Entscheidungen

- `oberflaeche/fenster.py` koordiniert die Oberfläche und ruft die beiden getrennten
  Dienstmodule auf. Netzwerkabrufe laufen in Hintergrund-Threads; Ergebnisse
  werden über Queues an den Tkinter-Hauptthread zurückgegeben. Tkinter-Widgets
  dürfen nicht direkt aus Hintergrund-Threads verändert werden. Der Anlagedialog
  bleibt bei Vorprüfungsfehlern geöffnet; nach einem unklaren Schreibversuch
  lässt er keine erneute Übertragung zu.
- `nami_service.py` nutzt PyNaMi. Der Abruf verarbeitet alle Suchseiten und lädt
  zusätzliche Angaben wie Beitragsart und aktive Tätigkeiten nur für aktive
  Mitglieder. Doppelte Nummern werden auch anhand inaktiver Suchtreffer erkannt,
  ohne deren Detaildaten zu laden. Eine
  Fortschrittsmeldung enthält nur die Anzahl vollständig verarbeiteter
  Mitglieder und die Gesamtzahl. Der Dienst kann über einen optionalen Callback
  aggregierte Anfrageanzahlen und -zeiten bereitstellen; die Oberfläche zeigt
  diese Messung nicht an. Aufgetretene Fehler bleiben Fehler. Für Änderungen
  wird der vollständige Datensatz unmittelbar vor dem `PUT` erneut geladen;
  nur ausgewählte Attribute werden im PyNaMi-Modell geändert. Lokale
  Schemaerweiterungen erlauben das Lesen leerer Datumsfelder.
  Für den Änderungsdialog werden weiterhin alle Suchseiten auf Dubletten
  geprüft, Detail- und Tätigkeitsdaten aber nur für die gewählte Nummer geladen.
- `easyverein_service.py` fragt die easyVerein-API ab. Antworten und
  Folgeseiten-Links werden geprüft; unerwartete Daten führen zu einem
  `EasyVereinFehler`. Persönliche Vergleichsdaten werden nur für eindeutig
  zugeordnete aktive NaMi-Mitglieder angefordert. `mitgliedsgruppen_laden`
  liest aktuelle Gruppen eines einzelnen Mitglieds einschließlich ihrer
  Zuordnungs-IDs. Kontaktänderungen setzen eine eindeutige Zuordnung zu den
  für den API-Schlüssel sichtbaren Mitgliedern voraus.
- `vergleich.py` unterscheidet bekannte leere Werte von nicht verfügbaren
  Angaben und berechnet Feld- und Gesamtstatus unabhängig von der Oberfläche.
  Bei NaMi-Leitern wird ausschließlich die konfigurierte Leitergruppe statt
  der Altersstufen verglichen. Die Leiterzuordnung ist optional; ältere
  Einstellungsdateien bleiben lesbar.
- Der Vergleich ist lesend. Die gesonderten Dialoge schreiben erst nach
  ausdrücklicher Bestätigung. `aenderungen.py` prüft die Momentaufnahme erneut,
  führt ausgewählte Schritte aus und liest nach erfolgreichen Schreibschritten
  beide Systeme zur Nachkontrolle. Bei einem Schreibfehler wird der Ablauf
  abgebrochen; nach dem Schließen des Dialogs wird ein erneutes Laden versucht.
  Die Einzelanlage prüft Dubletten vor dem Schreiben. Beide Abläufe behandeln
  API-Schritte nicht als atomare Transaktion. Bei Teilfehlern sind keine
  automatischen Wiederholungen oder Rücknahmen zulässig.
- Zugangsdaten liegen im Windows-Anmeldeinformationsspeicher. Eine `.env`-Datei
  oder weitere Umgebungsvariablen sind für den Betrieb nicht erforderlich.
- Feldname und optionale Gruppenzuordnungen stehen ohne Zugangsdaten in der
  Git-ignorierten `einstellungen.json`. Bei `uv sync` liegt sie im
  Projektverzeichnis, bei der in der README beschriebenen nicht-editierbaren
  Installation mit `pip install .` unter `.venv\Lib\site-packages`. Beim Wechsel
  des Installationswegs müssen bestehende Einstellungen gegebenenfalls an den
  anderen Speicherort kopiert werden. Pro Altersstufe beziehungsweise für
  Leiter werden Gruppen-ID und -Name gespeichert; die Zuordnungen dienen dem
  lesenden Gruppenvergleich, Altersstufen zusätzlich als Anlagevorschlag. Fehlt
  die Datei, gelten Standardwerte; beschädigte oder ungültige Einstellungen
  werden als Fehler gemeldet.

## Abhängigkeiten und Konfiguration

Direkte Abhängigkeiten werden in `pyproject.toml` gepflegt; `uv.lock` hält die
aufgelösten Versionen fest. Nach Änderungen an Abhängigkeiten `uv lock`
ausführen und beide Dateien gemeinsam prüfen. Eine zusätzliche
`requirements.txt` wird nicht benötigt. Der alternative Installationsweg mit
`pip install .` berücksichtigt `uv.lock` nicht und kann andere Versionen
auflösen; für reproduzierbare Installationen `uv sync --locked` verwenden.

PyNaMi ist auf einen konkreten Git-Commit festgelegt, damit Installationen
reproduzierbar bleiben. Den Upstream-Stand zusätzlich manuell prüfen, bis ein
Dependabot-Update für diese Git-Abhängigkeit erfolgreich verifiziert wurde.
Die verwendete marshmallow-Version 3 erhält seit April 2026 keine
Sicherheitsupdates mehr. Ein isolierter Test mit marshmallow 4 scheitert beim
Import von PyNaMi, weil dessen `SearchSchema` den entfernten Feldparameter
`default` verwendet. Vor einer Migration muss eine kompatible PyNaMi-Version
verfügbar sein und mit den Projekttests geprüft werden.

Nach Übernahme der Dependabot-Konfiguration in den Standardbranch werden
wöchentlich direkte und indirekte uv-Abhängigkeiten sowie GitHub Actions
geprüft. Update-Pull-Requests einschließlich Lockdatei und Testlauf prüfen und
manuell zusammenführen. Sicherheitswarnungen und automatische
Sicherheitsupdates müssen zusätzlich in den GitHub-Repository-Einstellungen
aktiviert sein. Zugangsdaten oder echte Mitgliedsdaten gehören weder in
Quellcode noch in Tests oder Pull-Request-Beispiele. `.env`-Dateien werden
bereits durch `.gitignore` ausgeschlossen, sind aber keine Projektkonfiguration.

## Tests und Qualitätssicherung

Die Tests verwenden `unittest` und lassen sich mit diesem Befehl ausführen:

```powershell
uv run python -m unittest discover -s tests -v
```

GitHub Actions führt denselben Testlauf unter Windows mit Python 3.11 bei
Pushes und Pull Requests aus und prüft mit `--locked`, dass die Lockdatei zu
den Projektmetadaten passt. Für Änderungen an einem Dienst sollten
insbesondere die Tests des betroffenen Dienstes ergänzt oder ausgeführt werden.
Die Tests ersetzen API- und Zugangsdatenzugriffe durch Testdoubles. Die
Oberflächentests benötigen eine verfügbare Tk-Oberfläche und werden andernfalls
übersprungen.

Vor einem Beitrag:

1. Änderungen eng auf den gewünschten Zweck begrenzen.
2. Für geändertes Verhalten einen Test mit repräsentativen Randfällen ergänzen.
3. Die vollständige Testsuite ausführen.
4. `git diff --check` ausführen und prüfen, dass keine Zugangsdaten oder
   persönlichen Mitgliedsdaten enthalten sind.

Öffentliche Service-Funktionen sollen klare Typannotationen und kurze
Docstrings besitzen. Ungültige Antworten oder Zugangsdaten sollen explizit
gemeldet werden; Fehler dürfen nicht stillschweigend in erfolgreiche oder
leere Ergebnisse umgewandelt werden.
