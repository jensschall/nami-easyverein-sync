import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path


PFAD = Path(__file__).resolve().parent.parent / "einstellungen.json"
STANDARD_FELD = "DPSG Mitglieds-Nr."
STUFEN = ("Wölfling", "Jungpfadfinder", "Pfadfinder", "Rover")
GRUPPEN_ZUORDNUNGEN = (*STUFEN, "Leiter")


@dataclass(frozen=True)
class Gruppe:
    id: int
    name: str


@dataclass(frozen=True)
class Einstellungen:
    feldname: str = STANDARD_FELD
    gruppen: dict[str, Gruppe] = field(default_factory=dict)


def _pruefen(daten: object) -> Einstellungen:
    if not isinstance(daten, dict) or set(daten) != {"feldname", "gruppen"}:
        raise ValueError("Die Einstellungsdatei hat ein ungültiges Format.")
    feldname = daten["feldname"]
    gruppen = daten["gruppen"]
    if not isinstance(feldname, str) or not feldname.strip() or feldname != feldname.strip():
        raise ValueError("Der Name des Mitgliedsnummernfelds ist ungültig.")
    if not isinstance(gruppen, dict) or not set(gruppen).issubset(GRUPPEN_ZUORDNUNGEN):
        raise ValueError("Die Stufenzuordnung ist ungültig.")
    ergebnis = {}
    for stufe, gruppe in gruppen.items():
        if (not isinstance(gruppe, dict) or set(gruppe) != {"id", "name"}
                or type(gruppe["id"]) is not int or gruppe["id"] <= 0
                or not isinstance(gruppe["name"], str) or not gruppe["name"].strip()):
            raise ValueError("Eine Gruppenzuordnung ist ungültig.")
        ergebnis[stufe] = Gruppe(gruppe["id"], gruppe["name"])
    return Einstellungen(feldname, ergebnis)


def laden(pfad: Path | None = None) -> Einstellungen:
    """Lädt lokale Einstellungen oder die Standardwerte bei fehlender Datei."""
    try:
        with (pfad or PFAD).open(encoding="utf-8") as datei:
            return _pruefen(json.load(datei))
    except FileNotFoundError:
        return Einstellungen()


def speichern(einstellungen: Einstellungen, pfad: Path | None = None) -> None:
    """Speichert gültige Einstellungen atomar ohne Zugangsdaten."""
    daten = asdict(einstellungen)
    _pruefen(daten)
    ziel = pfad or PFAD
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=ziel.parent, delete=False, suffix=".tmp"
        ) as datei:
            temp = Path(datei.name)
            json.dump(daten, datei, ensure_ascii=False, indent=2)
            datei.write("\n")
        os.replace(temp, ziel)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()
