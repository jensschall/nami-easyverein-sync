from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
from keyring.backends.Windows import WinVaultKeyring

from .api_daten import Schreibbeobachter, schreibanfrage
from .einstellungen import STANDARD_FELD, Gruppe

_BASE_URL = "https://easyverein.com/api/v3.0"
_SERVICE = "NaMi-Mitgliederliste"
_USER = "easyVerein-API"


class EasyVereinFehler(Exception):
    """Beschreibt eine unerwartete oder ungültige easyVerein-Antwort."""

    pass


class EasyVereinStatus(StrEnum):
    AKTIVE_MITGLIEDSCHAFT_GEFUNDEN = "Aktive Mitgliedschaft gefunden"
    KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN = "Keine aktive Mitgliedschaft gefunden"
    MEHRERE_TREFFER = "Mehrere Treffer"
    STATUS_NICHT_FESTSTELLBAR = "Status nicht feststellbar"
    NOCH_NICHT_GEPRUEFT = "Noch nicht geprüft"
    MITGLIEDSNUMMER_FEHLT = "Mitgliedsnummer fehlt"
    NICHT_ABGEGLICHEN_INAKTIV = "Nicht abgeglichen (inaktiv)"


@dataclass(frozen=True)
class FeldzuordnungOhneMitglied:
    id: int
    nummer: str


@dataclass(frozen=True)
class EasyVereinMitglied:
    vorname: str = ""
    nachname: str = ""
    geburtsdatum: date | None = None
    eintrittsdatum: date | None = None
    strasse: str = ""
    plz: str = ""
    ort: str = ""
    gruppen_ids: frozenset[int] | None = None
    unbekannte_felder: frozenset[str] = frozenset()
    id: int | None = None
    kontakt_id: int | None = None


@dataclass(frozen=True)
class AktuelleGruppenzuordnung:
    id: int
    gruppe: Gruppe
    beginn: date | None
    ende: date | None


@dataclass(frozen=True)
class Abgleichsergebnis:
    status: dict[str, str]
    erneuerung_empfohlen: bool | None
    unzugeordnete_felder: tuple[FeldzuordnungOhneMitglied, ...] = ()
    mitglieder: dict[str, EasyVereinMitglied] = field(default_factory=dict)
    nicht_lesbare_gruppen: frozenset[int] = frozenset()

    @property
    def referenzen_ohne_mitglied(self) -> int:
        return len(self.unzugeordnete_felder)


@dataclass(frozen=True)
class AnlageDaten:
    nummer: str
    nami_vorname: str
    nami_nachname: str
    vorname: str
    nachname: str
    anmeldename: str
    geburtsdatum: date | None
    eintrittsdatum: date | None
    strasse: str
    plz: str
    ort: str
    gruppen_ids: tuple[int, ...] = ()


class AnlageFehler(EasyVereinFehler):
    """Ein Anlagefehler mit Angabe, ob ein Schreibversuch stattgefunden hat."""

    def __init__(self, meldung: str, schreibversuch: bool = False):
        super().__init__(meldung)
        self.schreibversuch = schreibversuch


class AenderungsFehler(EasyVereinFehler):
    """Ein Schreibschritt ist fehlgeschlagen oder sein Ergebnis ist unklar."""

    def __init__(self, schritt: str, abgeschlossen: tuple[str, ...], status: int | None = None):
        hinweis = f" HTTP {status}." if status is not None else ""
        super().__init__(
            f"Der Schritt „{schritt}“ ist fehlgeschlagen oder sein Ergebnis ist unklar.{hinweis} "
            f"Bestätigte easyVerein-Schritte: {', '.join(abgeschlossen) or 'keine'}. "
            "Bitte beide Systeme vor einem erneuten Versuch neu einlesen."
        )
        self.schritt = schritt
        self.abgeschlossen = abgeschlossen


