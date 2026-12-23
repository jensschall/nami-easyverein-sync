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
| `test_app.py` | Tests der Oberfläche und ihrer Abläufe |
| `test_nami_service.py` | Tests des NaMi-Dienstes |
| `test_easyverein_service.py` | Tests des easyVerein-Dienstes |
| `test_einstellungen.py` | Tests der lokalen Einstellungsdatei |
| `pyproject.toml` | Projektmetadaten und direkte Abhängigkeiten |
| `uv.lock` | Reproduzierbare Abhängigkeitsversionen |
| `.github/workflows/tests.yml` | Automatischer Testlauf bei Pushes und Pull Requests |

## Architektur und wichtige Entscheidungen

- `app.py` koordiniert die Oberfläche und ruft die beiden getrennten
  Dienstmodule auf. Netzwerkabrufe laufen in Hintergrund-Threads; Ergebnisse
  werden über Queues an den Tkinter-Hauptthread zurückgegeben. Tkinter-Widgets
  dürfen nicht direkt aus Hintergrund-Threads verändert werden.
- `nami_service.py` nutzt PyNaMi. Der Abruf verarbeitet Seiten und lädt
  zusätzliche Angaben wie Beitragsart und aktive Tätigkeiten.
- `easyverein_service.py` fragt die easyVerein-API lesend ab. Antworten und
  Folgeseiten-Links werden geprüft; unerwartete Daten führen zu einem
  `EasyVereinFehler`.
- Es gibt keinen Schreib- oder Synchronisationslauf zwischen den Systemen.
  Das Programm liest Mitgliedsdaten und ermittelt daraus einen Status.
- Zugangsdaten liegen im Windows-Anmeldeinformationsspeicher. Eine `.env`-Datei
  oder weitere Umgebungsvariablen sind für den Betrieb nicht erforderlich.
- Feldname und optionale Gruppenzuordnungen stehen ohne Zugangsdaten in der
  Git-ignorierten `einstellungen.json` im Projektverzeichnis. Pro Stufe werden
  Gruppen-ID und -Name gespeichert; die Zuordnungen werden derzeit nicht für
  einen Abgleich verwendet. Fehlt die Datei, gelten Standardwerte; beschädigte
  oder ungültige Einstellungen werden als Fehler gemeldet.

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
