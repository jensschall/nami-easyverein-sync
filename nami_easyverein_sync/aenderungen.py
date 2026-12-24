from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from .api_daten import Schreibbeobachter
from .easyverein_service import (
    AktuelleGruppenzuordnung, EasyVereinMitglied, EasyVereinStatus,
    einzelmitglied_laden, kontakt_eindeutig_pruefen, mitgliedsaenderungen_schreiben,
    mitgliedsgruppen_laden, mitgliedsnummern_laden,
)
from .einstellungen import Einstellungen
from .nami_service import Mitglied, mitglieder_laden, mitglied_aktualisieren
from .vergleich import daten_vergleichen


FELDER = (
    ("vorname", "Vorname"), ("nachname", "Nachname"), ("geburtsdatum", "Geburtsdatum"),
    ("strasse", "Straße und Hausnummer"), ("plz", "Postleitzahl"), ("ort", "Ort"),
    ("eintrittsdatum", "Eintrittsdatum / Vereinsbeitritt"),
)
FELDNAMEN = dict(FELDER)


@dataclass(frozen=True)
class Momentaufnahme:
    nami: Mitglied
    easy: EasyVereinMitglied
    gruppen: tuple[AktuelleGruppenzuordnung, ...]
    nicht_lesbare_gruppen: frozenset[int] = frozenset()


@dataclass(frozen=True)
class Feldaenderung:
    feld: str
    wert: str | date | None
    nami: bool
    easy: bool


@dataclass(frozen=True)
class Auswahl:
    felder: tuple[Feldaenderung, ...] = ()
    entfernen: tuple[int, ...] = ()
    hinzufuegen: tuple[int, ...] = ()


class Schreibfehler(Exception):
    """Ein Schreibversuch ist fehlgeschlagen oder konnte nicht bestätigt werden."""

    def __init__(self, meldung: str, abgeschlossen: tuple[str, ...] = ()):
        super().__init__(meldung)
        self.abgeschlossen = abgeschlossen


def _nami_eindeutig(mitglieder: list[Mitglied], nummer: str) -> Mitglied:
    passende = [mitglied for mitglied in mitglieder if mitglied.nummer == nummer]
    if len(passende) != 1 or type(passende[0].id) is not int or passende[0].id <= 0:
        raise ValueError("Das NaMi-Mitglied ist nicht eindeutig lesbar.")
    return passende[0]


def momentaufnahme_laden(
    zugang: tuple[str, str], schluessel: str, einstellungen: Einstellungen, nummer: str,
    *, fortschritt: Callable[[str], None] | None = None,
) -> Momentaufnahme:
    """Lädt beide Systeme und alle aktuellen Gruppen für ein eindeutiges Mitglied."""
    if fortschritt:
        fortschritt("NaMi-Mitglied und Tätigkeiten werden geprüft …")
    nami = _nami_eindeutig(mitglieder_laden(*zugang, zielnummer=nummer), nummer)
    if nami.status.casefold() != "aktiv":
        raise ValueError("Das NaMi-Mitglied ist nicht mehr aktiv.")
    if fortschritt:
        fortschritt("easyVerein-Mitglied und Zuordnung werden geprüft …")
    ergebnis = mitgliedsnummern_laden(
        schluessel, feldname=einstellungen.feldname, nummern={nummer},
        gruppen_ids={gruppe.id for gruppe in einstellungen.gruppen.values()},
    )
    if ergebnis.status.get(nummer) != EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN:
        raise ValueError("Die easyVerein-Mitgliedschaft ist nicht mehr eindeutig und aktiv.")
    easy = ergebnis.mitglieder.get(nummer)
    if (easy is None or type(easy.id) is not int or easy.id <= 0
            or type(easy.kontakt_id) is not int or easy.kontakt_id <= 0):
        raise ValueError("Mitglied und Kontakt sind in easyVerein nicht eindeutig lesbar.")
    if fortschritt:
        fortschritt("Aktuelle easyVerein-Gruppen werden geladen …")
    gruppen = mitgliedsgruppen_laden(schluessel, easy.id)
    if easy.gruppen_ids is None or easy.gruppen_ids != frozenset(z.gruppe.id for z in gruppen):
        raise ValueError("Die easyVerein-Gruppen sind nicht vollständig oder einheitlich lesbar.")
    return Momentaufnahme(nami, easy, gruppen, ergebnis.nicht_lesbare_gruppen)


