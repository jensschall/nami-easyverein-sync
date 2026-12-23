from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
from keyring.backends.Windows import WinVaultKeyring

from einstellungen import STANDARD_FELD, Gruppe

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
class Abgleichsergebnis:
    status: dict[str, str]
    erneuerung_empfohlen: bool | None
    unzugeordnete_felder: tuple[FeldzuordnungOhneMitglied, ...] = ()

    @property
    def referenzen_ohne_mitglied(self) -> int:
        return len(self.unzugeordnete_felder)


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
    if not isinstance(wert, str):
        raise EasyVereinFehler("easyVerein lieferte eine ungültige Referenz.")
    link = urlsplit(wert)
    prefix = f"/api/v3.0/{endpunkt}/"
    if (link.scheme != "https" or link.netloc != "easyverein.com"
            or not link.path.startswith(prefix) or link.query or link.fragment):
        raise EasyVereinFehler("easyVerein lieferte eine ungültige Referenz.")
    id_text = link.path[len(prefix):].rstrip("/")
    if not id_text.isascii() or not id_text.isdecimal() or int(id_text) <= 0:
        raise EasyVereinFehler("easyVerein lieferte eine ungültige Referenz.")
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


def mitgliedsnummern_laden(
    schluessel: str, heute: date | None = None, *, feldname: str = STANDARD_FELD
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
        zuordnungen, zuordnungen_empfehlung = _seiten(session, "member-custom-field-assignment", {
            "query": "{id,value,user_object,custom_field}", "custom_field": feld_id,
        })
        treffer: dict[str, dict[int, str]] = defaultdict(dict)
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
                if nummer:
                    ungeklaert.add(nummer)
                continue
            mitglied_id = _referenz_id(zuordnung["user_object"], "member")
            if mitglied_id not in status:
                raise EasyVereinFehler("Eine easyVerein-Feldzuordnung verweist auf ein nicht lesbares Mitglied.")
            if nummer and status[mitglied_id] != "inaktiv":
                treffer[nummer][mitglied_id] = status[mitglied_id]
        result = _abgleichsstatus_erstellen(treffer, ungeklaert)
        empfehlungen = (feld_empfehlung, mitglieder_empfehlung, zuordnungen_empfehlung)
        empfehlung = True if True in empfehlungen else (None if None in empfehlungen else False)
        return Abgleichsergebnis(result, empfehlung, tuple(unzugeordnete_felder))