def _anlage_vorpruefen(
    session: requests.Session, daten: AnlageDaten, feldname: str,
) -> int:
    felder, _ = _seiten(session, "custom-field", {
        "query": "{id,name,kind}", "name": feldname, "kind": "e",
    })
    passende = [feld for feld in felder if feld.get("name") == feldname and feld.get("kind") == "e"]
    if len(passende) != 1 or type(passende[0].get("id")) is not int or passende[0]["id"] <= 0:
        raise AnlageFehler("Das individuelle Mitgliedsnummernfeld ist nicht eindeutig lesbar.")
    feld_id = passende[0]["id"]
    mitglieder, _ = _seiten(session, "member", {"query": "{id}"})
    ids = set()
    for mitglied in mitglieder:
        id_ = mitglied.get("id")
        if type(id_) is not int or id_ <= 0 or id_ in ids:
            raise AnlageFehler("Die easyVerein-Mitglieder sind nicht eindeutig lesbar.")
        ids.add(id_)
    zuordnungen, _ = _seiten(session, "member-custom-field-assignment", {
        "query": "{id,value,user_object,custom_field}", "custom_field": feld_id,
    })
    for zuordnung in zuordnungen:
        if _referenz_id(zuordnung.get("custom_field"), "custom-field") != feld_id:
            raise AnlageFehler("Eine Feldzuordnung verweist auf ein anderes Feld.")
        wert = zuordnung.get("value")
        if not isinstance(wert, str):
            raise AnlageFehler("Eine DPSG-Nummer ist nicht lesbar.")
        if zuordnung.get("user_object") is None:
            raise AnlageFehler("Eine Feldzuordnung hat kein lesbares Mitglied. Bitte in easyVerein prüfen.")
        if _referenz_id(zuordnung["user_object"], "member") not in ids:
            raise AnlageFehler("Eine Feldzuordnung verweist auf ein nicht lesbares Mitglied.")
        if wert.strip() == daten.nummer.strip():
            raise AnlageFehler("Diese DPSG-Nummer ist bereits in easyVerein vorhanden.")
    kontakte, _ = _seiten(session, "contact-details", {"query": "{id,first_name,family_name}"})
    namen = {
        (daten.nami_vorname.strip().casefold(), daten.nami_nachname.strip().casefold()),
        (daten.vorname.strip().casefold(), daten.nachname.strip().casefold()),
    }
    kontakt_ids = set()
    for kontakt in kontakte:
        id_ = kontakt.get("id")
        vorname, nachname = kontakt.get("first_name"), kontakt.get("family_name")
        if (type(id_) is not int or id_ <= 0 or id_ in kontakt_ids
                or not isinstance(vorname, str) or not vorname.strip()
                or not isinstance(nachname, str) or not nachname.strip()):
            raise AnlageFehler("Kontaktnamen sind nicht vollständig lesbar; Dublettenprüfung nicht möglich.")
        kontakt_ids.add(id_)
        if (vorname.strip().casefold(), nachname.strip().casefold()) in namen:
            raise AnlageFehler("Ein Kontakt mit gleichem Vor- und Nachnamen ist bereits vorhanden.")
    if daten.gruppen_ids:
        gruppen, _ = _seiten(session, "member-group", {
            "query": "{id}", "id__in": ",".join(str(id_) for id_ in daten.gruppen_ids),
        })
        gefundene = [gruppe.get("id") for gruppe in gruppen]
        if (any(type(id_) is not int for id_ in gefundene)
                or len(gefundene) != len(set(gefundene))
                or set(gefundene) != set(daten.gruppen_ids)):
            raise AnlageFehler("Mindestens eine ausgewählte Mitgliedergruppe ist nicht lesbar.")
    return feld_id