def vorgeschlagene_gruppen(
    vorher: Momentaufnahme, einstellungen: Einstellungen,
) -> tuple[int, ...]:
    """Ermittelt eindeutig zugeordnete, in easyVerein noch fehlende NaMi-Stufen."""
    vergleich = daten_vergleichen(
        vorher.nami, vorher.easy, einstellungen.gruppen, vorher.nicht_lesbare_gruppen,
    )
    return tuple(
        einstellungen.gruppen[feld.titel.removeprefix("Stufe: ")].id
        for feld in vergleich.felder
        if feld.titel.startswith("Stufe: ") and feld.ergebnis == "Abweichung"
        and feld.nami == "Ja" and feld.easyverein == "Nein"
        and feld.titel.removeprefix("Stufe: ") in einstellungen.gruppen
    )


def auswahl_pruefen(vorher: Momentaufnahme, auswahl: Auswahl, einstellungen: Einstellungen) -> None:
    """Prüft die expliziten Feld- und Gruppenauswahlen vor einem Schreibversuch."""
    if not auswahl.felder and not auswahl.entfernen and not auswahl.hinzufuegen:
        raise ValueError("Bitte mindestens eine Änderung auswählen.")
    namen = [feld.feld for feld in auswahl.felder]
    if len(namen) != len(set(namen)):
        raise ValueError("Ein Feld wurde mehrfach ausgewählt.")
    for feld in auswahl.felder:
        if (feld.feld not in FELDNAMEN or not (feld.nami or feld.easy)
                or feld.feld in vorher.nami.unbekannte_felder
                or feld.feld in vorher.easy.unbekannte_felder):
            raise ValueError("Ein ausgewähltes Feld ist nicht vollständig vergleichbar.")
        if feld.feld in ("geburtsdatum", "eintrittsdatum"):
            if feld.wert is not None and type(feld.wert) is not date:
                raise ValueError(f"{FELDNAMEN[feld.feld]} ist kein gültiges Datum.")
        elif not isinstance(feld.wert, str):
            raise ValueError(f"{FELDNAMEN[feld.feld]} ist kein gültiger Text.")
        elif feld.wert != feld.wert.strip():
            raise ValueError(f"{FELDNAMEN[feld.feld]} enthält äußere Leerzeichen.")
        elif feld.easy and len(feld.wert) > {
            "vorname": 128, "nachname": 128, "strasse": 128, "plz": 20, "ort": 100,
        }[feld.feld]:
            raise ValueError(f"{FELDNAMEN[feld.feld]} ist für easyVerein zu lang.")
        if getattr(vorher.nami, feld.feld) == getattr(vorher.easy, feld.feld):
            raise ValueError(f"Für {FELDNAMEN[feld.feld]} liegt keine Abweichung vor.")
        if (feld.nami and getattr(vorher.nami, feld.feld) == feld.wert
                and (not feld.easy or getattr(vorher.easy, feld.feld) == feld.wert)
                or feld.easy and not feld.nami and getattr(vorher.easy, feld.feld) == feld.wert):
            raise ValueError(f"Für {FELDNAMEN[feld.feld]} wurde keine Änderung ausgewählt.")
    aktuelle = {gruppe.id for gruppe in vorher.gruppen}
    if (len(auswahl.entfernen) != len(set(auswahl.entfernen))
            or not set(auswahl.entfernen).issubset(aktuelle)
            or len(auswahl.hinzufuegen) != len(set(auswahl.hinzufuegen))
            or not set(auswahl.hinzufuegen).issubset(vorgeschlagene_gruppen(vorher, einstellungen))):
        raise ValueError("Die ausgewählten Gruppenzuordnungen sind nicht eindeutig.")


