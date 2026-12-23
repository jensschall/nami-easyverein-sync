import json
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from functools import partial
from time import perf_counter

from keyring.backends.Windows import WinVaultKeyring
from pynami.constants import DEFAULT_PARAMS, URLS
from pynami.nami import NaMi
from pynami.schemas.activity import ActivitySchema, SearchActivitySchema
from pynami.schemas.mgl import MitgliedSchema


_SERVICE = "NaMi-Mitgliederliste"
_USER = "NaMi-Anmeldung"


def zugangsdaten_speichern(nummer: str, passwort: str) -> None:
    """Speichert NaMi-Zugangsdaten im Windows-Anmeldeinformationsspeicher."""
    nummer = nummer.strip()
    if not nummer or not passwort:
        raise ValueError("Mitgliedsnummer und Passwort dürfen nicht leer sein.")
    daten = json.dumps({"nummer": nummer, "passwort": passwort}, ensure_ascii=True)
    WinVaultKeyring().set_password(_SERVICE, _USER, daten)


def zugangsdaten_laden() -> tuple[str, str] | None:
    """Lädt gespeicherte NaMi-Zugangsdaten oder gibt ``None`` zurück."""
    daten = WinVaultKeyring().get_password(_SERVICE, _USER)
    if daten is None:
        return None
    eintrag = json.loads(daten)
    if (not isinstance(eintrag, dict) or not isinstance(eintrag.get("nummer"), str)
            or not eintrag["nummer"].strip() or not isinstance(eintrag.get("passwort"), str)
            or not eintrag["passwort"]):
        raise ValueError("Gespeicherte NaMi-Zugangsdaten sind ungültig.")
    return eintrag["nummer"], eintrag["passwort"]


@dataclass(frozen=True)
class Mitglied:
    nummer: str
    vorname: str
    nachname: str
    geburtsdatum: date | None
    beitragsart: str
    stufe: str
    status: str
    leiter: bool = False
    eintrittsdatum: date | None = None
    strasse: str = ""
    plz: str = ""
    ort: str = ""
    aktive_stufen: tuple[str, ...] = ()
    unbekannte_felder: frozenset[str] = frozenset()


@dataclass(frozen=True)
class NaMiFortschritt:
    verarbeitet: int
    gesamt: int


@dataclass
class AnfrageMessung:
    anzahl: int = 0
    sekunden: float = 0.0


@dataclass
class NaMiLadeStatistik:
    gesamtdauer: float = 0.0
    mitgliedersuche: AnfrageMessung = field(default_factory=AnfrageMessung)
    mitgliederdetails: AnfrageMessung = field(default_factory=AnfrageMessung)
    taetigkeitslisten: AnfrageMessung = field(default_factory=AnfrageMessung)
    taetigkeitsdetails: AnfrageMessung = field(default_factory=AnfrageMessung)


@contextmanager
def _anfrage_messen(messung: AnfrageMessung | None) -> Generator[None, None, None]:
    if messung is None:
        yield
        return
    start = perf_counter()
    messung.anzahl += 1
    try:
        yield
    finally:
        messung.sekunden += perf_counter() - start


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def stufen(mitglied: Mitglied) -> tuple[str, ...]:
    werte = (mitglied.stufe,) if mitglied.stufe else ()
    for wert in mitglied.aktive_stufen:
        vorhandene = {w.casefold() for w in werte}
        if wert.casefold() not in vorhandene and not (
                wert.casefold() == "wölfling" and "wölflinge" in vorhandene):
            werte += (wert,)
    if mitglied.leiter and mitglied.stufe.casefold() != "leiter":
        werte += ("Leiter",)
    return werte


def aktive_taetigkeiten(
    nami: NaMi, mitglied_id: int, heute: date, *,
    statistik: NaMiLadeStatistik | None = None,
) -> Iterator[tuple[int, int | None]]:
    """Liefert aktive Tätigkeiten des Mitglieds in der eigenen Gruppierung."""
    url = f"{URLS['MGL_TAETIGKEITEN']}{mitglied_id}/"
    ids = set()
    start = 0
    page = 1
    while True:
        with _anfrage_messen(statistik.taetigkeitslisten if statistik else None):
            antwort = nami._check_response(nami.s.get(
                f"{url}flist", params={"page": page, "start": start, "limit": 500}
            ))
        if not antwort:
            return
        for eintrag in antwort:
            taetigkeit = SearchActivitySchema(
                only=("id", "entries_aktivVon", "entries_aktivBis")
            ).load({key: eintrag[key] for key in ("id", "entries_aktivVon", "entries_aktivBis")})
            if (
                isinstance(taetigkeit.id, bool)
                or not isinstance(taetigkeit.id, int)
                or taetigkeit.id <= 0
                or taetigkeit.id in ids
            ):
                raise ValueError("NaMi lieferte doppelte oder fehlende Tätigkeits-IDs.")
            ids.add(taetigkeit.id)
            if taetigkeit.aktivVon is None:
                raise ValueError("NaMi lieferte eine Tätigkeit ohne Beginn.")
            if taetigkeit.aktivVon > heute or (taetigkeit.aktivBis and taetigkeit.aktivBis < heute):
                continue
            with _anfrage_messen(statistik.taetigkeitsdetails if statistik else None):
                details = nami._check_response(nami.s.get(f"{url}{taetigkeit.id}"))
            zuordnung = ActivitySchema(only=("taetigkeitId", "gruppierungId")).load(
                {key: details[key] for key in ("taetigkeitId", "gruppierungId")}
            )
            if str(zuordnung.gruppierungId) == str(nami.grpId):
                untergliederung = (details.get("untergliederungId")
                                    if zuordnung.taetigkeitId in (1, 6) else None)
                if untergliederung not in (None, ""):
                    untergliederung = ActivitySchema(only=("untergliederungId",)).load(
                        {"untergliederungId": untergliederung}
                    ).untergliederungId
                else:
                    untergliederung = None
                yield zuordnung.taetigkeitId, untergliederung
        start += len(antwort)
        page += 1