def mitglied_anlegen(
    schluessel: str, daten: AnlageDaten, *, feldname: str = STANDARD_FELD,
    fortschritt: Callable[[str], None] | None = None,
    beobachter: Schreibbeobachter | None = None,
) -> None:
    """Legt nach erneuter Dublettenprüfung ein Mitglied und seine Zuordnungen an."""
    if (not all(wert.strip() for wert in (
            daten.nummer, daten.nami_vorname, daten.nami_nachname,
            daten.vorname, daten.nachname, daten.anmeldename, feldname))
            or any(type(id_) is not int or id_ <= 0 for id_ in daten.gruppen_ids)
            or len(set(daten.gruppen_ids)) != len(daten.gruppen_ids)):
        raise AnlageFehler("Pflichtangaben oder Gruppenzuordnungen sind ungültig.")
    for titel, wert, maximum in (
        ("Vorname", daten.vorname, 128), ("Nachname", daten.nachname, 128),
        ("Straße", daten.strasse, 128), ("Postleitzahl", daten.plz, 20),
        ("Ort", daten.ort, 100),
    ):
        if len(wert.strip()) > maximum:
            raise AnlageFehler(f"{titel} darf höchstens {maximum} Zeichen enthalten.")
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {schluessel}"})
        try:
            if fortschritt is not None:
                fortschritt("Dublettenprüfung läuft …")
            feld_id = _anlage_vorpruefen(session, daten, feldname)
        except AnlageFehler:
            raise
        except (EasyVereinFehler, requests.RequestException, ValueError, KeyError) as fehler:
            raise AnlageFehler(
                "Die Dublettenprüfung ist fehlgeschlagen. Es wurde nichts angelegt; "
                "bitte Verbindung und Leserechte prüfen."
            ) from fehler

        abgeschlossen: list[str] = []

        def schreiben(endpunkt: str, inhalt: dict[str, Any], schritt: str, *, bulk: bool = False) -> int:
            status = None
            try:
                if fortschritt is not None:
                    fortschritt(f"easyVerein: {schritt} wird angelegt …")
                antwort = schreibanfrage(
                    lambda: session.post(
                        f"{_BASE_URL}/{endpunkt}", json=inhalt, timeout=20, allow_redirects=False,
                    ),
                    beobachter, "easyVerein", "POST", endpunkt, inhalt,
                )
                status = antwort.status_code
                if status != 201:
                    raise ValueError("Unerwarteter HTTP-Status")
                ergebnis = antwort.json()
                if bulk:
                    if (not isinstance(ergebnis, list) or len(ergebnis) != 1
                            or not isinstance(ergebnis[0], dict) or ergebnis[0].get("status") != 201
                            or not isinstance(ergebnis[0].get("data"), dict)
                            or ergebnis[0]["data"].get("success") is not True):
                        raise ValueError("Ungültige Bulk-Antwort")
                    id_ = 0
                else:
                    id_ = ergebnis.get("id") if isinstance(ergebnis, dict) else None
                    if type(id_) is not int or id_ <= 0:
                        raise ValueError("Fehlende ID")
            except (requests.RequestException, ValueError, TypeError) as fehler:
                erledigt = ", ".join(abgeschlossen) or "keine bestätigt"
                hinweis = (f" HTTP {status}." if type(status) is int and 100 <= status <= 599 else "")
                if status == 403:
                    hinweis += " Bitte die Schreibrechte des API-Schlüssels prüfen."
                elif status == 401:
                    hinweis += " Bitte den API-Schlüssel prüfen."
                raise AnlageFehler(
                    f"Der Schritt „{schritt}“ ist fehlgeschlagen oder sein Ergebnis ist unklar. "
                    f"{hinweis} Bestätigte Schritte: {erledigt}. Bitte vor einem erneuten Versuch "
                    "Kontakt, Mitglied, DPSG-Nummer und Gruppen in easyVerein prüfen; "
                    "es wurde nichts automatisch rückgängig gemacht.",
                    schreibversuch=True,
                ) from fehler
            abgeschlossen.append(f"{schritt} (ID {id_})" if id_ else schritt)
            return id_

        kontakt_id = schreiben("contact-details", {
            "first_name": daten.vorname.strip(), "family_name": daten.nachname.strip(),
            "date_of_birth": daten.geburtsdatum.isoformat() if daten.geburtsdatum else None,
            "street": daten.strasse.strip(), "zip": daten.plz.strip(), "city": daten.ort.strip(),
        }, "Kontakt")
        mitglied_id = schreiben("member", {
            "contact_details": kontakt_id, "email_or_user_name": daten.anmeldename.strip(),
            "join_date": daten.eintrittsdatum.isoformat() if daten.eintrittsdatum else None,
            "is_application": False,
        }, "Mitglied")
        schreiben("member-custom-field-assignment/bulk-create", {"entries": [{
            "user_object": mitglied_id, "custom_field": feld_id, "value": daten.nummer.strip(),
        }]}, "DPSG-Nummer", bulk=True)
        for gruppe_id in daten.gruppen_ids:
            schreiben("member-group-assignment", {
                "user_object": mitglied_id, "member_group": gruppe_id,
            }, f"Gruppe {gruppe_id}")


def schluessel_speichern(schluessel: str) -> None:
    """Speichert den easyVerein-API-Schlüssel im Windows-Anmeldeinformationsspeicher."""
    if not schluessel.strip():
        raise ValueError("Der API-Schlüssel darf nicht leer sein.")
    WinVaultKeyring().set_password(_SERVICE, _USER, schluessel.strip())


def schluessel_laden() -> str | None:
    """Lädt den gespeicherten easyVerein-API-Schlüssel."""
    return WinVaultKeyring().get_password(_SERVICE, _USER)


def _seiten(
    session: requests.Session,
    endpunkt: str,
    params: Mapping[str, str | int],
) -> tuple[list[dict[str, Any]], bool | None]:
    """Lädt alle Seiten eines Endpunkts und prüft die Folgeseiten-Links."""
    url = f"{_BASE_URL}/{endpunkt}"
    page = 1
    ergebnisse = []
    empfehlungen = []
    while True:
        antwort = session.get(url, params={**params, "limit": 100, "page": page},
                              timeout=20, allow_redirects=False)
        if 300 <= antwort.status_code < 400:
            raise EasyVereinFehler("easyVerein lieferte eine unerwartete Weiterleitung.")
        antwort.raise_for_status()
        header = antwort.headers.get("token_refresh_needed")
        empfehlungen.append({"true": True, "false": False}.get(
            header.strip().lower() if isinstance(header, str) else ""
        ))
        daten = antwort.json()
        if (
            not isinstance(daten, dict)
            or not isinstance(daten.get("results"), list)
            or "next" not in daten
        ):
            raise EasyVereinFehler("Die easyVerein-Antwort hat ein unerwartetes Format.")
        if any(not isinstance(eintrag, dict) for eintrag in daten["results"]):
            raise EasyVereinFehler("Die easyVerein-Antwort hat ein unerwartetes Format.")
        ergebnisse.extend(daten["results"])
        naechste = daten["next"]
        if naechste is None:
            empfehlung = True if True in empfehlungen else (
                None if None in empfehlungen else False
            )
            return ergebnisse, empfehlung
        if not isinstance(naechste, str):
            raise EasyVereinFehler("Die easyVerein-Folgeseite ist ungültig.")
        link = urlsplit(naechste)
        naechste_seite = parse_qs(link.query).get("page")
        if (link.scheme != "https" or link.netloc != "easyverein.com"
                or link.path.rstrip("/") != urlsplit(url).path.rstrip("/")
                or naechste_seite != [str(page + 1)]):
            raise EasyVereinFehler("Die easyVerein-Folgeseite ist ungültig.")
        page += 1