def _konflikt_beschreiben(vorher: Momentaufnahme, aktuell: Momentaufnahme) -> str:
    def anzeigen(wert):
        if wert is None or wert == "":
            return "(leer)"
        return wert.strftime("%d.%m.%Y") if isinstance(wert, date) else str(wert)

    details = []
    for system, alt, neu in (
        ("NaMi", vorher.nami, aktuell.nami), ("easyVerein", vorher.easy, aktuell.easy),
    ):
        for feld, titel in FELDER:
            if feld in alt.unbekannte_felder or feld in neu.unbekannte_felder:
                if (feld in alt.unbekannte_felder) != (feld in neu.unbekannte_felder):
                    details.append(f"{system} · {titel}: Lesbarkeit geändert")
                continue
            if getattr(alt, feld) != getattr(neu, feld):
                details.append(
                    f"{system} · {titel}: {anzeigen(getattr(alt, feld))} → "
                    f"{anzeigen(getattr(neu, feld))}"
                )
    if vorher.gruppen != aktuell.gruppen:
        details.append("easyVerein · Gruppenzuordnungen haben sich geändert.")
    if (vorher.nami.id != aktuell.nami.id or vorher.easy.id != aktuell.easy.id
            or vorher.easy.kontakt_id != aktuell.easy.kontakt_id):
        details.append("Die Mitglieds- oder Kontaktzuordnung hat sich geändert.")
    if not details:
        details.append("Status, Stufenzuordnung oder Lesbarkeit haben sich geändert.")
    return "Seit der Vorschau geändert:\n" + "\n".join(details) + "\nBitte den Dialog neu öffnen."


