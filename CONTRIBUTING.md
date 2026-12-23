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
eingerichteten `.venv`.

## Projektstruktur

| Datei | Verantwortung |
| --- | --- |
| `app.py` | Tkinter-Oberfläche, Filter, Tabellen, Details und Bedienungsrückmeldungen |
| `nami_service.py` | NaMi-Zugangsdaten, Abruf und Normalisierung der Mitglieds- und Tätigkeitsdaten |
| `easyverein_service.py` | easyVerein-API, Validierung der Antworten und Abgleichstatus |
| `einstellungen.py` | Projektlokale Einstellungen und Stufenzuordnungen ohne Zugangsdaten |
| `vergleich.py` | Lesender Vergleich der Mitgliedsdaten und Stufenzuordnungen |
| `test_app.py` | Tests der Oberfläche und ihrer Abläufe |
| `test_nami_service.py` | Tests des NaMi-Dienstes |
| `test_easyverein_service.py` | Tests des easyVerein-Dienstes |
| `test_einstellungen.py` | Tests der lokalen Einstellungsdatei |
| `test_vergleich.py` | Tests des fachlichen Datenvergleichs |
| `pyproject.toml` | Projektmetadaten und direkte Abhängigkeiten |
| `uv.lock` | Reproduzierbare Abhängigkeitsversionen |
| `.github/workflows/tests.yml` | Automatischer Testlauf bei Pushes und Pull Requests |

## Architektur und wichtige Entscheidungen

- `app.py` koordiniert die Oberfläche und ruft die beiden getrennten
  Dienstmodule auf. Netzwerkabrufe laufen in Hintergrund-Threads; Ergebnisse
  werden über Queues an den Tkinter-Hauptthread zurückgegeben. Tkinter-Widgets
  dürfen nicht direkt aus Hintergrund-Threads verändert werden. Der Anlagedialog
  bleibt bei Vorprüfungsfehlern geöffnet; nach einem unklaren Schreibversuch
  lässt er keine erneute Übertragung zu.
- `nami_service.py` nutzt PyNaMi. Der Abruf verarbeitet Seiten und lädt
  zusätzliche Angaben wie Beitragsart und aktive Tätigkeiten. Eine
  Fortschrittsmeldung enthält nur die Anzahl vollständig verarbeiteter
  Mitglieder und die Gesamtzahl. Der Dienst kann über einen optionalen Callback
  aggregierte Anfrageanzahlen und -zeiten bereitstellen; die Oberfläche zeigt
  diese Messung nicht an. Aufgetretene Fehler bleiben Fehler.
- `easyverein_service.py` fragt die easyVerein-API ab. Antworten und
  Folgeseiten-Links werden geprüft; unerwartete Daten führen zu einem
  `EasyVereinFehler`. Persönliche Vergleichsdaten werden nur für eindeutig
  zugeordnete aktive NaMi-Mitglieder angefordert.
- `vergleich.py` unterscheidet bekannte leere Werte von nicht verfügbaren
  Angaben und berechnet Feld- und Gesamtstatus unabhängig von der Oberfläche.
- Der Vergleich ist lesend. Die gesonderte Einzelanlage schreibt erst nach
  Bestätigung in easyVerein; NaMi bleibt unverändert. Die Anlage prüft
  Dubletten unmittelbar vor dem Schreiben und behandelt die API-Schritte
  nicht als atomare Transaktion. Bei Teilfehlern sind keine automatischen
  Wiederholungen oder Löschungen zulässig.
- Zugangsdaten liegen im Windows-Anmeldeinformationsspeicher. Eine `.env`-Datei
  oder weitere Umgebungsvariablen sind für den Betrieb nicht erforderlich.
- Feldname und optionale Gruppenzuordnungen stehen ohne Zugangsdaten in der
  Git-ignorierten `einstellungen.json` im Projektverzeichnis. Pro Stufe werden
  Gruppen-ID und -Name gespeichert; die Zuordnungen dienen dem lesenden
  Stufenvergleich und als Anlagevorschlag. Fehlt die Datei, gelten Standardwerte; beschädigte oder
  ungültige Einstellungen werden als Fehler gemeldet.

## Abhängigkeiten und Konfiguration

Direkte Abhängigkeiten werden in `pyproject.toml` gepflegt; `uv.lock` hält die
aufgelösten Versionen fest. Nach Änderungen an Abhängigkeiten `uv lock`
ausführen und beide Dateien gemeinsam prüfen. Eine zusätzliche
`requirements.txt` wird nicht benötigt.

PyNaMi ist auf einen konkreten Git-Commit festgelegt, damit Installationen
reproduzierbar bleiben. Zugangsdaten oder echte Mitgliedsdaten gehören weder in
Quellcode noch in Tests oder Pull-Request-Beispiele. `.env`-Dateien werden
bereits durch `.gitignore` ausgeschlossen, sind aber keine Projektkonfiguration.

## Tests und Qualitätssicherung

Die Tests verwenden `unittest` und lassen sich mit diesem Befehl ausführen:

```powershell
uv run python -m unittest discover -v
```

GitHub Actions führt denselben Testlauf unter Windows mit Python 3.11 bei
Pushes und Pull Requests aus. Für Änderungen an einem Dienst sollten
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