def _referenz_id(wert: object, endpunkt: str) -> int:
    def ungueltig(grund: str) -> EasyVereinFehler:
        return EasyVereinFehler(
            f"easyVerein lieferte eine ungültige Referenz "
            f"(Typ: {endpunkt}; Ursache: {grund})."
        )

    if not isinstance(wert, str):
        typen = {type(None): "null", bool: "boolescher Wert", int: "Zahl",
                 float: "Zahl", list: "Liste", dict: "Objekt"}
        raise ungueltig(f"statt einer URL: {typen.get(type(wert), 'anderer Datentyp')}")
    try:
        link = urlsplit(wert)
    except ValueError as fehler:
        raise ungueltig("ungültiges URL-Format") from fehler
    prefix = f"/api/v3.0/{endpunkt}/"
    if link.scheme != "https":
        raise ungueltig("kein HTTPS")
    if link.netloc != "easyverein.com":
        raise ungueltig("unerwarteter Host")
    if not link.path.startswith(prefix):
        raise ungueltig("unerwarteter API-Pfad")
    if link.query or link.fragment:
        raise ungueltig("URL enthält Query oder Fragment")
    id_text = link.path[len(prefix):].rstrip("/")
    if not id_text.isascii() or not id_text.isdecimal() or int(id_text) <= 0:
        raise ungueltig("ungültige Referenz-ID")
    return int(id_text)


def _mitgliedsstatus(mitglied: Mapping[str, Any], heute: date) -> str:
    if not isinstance(mitglied.get("is_application"), bool):
        raise EasyVereinFehler("easyVerein lieferte keinen gültigen Antragsstatus.")
    if mitglied["is_application"]:
        return "inaktiv"
    eintritt = mitglied["join_date"]
    austritt = mitglied["resignation_date"]
    eintritt = date.fromisoformat(eintritt) if eintritt is not None else None
    austritt = date.fromisoformat(austritt) if austritt is not None else None
    if (eintritt and eintritt > heute) or (austritt and austritt < heute):
        return "inaktiv"
    return "aktiv" if eintritt else "ungeklärt"


def _mitgliedsstatusse_laden(
    mitglieder: list[dict[str, Any]], heute: date
) -> dict[int, str]:
    status = {}
    for mitglied in mitglieder:
        mitglied_id = mitglied["id"]
        if (
            isinstance(mitglied_id, bool)
            or not isinstance(mitglied_id, int)
            or mitglied_id <= 0
            or mitglied_id in status
        ):
            raise EasyVereinFehler("easyVerein lieferte doppelte oder ungültige Mitglieds-IDs.")
        status[mitglied_id] = _mitgliedsstatus(mitglied, heute)
    return status


def _abgleichsstatus_erstellen(
    treffer: dict[str, dict[int, str]], ungeklärt: set[str]
) -> dict[str, str]:
    ergebnis = {}
    for nummer in treffer.keys() | ungeklärt:
        eintraege = treffer.get(nummer, {})
        if len(eintraege) > 1:
            ergebnis[nummer] = EasyVereinStatus.MEHRERE_TREFFER.value
        elif nummer in ungeklärt or "ungeklärt" in eintraege.values():
            ergebnis[nummer] = EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value
        else:
            ergebnis[nummer] = EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
    return ergebnis