def aenderungen_ausfuehren(
    zugang: tuple[str, str], schluessel: str, einstellungen: Einstellungen,
    vorher: Momentaufnahme, auswahl: Auswahl, *, fortschritt: Callable[[str], None] | None = None,
    beobachter: Schreibbeobachter | None = None,
) -> tuple[str, ...]:
    """Prüft, schreibt und überprüft explizit ausgewählte Änderungen."""
    auswahl_pruefen(vorher, auswahl, einstellungen)
    if fortschritt:
        fortschritt("Beide Systeme werden vor dem Schreiben erneut geprüft …")
    aktuell = momentaufnahme_laden(
        zugang, schluessel, einstellungen, vorher.nami.nummer, fortschritt=fortschritt,
    )
    if aktuell != vorher:
        raise ValueError(_konflikt_beschreiben(vorher, aktuell))
    nami_felder = {
        feld.feld: feld.wert for feld in auswahl.felder
        if feld.nami and getattr(vorher.nami, feld.feld) != feld.wert
    }
    easy_felder = {
        feld.feld: feld.wert for feld in auswahl.felder
        if feld.easy and getattr(vorher.easy, feld.feld) != feld.wert
    }
    if (type(vorher.easy.id) is not int or vorher.easy.id <= 0
            or type(vorher.easy.kontakt_id) is not int or vorher.easy.kontakt_id <= 0):
        raise ValueError("Mitglied und Kontakt sind in easyVerein nicht eindeutig lesbar.")
    if any(feld != "eintrittsdatum" for feld in easy_felder):
        kontakt_eindeutig_pruefen(schluessel, vorher.easy.id, vorher.easy.kontakt_id)
    abgeschlossen: list[str] = []
    schritt = "NaMi-Mitglied ändern"
    try:
        if nami_felder:
            if fortschritt:
                fortschritt("NaMi: ausgewählte Felder werden geändert …")
            if beobachter is None:
                mitglied_aktualisieren(*zugang, vorher.nami, nami_felder)
            else:
                mitglied_aktualisieren(*zugang, vorher.nami, nami_felder, beobachter=beobachter)
            abgeschlossen.append("NaMi-Mitglied")
        if easy_felder or auswahl.entfernen or auswahl.hinzufuegen:
            schritt = "easyVerein-Änderungen"
            optionen = {"fortschritt": fortschritt}
            if beobachter is not None:
                optionen["beobachter"] = beobachter
            abgeschlossen.extend(mitgliedsaenderungen_schreiben(
                schluessel, vorher.easy.id, vorher.easy.kontakt_id, easy_felder,
                auswahl.entfernen, auswahl.hinzufuegen, **optionen,
            ))
        schritt = "Nachprüfung"
        if fortschritt:
            fortschritt("Beide Systeme werden nach dem Schreiben überprüft …")
        nami_neu = _nami_eindeutig(
            mitglieder_laden(*zugang, zielnummer=vorher.nami.nummer), vorher.nami.nummer,
        )
        easy_neu = einzelmitglied_laden(schluessel, vorher.easy.id)
        gruppen_neu = mitgliedsgruppen_laden(schluessel, vorher.easy.id)
        if nami_neu.id != vorher.nami.id or easy_neu.kontakt_id != vorher.easy.kontakt_id:
            raise ValueError("Die Mitglieds- oder Kontaktzuordnung hat sich geändert.")
        for feld in auswahl.felder:
            if ((feld.nami and (feld.feld in nami_neu.unbekannte_felder
                                or getattr(nami_neu, feld.feld) != feld.wert))
                    or (feld.easy and (feld.feld in easy_neu.unbekannte_felder
                                       or getattr(easy_neu, feld.feld) != feld.wert))):
                raise ValueError(f"Der Zielwert für {FELDNAMEN[feld.feld]} wurde nicht bestätigt.")
        for name, titel in FELDER:
            feld = next((eintrag for eintrag in auswahl.felder if eintrag.feld == name), None)
            for alt, neu, ausgewaehlt in (
                (vorher.nami, nami_neu, feld is not None and feld.nami),
                (vorher.easy, easy_neu, feld is not None and feld.easy),
            ):
                if (not ausgewaehlt and name not in alt.unbekannte_felder
                        and (name in neu.unbekannte_felder or getattr(alt, name) != getattr(neu, name))):
                    raise ValueError(f"Ein nicht ausgewählter Wert für {titel} hat sich geändert.")
        if (set(auswahl.entfernen) & {z.id for z in gruppen_neu}
                or not set(auswahl.hinzufuegen).issubset({z.gruppe.id for z in gruppen_neu})):
            raise ValueError("Die ausgewählten Gruppenänderungen wurden nicht bestätigt.")
        erhalten = {z.id: z for z in vorher.gruppen if z.id not in auswahl.entfernen}
        neu_nach_id = {z.id: z for z in gruppen_neu}
        if any(neu_nach_id.get(id_) != zuordnung for id_, zuordnung in erhalten.items()):
            raise ValueError("Eine nicht ausgewählte Gruppenzuordnung hat sich geändert.")
    except Exception as fehler:
        from .easyverein_service import AenderungsFehler
        if isinstance(fehler, AenderungsFehler):
            abgeschlossen.extend(fehler.abgeschlossen)
            detail = str(fehler)
        elif isinstance(fehler, ValueError):
            detail = str(fehler)
        else:
            detail = f"Der Vorgang wurde unterbrochen ({type(fehler).__name__})."
        raise Schreibfehler(
            f"Schritt „{schritt}“ fehlgeschlagen oder Ergebnis unklar: {detail}\n"
            f"Bestätigte Schritte: {', '.join(abgeschlossen) or 'keine'}. "
            "Bitte beide Systeme vor einem erneuten Versuch neu einlesen.",
            tuple(abgeschlossen),
        ) from fehler
    return tuple(abgeschlossen)
