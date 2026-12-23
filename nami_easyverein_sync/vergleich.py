from collections import Counter
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from .easyverein_service import EasyVereinMitglied
from .einstellungen import STUFEN, Gruppe
from .nami_service import Mitglied


class VergleichStatus(StrEnum):
    GLEICH = "Stimmen überein"
    ABWEICHUNG = "Abweichungen"
    UNVOLLSTAENDIG = "Nicht vollständig prüfbar"
    NICHT_VERGLICHEN = "Nicht verglichen"


@dataclass(frozen=True)
class Feldvergleich:
    titel: str
    nami: str
    easyverein: str
    ergebnis: str
    grund: str = ""


@dataclass(frozen=True)
class Datenvergleich:
    felder: tuple[Feldvergleich, ...] = ()
    grund: str = ""

    @property
    def hat_abweichungen(self) -> bool:
        return any(feld.ergebnis == "Abweichung" for feld in self.felder)

    @property
    def unvollstaendig(self) -> bool:
        return (not self.felder or bool(self.grund)
                or any(feld.ergebnis == "Nicht prüfbar" for feld in self.felder))

    @property
    def status(self) -> str:
        if self.hat_abweichungen and self.unvollstaendig:
            return f"{VergleichStatus.ABWEICHUNG}; {VergleichStatus.UNVOLLSTAENDIG}"
        if self.hat_abweichungen:
            return VergleichStatus.ABWEICHUNG.value
        if self.unvollstaendig:
            return VergleichStatus.UNVOLLSTAENDIG.value
        return VergleichStatus.GLEICH.value


def _anzeigen(wert: str | date | None, bekannt: bool) -> str:
    if not bekannt:
        return "Nicht verfügbar"
    if wert is None or wert == "":
        return "(leer)"
    return wert.strftime("%d.%m.%Y") if isinstance(wert, date) else wert


def _feldvergleich(
    titel: str, nami: str | date | None, easy: str | date | None,
    nami_bekannt: bool = True, easy_bekannt: bool = True,
) -> Feldvergleich:
    if isinstance(nami, str):
        nami = nami.strip()
    if isinstance(easy, str):
        easy = easy.strip()
    ergebnis = (
        "Nicht prüfbar" if not nami_bekannt or not easy_bekannt
        else "Gleich" if nami == easy else "Abweichung"
    )
    grund = "Der Wert wurde nicht vollständig bereitgestellt." if ergebnis == "Nicht prüfbar" else ""
    return Feldvergleich(
        titel, _anzeigen(nami, nami_bekannt), _anzeigen(easy, easy_bekannt), ergebnis, grund
    )


def daten_vergleichen(
    nami: Mitglied, easy: EasyVereinMitglied, zuordnungen: dict[str, Gruppe],
    nicht_lesbare_gruppen: frozenset[int] = frozenset(),
) -> Datenvergleich:
    """Vergleicht Mitgliedsdaten und relevante Altersstufen beziehungsweise Leitung."""
    namen = (
        ("vorname", "Vorname"), ("nachname", "Nachname"), ("geburtsdatum", "Geburtsdatum"),
        ("strasse", "Straße und Hausnummer"), ("plz", "Postleitzahl"), ("ort", "Ort"),
        ("eintrittsdatum", "Eintrittsdatum"),
    )
    felder = [
        _feldvergleich(
            titel, getattr(nami, feld), getattr(easy, feld),
            feld not in nami.unbekannte_felder, feld not in easy.unbekannte_felder,
        )
        for feld, titel in namen
    ]
    varianten = {stufe.casefold(): stufe for stufe in STUFEN}
    varianten["wölflinge"] = "Wölfling"
    leiter = nami.leiter or any(
        wert.strip().casefold() == "leiter" for wert in (nami.stufe, *nami.aktive_stufen)
    )
    stufen = set()
    unbekannte_stufen = []
    for wert in (nami.stufe, *nami.aktive_stufen):
        wert = wert.strip()
        if not wert or wert.casefold() == "leiter":
            continue
        if wert.casefold() in varianten:
            stufen.add(varianten[wert.casefold()])
        else:
            unbekannte_stufen.append(wert)
    if leiter:
        stufen.add("Leiter")
    elif unbekannte_stufen:
        felder.append(Feldvergleich(
            "Unbekannte NaMi-Stufe", ", ".join(dict.fromkeys(unbekannte_stufen)),
            "Nicht verfügbar", "Nicht prüfbar",
            "Die NaMi-Stufe ist keiner bekannten Altersstufe zugeordnet.",
        ))
    gruppen_anzahl = Counter(gruppe.id for gruppe in zuordnungen.values())
    for stufe in (("Leiter",) if leiter else STUFEN):
        gruppe = zuordnungen.get(stufe)
        nami_bekannt = (
            stufe in stufen
            or ("aktive_stufen" not in nami.unbekannte_felder and not unbekannte_stufen)
        )
        if gruppe is None:
            grund = "Keine Gruppe zugeordnet. Bitte die Einstellungen prüfen."
        elif gruppen_anzahl[gruppe.id] > 1:
            grund = "Die Gruppe ist mehreren Stufen zugeordnet. Bitte die Einstellungen prüfen."
        elif gruppe.id in nicht_lesbare_gruppen:
            grund = "Die zugeordnete Gruppe ist nicht lesbar. Bitte die Einstellungen prüfen."
        elif easy.gruppen_ids is None:
            grund = "Die easyVerein-Gruppen sind nicht lesbar."
        else:
            grund = ""
        if grund:
            felder.append(Feldvergleich(
                f"Stufe: {stufe}", "Ja" if stufe in stufen else (
                    "Nein" if nami_bekannt else "Nicht verfügbar"
                ), "Nicht verfügbar", "Nicht prüfbar", grund,
            ))
        else:
            assert gruppe is not None and easy.gruppen_ids is not None
            vergleich = _feldvergleich(
                f"Stufe: {stufe}", "Ja" if stufe in stufen else "Nein",
                "Ja" if gruppe.id in easy.gruppen_ids else "Nein", nami_bekannt,
            )
            felder.append(vergleich)
    return Datenvergleich(tuple(felder))