def _vergleichsdaten(mitglied: Mapping[str, Any], heute: date) -> EasyVereinMitglied:
    kontakt = mitglied.get("contact_details")
    if kontakt is None or isinstance(kontakt, str):
        kontakt = {}
    if not isinstance(kontakt, Mapping):
        raise EasyVereinFehler("easyVerein lieferte ungültige Kontaktdaten.")
    felder = {
        "vorname": "first_name", "nachname": "family_name",
        "geburtsdatum": "date_of_birth", "strasse": "street", "plz": "zip", "ort": "city",
    }
    unbekannt = {name for name, api_name in felder.items() if api_name not in kontakt}
    if "join_date" not in mitglied:
        unbekannt.add("eintrittsdatum")

    def text(api_name: str) -> str:
        wert = kontakt.get(api_name)
        if wert is None:
            return ""
        if not isinstance(wert, str):
            raise EasyVereinFehler("easyVerein lieferte ein ungültiges Kontaktfeld.")
        return wert.strip()

    def datum(wert: object) -> date | None:
        if wert in (None, ""):
            return None
        if not isinstance(wert, str):
            raise EasyVereinFehler("easyVerein lieferte ein ungültiges Datum.")
        try:
            return date.fromisoformat(wert)
        except ValueError as fehler:
            raise EasyVereinFehler("easyVerein lieferte ein ungültiges Datum.") from fehler

    gruppen = mitglied.get("member_groups")
    if gruppen is not None:
        if not isinstance(gruppen, list):
            raise EasyVereinFehler("easyVerein lieferte ungültige Mitgliedergruppen.")
        ids = set()
        gruppen_vollstaendig = True
        for zuordnung in gruppen:
            if not isinstance(zuordnung, Mapping):
                raise EasyVereinFehler("easyVerein lieferte ungültige Gruppenzuordnungen.")
            if not {"member_group", "start", "end"}.issubset(zuordnung) or zuordnung["member_group"] is None:
                gruppen_vollstaendig = False
                continue
            gruppe_id = _referenz_id(zuordnung["member_group"], "member-group")
            beginn = datum(zuordnung["start"])
            ende = datum(zuordnung["end"])
            if beginn is not None and ende is not None and beginn > ende:
                raise EasyVereinFehler("easyVerein lieferte einen ungültigen Gruppenzuordnungszeitraum.")
            if (beginn is None or beginn <= heute) and (ende is None or heute < ende):
                ids.add(gruppe_id)
        gruppen_ids = frozenset(ids) if gruppen_vollstaendig else None
    else:
        gruppen_ids = None
    return EasyVereinMitglied(
        vorname=text("first_name"), nachname=text("family_name"),
        geburtsdatum=datum(kontakt.get("date_of_birth")),
        eintrittsdatum=datum(mitglied.get("join_date")),
        strasse=text("street"), plz=text("zip"), ort=text("city"),
        gruppen_ids=gruppen_ids, unbekannte_felder=frozenset(unbekannt),
        id=mitglied.get("id"), kontakt_id=kontakt.get("id"),
    )


def gruppen_laden(schluessel: str) -> list[Gruppe]:
    """Lädt verfügbare easyVerein-Mitgliedergruppen lesend."""
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {schluessel}"})
        daten, _ = _seiten(session, "member-group", {"query": "{id,name}"})
    gruppen = []
    ids = set()
    for gruppe in daten:
        id_ = gruppe.get("id")
        name = gruppe.get("name")
        if (type(id_) is not int or id_ <= 0 or id_ in ids
                or not isinstance(name, str) or not name.strip()):
            raise EasyVereinFehler("easyVerein lieferte eine ungültige Mitgliedergruppe.")
        ids.add(id_)
        gruppen.append(Gruppe(id_, name))
    return sorted(gruppen, key=lambda gruppe: (gruppe.name.casefold(), gruppe.id))


def mitgliedsgruppen_laden(
    schluessel: str, mitglied_id: int, *, heute: date | None = None,
) -> tuple[AktuelleGruppenzuordnung, ...]:
    """Lädt eindeutig lesbare, aktuell gültige Gruppenzuordnungen eines Mitglieds."""
    if type(mitglied_id) is not int or mitglied_id <= 0:
        raise ValueError("Die easyVerein-Mitglieds-ID ist ungültig.")
    heute = heute or date.today()
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {schluessel}"})
        daten, _ = _seiten(session, "member-group-assignment", {
            "query": "{id,user_object,member_group{id,name},start,end}",
            "user_object": mitglied_id,
        })
    zuordnungen = []
    ids = set()
    for eintrag in daten:
        id_ = eintrag.get("id")
        gruppe = eintrag.get("member_group")
        if (type(id_) is not int or id_ <= 0 or id_ in ids
                or not isinstance(gruppe, Mapping)
                or type(gruppe.get("id")) is not int or gruppe["id"] <= 0
                or not isinstance(gruppe.get("name"), str) or not gruppe["name"].strip()
                or not {"start", "end"}.issubset(eintrag)):
            raise EasyVereinFehler("Eine easyVerein-Gruppenzuordnung ist nicht eindeutig lesbar.")
        if _referenz_id(eintrag.get("user_object"), "member") != mitglied_id:
            raise EasyVereinFehler("Eine Gruppenzuordnung gehört zu einem anderen Mitglied.")
        ids.add(id_)
        try:
            beginn, ende = (
                date.fromisoformat(wert) if wert is not None else None
                for wert in (eintrag["start"], eintrag["end"])
            )
        except (TypeError, ValueError) as fehler:
            raise EasyVereinFehler("Ein Gruppenzeitraum ist ungültig.") from fehler
        if beginn is not None and ende is not None and beginn > ende:
            raise EasyVereinFehler("Ein Gruppenzeitraum ist ungültig.")
        if (beginn is None or beginn <= heute) and (ende is None or heute < ende):
            zuordnungen.append(AktuelleGruppenzuordnung(
                id_, Gruppe(gruppe["id"], gruppe["name"]), beginn, ende,
            ))
    return tuple(sorted(zuordnungen, key=lambda z: (z.gruppe.name.casefold(), z.id)))


