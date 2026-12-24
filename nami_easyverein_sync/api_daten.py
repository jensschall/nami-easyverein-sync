from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
import json
from threading import Lock
from typing import Any

import requests


Schreibbeobachter = Callable[[str, str, str, Any, int | None, str | None, str | None], None]
LesedatenSchluessel = int | tuple[str, int]

_GEHEIME_FELDER = frozenset({
    "authorization", "cookie", "set-cookie", "password", "passwort",
    "api_key", "apikey", "access_token", "refresh_token", "token",
})


def _bereinigen(wert: Any, schutzwerte: tuple[str, ...] = ()) -> Any:
    if isinstance(wert, dict):
        return {
            key: "[geschützt]" if isinstance(key, str) and key.casefold() in _GEHEIME_FELDER
            else _bereinigen(eintrag, schutzwerte)
            for key, eintrag in wert.items()
        }
    if isinstance(wert, list):
        return [_bereinigen(eintrag, schutzwerte) for eintrag in wert]
    if isinstance(wert, str):
        for geheim in schutzwerte:
            if geheim:
                wert = wert.replace(geheim, "[geschützt]")
    return wert


def schreibanfrage(
    anfrage: Callable[[], requests.Response], beobachter: Schreibbeobachter | None,
    system: str, methode: str, endpunkt: str, payload: Any,
) -> requests.Response:
    try:
        antwort = anfrage()
    except (requests.RequestException, ValueError, TypeError) as fehler:
        if beobachter is not None:
            response = fehler.response if isinstance(fehler, requests.RequestException) else None
            beobachter(
                system, methode, endpunkt, payload,
                response.status_code if response is not None else None,
                response.text if response is not None else None, type(fehler).__name__,
            )
        raise
    if beobachter is not None:
        beobachter(system, methode, endpunkt, payload, antwort.status_code, antwort.text, None)
    return antwort


@dataclass(frozen=True)
class Schreibvorgang:
    zeit: datetime
    mitglied_id: int
    mitglied: str
    system: str
    methode: str
    endpunkt: str
    payload: Any
    status: int | None
    antwort: str | None
    fehler: str | None = None


class ApiDaten:
    """Flüchtiger Speicher für mitgliedsbezogene API-Daten einer Sitzung."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._lesedaten: dict[str, dict[LesedatenSchluessel, tuple[datetime, Any]]] = {}
        self._vorgaenge: list[Schreibvorgang] = []

    def lesedaten_leeren(self, system: str) -> None:
        with self._lock:
            self._lesedaten.pop(system, None)

    def lesedaten_setzen(
        self, system: str, daten: dict[LesedatenSchluessel, Any], *,
        schutzwerte: tuple[str, ...] = (),
    ) -> None:
        with self._lock:
            zeit = datetime.now().astimezone()
            self._lesedaten[system] = {
                id_: (zeit, _bereinigen(deepcopy(wert), schutzwerte))
                for id_, wert in daten.items()
            }

    def lesedaten(self, system: str, id_: LesedatenSchluessel) -> tuple[datetime, Any] | None:
        with self._lock:
            return deepcopy(self._lesedaten.get(system, {}).get(id_))

    def schreiben(
        self, mitglied_id: int, mitglied: str, system: str, methode: str,
        endpunkt: str, payload: Any, status: int | None, antwort: str | None,
        fehler: str | None = None, *, schutzwerte: tuple[str, ...] = (),
    ) -> None:
        if antwort is not None:
            try:
                antwort = json.dumps(_bereinigen(json.loads(antwort), schutzwerte), ensure_ascii=False)
            except json.JSONDecodeError:
                antwort = _bereinigen(antwort, schutzwerte)
        with self._lock:
            self._vorgaenge.append(Schreibvorgang(
                datetime.now().astimezone(), mitglied_id, mitglied, system, methode,
                _bereinigen(endpunkt, schutzwerte), _bereinigen(deepcopy(payload), schutzwerte),
                status, antwort, fehler,
            ))

    def vorgaenge(self, mitglied_id: int | None = None) -> list[Schreibvorgang]:
        with self._lock:
            return deepcopy([
                eintrag for eintrag in self._vorgaenge
                if mitglied_id is None or eintrag.mitglied_id == mitglied_id
            ])