def ist_leiter(nami: NaMi, mitglied_id: int, heute: date) -> bool:
    """Prüft, ob das Mitglied heute eine aktive Leitungstätigkeit hat."""
    return any(taetigkeit == 6 for taetigkeit, _ in aktive_taetigkeiten(nami, mitglied_id, heute))


def mitglieder_laden(
    nummer: str, passwort: str, *,
    fortschritt: Callable[[NaMiFortschritt], None] | None = None,
    messung: Callable[[NaMiLadeStatistik], None] | None = None,
) -> list[Mitglied]:
    """Lädt und normalisiert die Mitglieder der angemeldeten NaMi-Gruppierung."""
    nami = NaMi(config={})
    nami.s.request = partial(nami.s.request, timeout=20)
    angemeldet = False
    statistik = NaMiLadeStatistik()
    beginn = perf_counter()
    try:
        DEFAULT_PARAMS.clear()
        DEFAULT_PARAMS.update(page=1, start=0, limit=10000)
        nami.auth(username=nummer, password=passwort)
        angemeldet = True
        mitglieder = []
        ids = set()
        page = 1
        start = 0
        heute = date.today()
        suchergebnisse = []
        while True:
            DEFAULT_PARAMS.clear()
            with _anfrage_messen(statistik.mitgliedersuche):
                eintraege = nami.search_all(page=page, start=start, limit=500)
            if not eintraege:
                break
            for eintrag in eintraege:
                if eintrag.id is None or eintrag.id in ids:
                    raise ValueError("NaMi lieferte doppelte oder fehlende Mitglieds-IDs.")
                ids.add(eintrag.id)
            suchergebnisse.extend(eintraege)
            start += len(eintraege)
            page += 1
        gesamt = len(suchergebnisse)
        if fortschritt is not None:
            fortschritt(NaMiFortschritt(0, gesamt))
        for eintrag in suchergebnisse:
            url = URLS["GETMGL"].format(gruppierung=nami.grpId, mitglied=eintrag.id)
            with _anfrage_messen(statistik.mitgliederdetails):
                details = nami._check_response(nami.s.get(url))
            felder = ("beitragsart", "eintrittsdatum", "strasse", "plz", "ort")
            daten = {feld: details[feld] for feld in felder if feld in details}
            if daten.get("eintrittsdatum") in (None, ""):
                daten.pop("eintrittsdatum", None)
            daten["beitragsart"] = details["beitragsart"]
            stammdaten = MitgliedSchema(only=felder).load(daten)
            taetigkeiten = list(aktive_taetigkeiten(nami, eintrag.id, heute, statistik=statistik))
            stufen_namen = {1: "Wölfling", 2: "Jungpfadfinder", 3: "Pfadfinder", 4: "Rover"}
            aktive_stufen = tuple(dict.fromkeys(
                stufen_namen[untergliederung]
                for taetigkeit, untergliederung in taetigkeiten
                if taetigkeit in (1, 6) and untergliederung in stufen_namen
            ))
            mitglieder.append(Mitglied(
                nummer=_text(eintrag.mitgliedsNummer),
                vorname=_text(eintrag.vorname),
                nachname=_text(eintrag.nachname),
                geburtsdatum=eintrag.geburtsDatum,
                beitragsart=_text(stammdaten.beitragsart),
                stufe=_text(eintrag.stufe),
                status=_text(eintrag.status),
                leiter=any(taetigkeit == 6 for taetigkeit, _ in taetigkeiten),
                eintrittsdatum=getattr(stammdaten, "eintrittsdatum", None),
                strasse=_text(getattr(stammdaten, "strasse", None)),
                plz=_text(getattr(stammdaten, "plz", None)),
                ort=_text(getattr(stammdaten, "ort", None)),
                aktive_stufen=aktive_stufen,
                unbekannte_felder=frozenset(
                    feld for feld in ("eintrittsdatum", "strasse", "plz", "ort")
                    if feld not in details
                ) | (frozenset({"aktive_stufen"}) if any(
                    taetigkeit == 1 and untergliederung is None
                    for taetigkeit, untergliederung in taetigkeiten
                ) else frozenset()),
            ))
            if fortschritt is not None:
                fortschritt(NaMiFortschritt(len(mitglieder), gesamt))
        return mitglieder
    finally:
        DEFAULT_PARAMS.clear()
        DEFAULT_PARAMS.update(page=1, start=0, limit=10000)
        try:
            if angemeldet:
                nami.logout()
        finally:
            try:
                nami.s.close()
            finally:
                statistik.gesamtdauer = perf_counter() - beginn
                if messung is not None:
                    messung(statistik)


def filtern(mitglieder: list[Mitglied], name: str, stufe: str,
            status: str, beitragsart: str) -> list[Mitglied]:
    """Filtert Mitglieder nach Name, Stufe, Status und Beitragsart."""
    suchname = " ".join(name.casefold().split())
    return [
        m for m in mitglieder
        if (not suchname or suchname in f"{m.vorname} {m.nachname}".casefold()
            or suchname in f"{m.nachname} {m.vorname}".casefold())
        and (not stufe or stufe in stufen(m))
        and (not status or m.status.casefold() == status.casefold())
        and (not beitragsart or m.beitragsart == beitragsart)
    ]