def einzelmitglied_laden(schluessel: str, mitglied_id: int) -> EasyVereinMitglied:
    """Lädt Vergleichsdaten auch dann, wenn das Mitglied nicht mehr aktiv ist."""
    if type(mitglied_id) is not int or mitglied_id <= 0:
        raise ValueError("Die easyVerein-Mitglieds-ID ist ungültig.")
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {schluessel}"})
        daten, _ = _seiten(session, "member", {
            "id__in": str(mitglied_id),
            "query": "{id,join_date,resignation_date,is_application,"
                     "member_groups{member_group,start,end},"
                     "contact_details{first_name,family_name,date_of_birth,street,zip,city,id}}",
        })
    if len(daten) != 1 or daten[0].get("id") != mitglied_id:
        raise EasyVereinFehler("Das easyVerein-Mitglied ist nicht eindeutig lesbar.")
    return _vergleichsdaten(daten[0], date.today())


def kontakt_eindeutig_pruefen(schluessel: str, mitglied_id: int, kontakt_id: int) -> None:
    """Verhindert Änderungen an einem Kontakt, der mehreren Mitgliedern zugeordnet ist."""
    if any(type(id_) is not int or id_ <= 0 for id_ in (mitglied_id, kontakt_id)):
        raise ValueError("Die Mitglieds- oder Kontakt-ID ist ungültig.")
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {schluessel}"})
        mitglieder, _ = _seiten(session, "member", {"query": "{id,contact_details}"})
    ids = set()
    zugeordnet = []
    for mitglied in mitglieder:
        id_ = mitglied.get("id")
        if type(id_) is not int or id_ <= 0 or id_ in ids or "contact_details" not in mitglied:
            raise EasyVereinFehler("Die Kontaktzuordnungen sind nicht vollständig lesbar.")
        ids.add(id_)
        referenz = mitglied["contact_details"]
        if referenz is not None and _referenz_id(referenz, "contact-details") == kontakt_id:
            zugeordnet.append(id_)
    if zugeordnet != [mitglied_id]:
        raise EasyVereinFehler(
            "Der Kontakt ist nicht eindeutig einem Mitglied zugeordnet; Änderungen sind gesperrt."
        )


_KONTAKTFELDER = {
    "vorname": "first_name", "nachname": "family_name", "geburtsdatum": "date_of_birth",
    "strasse": "street", "plz": "zip", "ort": "city",
}


def mitgliedsaenderungen_schreiben(
    schluessel: str, mitglied_id: int, kontakt_id: int,
    aenderungen: dict[str, str | date | None], entfernen: tuple[int, ...],
    hinzufuegen: tuple[int, ...], *, fortschritt: Callable[[str], None] | None = None,
    beobachter: Schreibbeobachter | None = None,
) -> tuple[str, ...]:
    """Führt ausdrücklich ausgewählte easyVerein-Schritte ohne Wiederholung aus."""
    if (any(type(id_) is not int or id_ <= 0
            for id_ in (mitglied_id, kontakt_id, *entfernen, *hinzufuegen))
            or len(set(entfernen)) != len(entfernen)
            or len(set(hinzufuegen)) != len(hinzufuegen)
            or not set(aenderungen).issubset({*_KONTAKTFELDER, "eintrittsdatum"})):
        raise ValueError("Die easyVerein-Änderungen sind ungültig.")
    kontakt: dict[str, str | None] = {}
    mitglied: dict[str, str | None] = {}
    for feld, wert in aenderungen.items():
        if feld in ("geburtsdatum", "eintrittsdatum"):
            if wert is not None and type(wert) is not date:
                raise ValueError("Ein easyVerein-Datum ist ungültig.")
            datenwert = wert.isoformat() if wert is not None else None
        elif isinstance(wert, str):
            datenwert = wert.strip()
            maximum = {"vorname": 128, "nachname": 128, "strasse": 128, "plz": 20, "ort": 100}[feld]
            if len(datenwert) > maximum:
                raise ValueError(f"{feld} darf höchstens {maximum} Zeichen enthalten.")
        else:
            raise ValueError("Ein easyVerein-Textfeld ist ungültig.")
        if feld == "eintrittsdatum":
            mitglied["join_date"] = datenwert
        else:
            kontakt[_KONTAKTFELDER[feld]] = datenwert
    schritte: list[tuple[str, str, str, dict[str, Any] | None, int]] = []
    if kontakt:
        schritte.append(("Kontakt ändern", "PATCH", f"contact-details/{kontakt_id}", kontakt, 200))
    if mitglied:
        schritte.append(("Vereinsbeitritt ändern", "PATCH", f"member/{mitglied_id}", mitglied, 200))
    for id_ in entfernen:
        schritte.append((f"Gruppenzuordnung {id_} löschen", "DELETE",
                         f"member-group-assignment/{id_}", None, 204))
    for id_ in hinzufuegen:
        schritte.append((f"Gruppe {id_} hinzufügen", "POST", "member-group-assignment",
                         {"user_object": mitglied_id, "member_group": id_}, 201))
    if not schritte:
        raise ValueError("Es wurden keine easyVerein-Änderungen ausgewählt.")
    abgeschlossen: list[str] = []
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {schluessel}"})
        for titel, methode, endpunkt, daten, erwartet in schritte:
            status = None
            try:
                if fortschritt:
                    fortschritt(f"easyVerein: {titel} …")
                antwort = schreibanfrage(
                    lambda: session.request(
                        methode, f"{_BASE_URL}/{endpunkt}", json=daten,
                        timeout=20, allow_redirects=False,
                    ),
                    beobachter, "easyVerein", methode, endpunkt, daten,
                )
                status = antwort.status_code
                if status != erwartet:
                    raise ValueError("Unerwarteter HTTP-Status.")
                if methode != "DELETE":
                    ergebnis = antwort.json()
                    if not isinstance(ergebnis, dict) or type(ergebnis.get("id")) is not int:
                        raise ValueError("Die Bestätigung enthält keine ID.")
                    if methode == "PATCH" and ergebnis["id"] != int(endpunkt.rsplit("/", 1)[1]):
                        raise ValueError("Die Bestätigung verweist auf einen anderen Datensatz.")
                    if ergebnis["id"] <= 0:
                        raise ValueError("Die Bestätigung enthält eine ungültige ID.")
            except (requests.RequestException, ValueError, TypeError) as fehler:
                raise AenderungsFehler(
                    titel, tuple(abgeschlossen),
                    status if type(status) is int and 100 <= status <= 599 else None,
                ) from fehler
            abgeschlossen.append(titel)
    return tuple(abgeschlossen)


def mitgliedsnummern_laden(
    schluessel: str, heute: date | None = None, *, feldname: str = STANDARD_FELD,
    nummern: Collection[str] = (), gruppen_ids: Collection[int] = (),
    rohdaten: dict[str, dict] | None = None,
    unzugeordnete_rohdaten: dict[int, dict] | None = None,
) -> Abgleichsergebnis:
    """Gleicht DPSG-Mitgliedsnummern lesend mit aktiven easyVerein-Mitgliedern ab."""
    heute = heute or date.today()
    with requests.Session() as session:
        session.headers.update({"Authorization": f"Bearer {schluessel}"})
        felder, feld_empfehlung = _seiten(session, "custom-field", {
            "query": "{id,name,kind}", "name": feldname, "kind": "e",
        })
        passende = [feld for feld in felder if feld["name"] == feldname and feld["kind"] == "e"]
        if (
            len(passende) != 1
            or isinstance(passende[0]["id"], bool)
            or not isinstance(passende[0]["id"], int)
            or passende[0]["id"] <= 0
        ):
            raise EasyVereinFehler("Das eingestellte Mitgliedsnummernfeld wurde nicht eindeutig gefunden.")
        feld_id = passende[0]["id"]
        mitglieder, mitglieder_empfehlung = _seiten(session, "member", {
            "query": "{id,join_date,resignation_date,is_application}",
        })
        status = _mitgliedsstatusse_laden(mitglieder, heute)
        mitglieder_roh = {mitglied["id"]: mitglied for mitglied in mitglieder}
        zuordnungen, zuordnungen_empfehlung = _seiten(session, "member-custom-field-assignment", {
            "query": "{id,value,user_object,custom_field}", "custom_field": feld_id,
        })
        treffer: dict[str, dict[int, str]] = defaultdict(dict)
        referenzen_nach_nummer: dict[str, set[int]] = defaultdict(set)
        nummern_nach_referenz: dict[int, set[str]] = defaultdict(set)
        ungeklaert = set()
        unzugeordnete_felder = []
        unzugeordnete_ids = set()
        for zuordnung in zuordnungen:
            if _referenz_id(zuordnung["custom_field"], "custom-field") != feld_id:
                raise EasyVereinFehler("easyVerein lieferte eine Zuordnung zu einem anderen Feld.")
            wert = zuordnung["value"]
            if not isinstance(wert, str):
                raise EasyVereinFehler("easyVerein lieferte eine ungültige DPSG-Mitgliedsnummer.")
            nummer = wert.strip()
            if zuordnung["user_object"] is None:
                zuordnung_id = zuordnung["id"]
                if (type(zuordnung_id) is not int or zuordnung_id <= 0
                        or zuordnung_id in unzugeordnete_ids):
                    raise EasyVereinFehler("easyVerein lieferte eine ungültige Feldzuordnungs-ID.")
                unzugeordnete_ids.add(zuordnung_id)
                unzugeordnete_felder.append(FeldzuordnungOhneMitglied(zuordnung_id, nummer))
                if unzugeordnete_rohdaten is not None:
                    unzugeordnete_rohdaten[zuordnung_id] = {
                        "Mitgliedsnummernfeld": passende[0],
                        "Feldzuordnung": zuordnung,
                    }
                if nummer:
                    ungeklaert.add(nummer)
                continue
            mitglied_id = _referenz_id(zuordnung["user_object"], "member")
            if mitglied_id not in status:
                raise EasyVereinFehler("Eine easyVerein-Feldzuordnung verweist auf ein nicht lesbares Mitglied.")
            if nummer:
                referenzen_nach_nummer[nummer].add(mitglied_id)
                nummern_nach_referenz[mitglied_id].add(nummer)
            if nummer and status[mitglied_id] != "inaktiv":
                treffer[nummer][mitglied_id] = status[mitglied_id]
            if rohdaten is not None and nummer in nummern:
                roh = rohdaten.setdefault(nummer, {
                    "Mitgliedsnummernfeld": passende[0],
                    "Feldzuordnungen": [], "Mitgliedschaft": [], "Vergleichsdaten": [],
                    "Mitgliedergruppen": [],
                })
                roh["Feldzuordnungen"].append(zuordnung)
                roh["Mitgliedschaft"].append(mitglieder_roh[mitglied_id])
        result = _abgleichsstatus_erstellen(treffer, ungeklaert)
        aktive_ids = Counter(
            id_
            for eintraege in treffer.values()
            for id_, mitglied_status in eintraege.items()
            if mitglied_status == "aktiv"
        )
        for nummer, abgleichstatus in result.items():
            if (abgleichstatus == EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN
                    and aktive_ids[next(iter(treffer[nummer]))] > 1):
                result[nummer] = EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value
        ids_nach_nummer = {
            nummer: next(iter(treffer[nummer]))
            for nummer in nummern
            if result.get(nummer) == EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN
        }
        daten_nach_id = {}
        daten_empfehlungen = []
        ids = sorted(set(ids_nach_nummer.values()))
        for start in range(0, len(ids), 100):
            batch = ids[start:start + 100]
            daten, daten_empfehlung = _seiten(session, "member", {
                "query": "{id,join_date,resignation_date,is_application,"
                         "member_groups{member_group,start,end},"
                         "contact_details{first_name,family_name,date_of_birth,street,zip,city,id}}",
                "id__in": ",".join(str(id_) for id_ in batch),
            })
            daten_empfehlungen.append(daten_empfehlung)
            for mitglied in daten:
                id_ = mitglied.get("id")
                if type(id_) is not int or id_ not in batch or id_ in daten_nach_id:
                    raise EasyVereinFehler("easyVerein lieferte unerwartete Vergleichsdaten.")
                if _mitgliedsstatus(mitglied, heute) != "aktiv":
                    raise EasyVereinFehler(
                        "Der easyVerein-Mitgliedschaftsstatus hat sich während des Abrufs geändert."
                    )
                daten_nach_id[id_] = _vergleichsdaten(mitglied, heute)
                if rohdaten is not None:
                    for nummer, mitglied_id in ids_nach_nummer.items():
                        if mitglied_id == id_:
                            rohdaten[nummer]["Vergleichsdaten"].append(mitglied)
        gruppen_gelesen = set()
        gruppen = sorted(set(gruppen_ids)) if daten_nach_id else []
        for start in range(0, len(gruppen), 100):
            batch = gruppen[start:start + 100]
            daten, gruppen_empfehlung = _seiten(session, "member-group", {
                "query": "{id}", "id__in": ",".join(str(id_) for id_ in batch),
            })
            daten_empfehlungen.append(gruppen_empfehlung)
            for gruppe in daten:
                id_ = gruppe.get("id")
                if type(id_) is not int or id_ not in batch or id_ in gruppen_gelesen:
                    raise EasyVereinFehler("easyVerein lieferte unerwartete Mitgliedergruppen.")
                gruppen_gelesen.add(id_)
                if rohdaten is not None:
                    for nummer, mitglied_id in ids_nach_nummer.items():
                        mitglied_daten = daten_nach_id.get(mitglied_id)
                        if (mitglied_daten is not None and mitglied_daten.gruppen_ids is not None
                                and id_ in mitglied_daten.gruppen_ids):
                            rohdaten[nummer]["Mitgliedergruppen"].append(gruppe)
        vergleichsdaten = {
            nummer: daten_nach_id[id_]
            for nummer, id_ in ids_nach_nummer.items() if id_ in daten_nach_id
        }
        empfehlungen = (feld_empfehlung, mitglieder_empfehlung, zuordnungen_empfehlung,
                        *daten_empfehlungen)
        empfehlung = True if True in empfehlungen else (None if None in empfehlungen else False)
        if rohdaten is not None:
            for nummer in nummern:
                referenzen = referenzen_nach_nummer.get(nummer, set())
                if (nummer in ungeklaert or len(referenzen) > 1
                        or any(len(nummern_nach_referenz[id_]) > 1 for id_ in referenzen)):
                    rohdaten[nummer] = {
                        "Hinweis": "Die Zuordnung ist nicht eindeutig; "
                        "easyVerein-Rohdaten werden nicht einem Mitglied zugeordnet."
                    }
        return Abgleichsergebnis(
            result, empfehlung, tuple(unzugeordnete_felder), vergleichsdaten,
            frozenset(gruppen) - gruppen_gelesen,
        )
