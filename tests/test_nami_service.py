import unittest
from datetime import date
from itertools import count
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from marshmallow import ValidationError
from pynami.constants import DEFAULT_PARAMS
from requests.exceptions import RequestException

from nami_easyverein_sync.nami_service import (
    Mitglied, NaMiFortschritt, _mitgliederseite, filtern, ist_leiter, mitglieder_laden,
    mitglied_aktualisieren, stufen,
    zugangsdaten_laden, zugangsdaten_speichern,
)


def eintrag(id_, status="Aktiv"):
    return SimpleNamespace(
        id=id_, mitgliedsNummer=id_ + 100, vorname="Anna", nachname="Muster",
        geburtsDatum=date(2012, 4, 3), beitragsarten="", stufe="Wölflinge",
        status=status,
    )


class FakeNaMi:
    def __init__(self, config):
        self.s = SimpleNamespace(
            request=lambda *args, **kwargs: None, close=lambda: None, get=self.get_detail,
        )
        self.grpId = 1234
        self.seiten = [[eintrag(1)], [eintrag(2, "Inaktiv")], []]
        self.abrufe = []
        self.detailabrufe = []
        self.abgemeldet = False

    def auth(self, username, password):
        self.auth_params = dict(DEFAULT_PARAMS)

    def search_all(self, **kwargs):
        self.abrufe.append((dict(DEFAULT_PARAMS), kwargs))
        return self.seiten.pop(0)

    def get_detail(self, url, params=None):
        if url.endswith("/flist"):
            return []
        id_ = int(url.rsplit("/", 1)[-1])
        self.detailabrufe.append(id_)
        return {
            "beitragsart": {1: "Normal", 2: "Ermäßigt"}[id_],
            "eintrittsdatum": "2021-06-01 00:00:00",
            "strasse": "Musterstraße 7a",
            "plz": "01234",
            "ort": "Musterstadt",
            "kontoverbindung": {
                "id": 1, "institut": None, "kontoinhaber": None, "kontonummer": None,
                "bankleitzahl": None, "iban": None, "bic": None,
            },
        }

    def _check_response(self, response):
        return response

    def logout(self):
        self.abgemeldet = True


class NaMiServiceTests(unittest.TestCase):
    def test_rohdaten_enthalten_nur_suchergebnis_des_zugehoerigen_mitglieds(self):
        nami = FakeNaMi({})
        seiten = iter([[eintrag(1)], [eintrag(2, "Inaktiv")], []])

        def suchen(**_kwargs):
            ergebnis = next(seiten)
            nami._check_response([
                {"id": e.id, "entries_vorname": e.vorname} for e in ergebnis
            ])
            return ergebnis

        nami.search_all = suchen
        rohdaten = {}
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder_laden("123", "passwort", rohdaten=rohdaten)
        self.assertEqual(set(rohdaten), {1})
        self.assertEqual(rohdaten[1]["Suchergebnis (Ausschnitt)"], [
            {"id": 1, "entries_vorname": "Anna"},
        ])
        self.assertEqual(rohdaten[1]["Mitgliedsdetails"]["beitragsart"], "Normal")
        self.assertEqual(rohdaten[1]["Tätigkeitslisten"], [[]])

    def test_ausgewaehlte_felder_schreiben_und_andere_erhalten(self):
        mitglied = Mitglied(
            "123", "Anna", "Muster", date(2012, 4, 3), "", "", "Aktiv",
            eintrittsdatum=date(2020, 1, 1), strasse="A 1", plz="12345", ort="Ort", id=9,
        )
        daten = {
            "id": 9, "mitgliedsNummer": 123, "status": "Aktiv", "version": 2,
            "vorname": "Anna", "nachname": "Muster", "geburtsDatum": "2012-04-03 00:00:00",
            "eintrittsdatum": "2020-01-01 00:00:00", "strasse": "A 1",
            "plz": "12345", "ort": "Ort", "telefon1": "012345",
        }
        nami = MagicMock()
        nami.grpId = 12
        nami.s.get.return_value = daten
        nami._check_response.side_effect = lambda antwort: antwort
        request = nami.s.request
        request.return_value.status_code = 200
        request.return_value.text = '{"success": true}'
        vorgaenge = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglied_aktualisieren(
                "123", "pass", mitglied, {"vorname": "Anne", "geburtsdatum": None},
                beobachter=lambda *daten: vorgaenge.append(daten),
            )
        inhalt = request.call_args.kwargs["json"]
        self.assertEqual(inhalt["vorname"], "Anne")
        self.assertIsNone(inhalt["geburtsDatum"])
        self.assertEqual(inhalt["telefon1"], "012345")
        self.assertEqual(inhalt["version"], 2)
        self.assertEqual(request.call_args.args[0], "PUT")
        self.assertEqual(vorgaenge[0][:2], ("NaMi", "PUT"))
        self.assertEqual(vorgaenge[0][3:6], (inhalt, 200, '{"success": true}'))

    def test_zwischenzeitliche_aenderung_verhindert_schreibzugriff(self):
        mitglied = Mitglied("123", "Anna", "Muster", None, "", "", "Aktiv", id=9)
        nami = MagicMock()
        nami.grpId = 12
        nami.s.get.return_value = {
            "id": 9, "mitgliedsNummer": 123, "status": "Aktiv", "version": 2,
            "vorname": "Anders", "nachname": "Muster", "geburtsDatum": None,
            "eintrittsdatum": None, "strasse": "", "plz": "", "ort": "",
        }
        nami._check_response.side_effect = lambda antwort: antwort
        request = nami.s.request
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            with self.assertRaisesRegex(ValueError, "geändert"):
                mitglied_aktualisieren("123", "pass", mitglied, {"vorname": "Anne"})
        request.assert_not_called()

    def test_suche_mit_leerem_geburtsdatum_erneut_lesen(self):
        nami = MagicMock()
        nami.grpId = 12
        nami.search_all.side_effect = ValidationError({0: {"entries_geburtsDatum": ["null"]}})
        nami.s.get.return_value = [{"id": 9, "entries_id": 9, "entries_geburtsDatum": None}]
        nami._check_response.side_effect = lambda antwort: antwort
        ergebnis = _mitgliederseite(nami, 1, 0)
        self.assertEqual(ergebnis[0].id, 9)
        self.assertIsNone(ergebnis[0].geburtsDatum)

    def test_zugangsdaten_werden_zusammen_gespeichert_und_geladen(self):
        with patch("nami_easyverein_sync.nami_service.WinVaultKeyring") as vault:
            zugangsdaten_speichern(" 00123 ", " passwort ")
            service, user, daten = vault.return_value.set_password.call_args.args
            vault.return_value.get_password.return_value = daten
            self.assertEqual(zugangsdaten_laden(), ("00123", " passwort "))
            vault.return_value.get_password.assert_called_once_with(service, user)

    def test_zugangsdaten_fehlend_oder_beschaedigt(self):
        with patch("nami_easyverein_sync.nami_service.WinVaultKeyring") as vault:
            vault.return_value.get_password.return_value = None
            self.assertIsNone(zugangsdaten_laden())
            for daten in ('{}', '{"nummer":"123","passwort":""}', '[]', 'invalid'):
                with self.subTest(daten=daten):
                    vault.return_value.get_password.return_value = daten
                    with self.assertRaises(ValueError):
                        zugangsdaten_laden()
            for nummer, passwort in (("", "passwort"), ("123", "")):
                with self.assertRaises(ValueError):
                    zugangsdaten_speichern(nummer, passwort)
            vault.return_value.set_password.assert_not_called()

    def test_paginierung_und_abmeldung(self):
        nami = FakeNaMi({})
        nami.seiten[1][0].status = "Aktiv"
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder = mitglieder_laden("123", "passwort")
        self.assertEqual([m.nummer for m in mitglieder], ["101", "102"])
        self.assertEqual(mitglieder[0].geburtsdatum, date(2012, 4, 3))
        self.assertEqual([m.beitragsart for m in mitglieder], ["Normal", "Ermäßigt"])
        self.assertEqual(mitglieder[0].eintrittsdatum, date(2021, 6, 1))
        self.assertEqual((mitglieder[0].strasse, mitglieder[0].plz, mitglieder[0].ort),
                         ("Musterstraße 7a", "01234", "Musterstadt"))
        self.assertEqual(nami.detailabrufe, [1, 2])
        self.assertEqual([aufruf[1]["start"] for aufruf in nami.abrufe], [0, 1, 2])
        self.assertTrue(nami.abgemeldet)
        self.assertEqual(DEFAULT_PARAMS, {"page": 1, "start": 0, "limit": 10000})

    def test_inaktive_und_unbekannte_status_werden_ohne_detailabruf_ausgeschlossen(self):
        nami = FakeNaMi({})
        nami.seiten = [[eintrag(1, " aktiv "), eintrag(2, "Inaktiv")],
                       [eintrag(3, ""), eintrag(4, "Unbekannt")], []]
        fortschritte = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder = mitglieder_laden("123", "passwort", fortschritt=fortschritte.append)
        self.assertEqual([m.nummer for m in mitglieder], ["101"])
        self.assertEqual(nami.detailabrufe, [1])
        self.assertEqual(fortschritte, [NaMiFortschritt(0, 1), NaMiFortschritt(1, 1)])

    def test_nur_inaktive_mitglieder_ergeben_leere_liste(self):
        nami = FakeNaMi({})
        nami.seiten = [[eintrag(2, "Inaktiv")], []]
        fortschritte = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder = mitglieder_laden("123", "passwort", fortschritt=fortschritte.append)
        self.assertEqual(mitglieder, [])
        self.assertEqual(nami.detailabrufe, [])
        self.assertEqual(fortschritte, [NaMiFortschritt(0, 0)])

    def test_inaktive_dublette_sperrt_gezielten_abruf_und_markiert_aktives_mitglied(self):
        def fake():
            nami = FakeNaMi({})
            duplikat = eintrag(2, "Inaktiv")
            duplikat.mitgliedsNummer = 101
            nami.seiten = [[eintrag(1)], [duplikat], []]
            return nami

        nami = fake()
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder = mitglieder_laden("123", "passwort")
        self.assertEqual([mitglied.nummer for mitglied in mitglieder], ["101"])
        self.assertTrue(mitglieder[0].nummer_mehrfach)
        self.assertEqual(nami.detailabrufe, [1])
        nami = fake()
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            with self.assertRaisesRegex(ValueError, "nicht eindeutig"):
                mitglieder_laden("123", "passwort", zielnummer="101")
        self.assertEqual(nami.detailabrufe, [])

    def test_einzelmitglied_laedt_details_nur_fuer_treffer_auf_allen_seiten(self):
        nami = FakeNaMi({})
        nami.seiten = [[eintrag(i) for i in range(3, 53)],
                       [eintrag(1)] + [eintrag(i) for i in range(53, 103)], []]
        messungen = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder = mitglieder_laden("123", "passwort", zielnummer="101", messung=messungen.append)
        self.assertEqual([m.nummer for m in mitglieder], ["101"])
        self.assertEqual(nami.detailabrufe, [1])
        self.assertEqual(messungen[0].mitgliedersuche.anzahl, 3)
        self.assertEqual(messungen[0].mitgliederdetails.anzahl, 1)
        self.assertEqual(messungen[0].taetigkeitslisten.anzahl, 1)

    def test_einzelmitglied_findet_doppelte_nummern_auch_auf_folgeseiten(self):
        nami = FakeNaMi({})
        duplikat = eintrag(2)
        duplikat.mitgliedsNummer = 101
        nami.seiten = [[eintrag(1)], [duplikat], []]
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            with self.assertRaisesRegex(ValueError, "nicht eindeutig"):
                mitglieder_laden("123", "passwort", zielnummer="101")
        self.assertEqual(nami.detailabrufe, [])
        self.assertEqual(len(nami.abrufe), 3)

    def test_fortschritt_und_aggregierte_messung_fuer_alle_seiten(self):
        nami = FakeNaMi({})
        nami.seiten[1][0].status = "Aktiv"
        fortschritte = []
        messungen = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami), \
             patch("nami_easyverein_sync.nami_service.perf_counter", side_effect=count()):
            mitglieder = mitglieder_laden(
                "nummer", "passwort", fortschritt=fortschritte.append, messung=messungen.append
            )
        self.assertEqual(len(mitglieder), 2)
        self.assertEqual(fortschritte, [
            NaMiFortschritt(0, 2), NaMiFortschritt(1, 2), NaMiFortschritt(2, 2),
        ])
        self.assertEqual(len(messungen), 1)
        statistik = messungen[0]
        self.assertEqual(statistik.gesamtdauer, 15)
        self.assertEqual((statistik.mitgliedersuche.anzahl, statistik.mitgliedersuche.sekunden), (3, 3))
        self.assertEqual((statistik.mitgliederdetails.anzahl, statistik.mitgliederdetails.sekunden), (2, 2))
        self.assertEqual((statistik.taetigkeitslisten.anzahl, statistik.taetigkeitslisten.sekunden), (2, 2))
        self.assertEqual(statistik.taetigkeitsdetails.anzahl, 0)
        self.assertNotIn("Anna", repr(statistik))
        self.assertNotIn("passwort", repr(statistik))

    def test_fehler_meldet_teilmessung_ohne_falschen_fortschritt(self):
        nami = FakeNaMi({})
        nami.seiten[1][0].status = "Aktiv"
        fortschritte = []
        messungen = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami), \
             patch.object(nami.s, "get", side_effect=RequestException("vertrauliche Antwort")):
            with self.assertRaises(RequestException):
                mitglieder_laden(
                    "nummer", "passwort", fortschritt=fortschritte.append, messung=messungen.append
                )
        self.assertEqual(fortschritte, [NaMiFortschritt(0, 2)])
        self.assertEqual(messungen[0].mitgliederdetails.anzahl, 1)
        self.assertEqual(messungen[0].taetigkeitslisten.anzahl, 0)
        self.assertNotIn("vertraulich", repr(messungen))
        self.assertTrue(nami.abgemeldet)

    def test_leere_mitgliederliste_meldet_null_von_null(self):
        nami = FakeNaMi({})
        nami.seiten = [[]]
        fortschritte = []
        messungen = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder = mitglieder_laden(
                "nummer", "passwort", fortschritt=fortschritte.append, messung=messungen.append
            )
        self.assertEqual(mitglieder, [])
        self.assertEqual(fortschritte, [NaMiFortschritt(0, 0)])
        self.assertEqual(messungen[0].mitgliedersuche.anzahl, 1)
        self.assertEqual(messungen[0].mitgliederdetails.anzahl, 0)

    def test_doppelte_seite_wird_als_fehler_gemeldet(self):
        nami = FakeNaMi({})
        nami.seiten = [[eintrag(1)], [eintrag(1)]]
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            with self.assertRaisesRegex(ValueError, "doppelte"):
                mitglieder_laden("123", "passwort")
        self.assertTrue(nami.abgemeldet)
        self.assertEqual([aufruf[1]["start"] for aufruf in nami.abrufe], [0, 1])

    def test_fehler_beim_detailabruf_wird_gemeldet(self):
        nami = FakeNaMi({})
        with patch.object(nami.s, "get", side_effect=RequestException("Detailabruf fehlgeschlagen")):
            with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
                with self.assertRaisesRegex(RequestException, "Detailabruf fehlgeschlagen"):
                    mitglieder_laden("123", "passwort")
        self.assertTrue(nami.abgemeldet)

    def test_fehlende_beitragsart_wird_gemeldet(self):
        nami = FakeNaMi({})
        with patch.object(nami.s, "get", return_value={}):
            with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
                with self.assertRaises(KeyError):
                    mitglieder_laden("123", "passwort")

    def test_fehlende_detailfelder_werden_nicht_als_leer_verglichen(self):
        nami = FakeNaMi({})
        original = nami.get_detail
        def get(url, params=None):
            daten = original(url, params)
            if isinstance(daten, dict):
                del daten["ort"]
            return daten
        nami.s.get = get
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglieder = mitglieder_laden("123", "passwort")
        self.assertIn("ort", mitglieder[0].unbekannte_felder)
        self.assertNotIn("strasse", mitglieder[0].unbekannte_felder)
        self.assertTrue(nami.abgemeldet)

    def test_filter_kombinieren_und_name_in_beiden_reihenfolgen(self):
        mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "Normal", "Wölflinge", "Aktiv"),
            Mitglied("2", "Ben", "Muster", None, "Ermäßigt", "Rover", "Inaktiv"),
        ]
        ergebnis = filtern(mitglieder, "muster anna", "Wölflinge", "aktiv", "Normal")
        self.assertEqual([m.nummer for m in ergebnis], ["1"])
        self.assertEqual(filtern(mitglieder, "", "Rover", "Aktiv", ""), [])

    def test_leiter_in_stufe_und_stufenfilter(self):
        leiter = Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv", True)
        ohne_stufe = Mitglied("2", "Ben", "Muster", None, "Normal", "", "Aktiv", True)
        ohne_leiter = Mitglied("3", "Clara", "Muster", None, "Normal", "Rover", "Aktiv")
        self.assertEqual(stufen(leiter), ("Rover", "Leiter"))
        self.assertEqual(stufen(ohne_stufe), ("Leiter",))
        self.assertEqual(stufen(ohne_leiter), ("Rover",))
        mitglieder = [leiter, ohne_stufe, ohne_leiter]
        self.assertEqual([m.nummer for m in filtern(mitglieder, "", "Leiter", "", "")], ["1", "2"])
        self.assertEqual([m.nummer for m in filtern(mitglieder, "", "Rover", "", "")], ["1", "3"])

    def test_leiter_nur_aktive_taetigkeit_der_eigenen_gruppierung(self):
        heute = date(2026, 12, 22)
        aktivitaeten = [
            {"id": 1, "entries_aktivVon": "2020-01-01 00:00:00",
             "entries_aktivBis": "2026-12-21 00:00:00"},
            {"id": 2, "entries_aktivVon": "2026-12-23 00:00:00",
             "entries_aktivBis": None},
            {"id": 3, "entries_aktivVon": "2020-01-01 00:00:00",
             "entries_aktivBis": None},
            {"id": 4, "entries_aktivVon": "2020-01-01 00:00:00",
             "entries_aktivBis": "2026-12-22 00:00:00"},
        ]
        details = {
            3: {"taetigkeitId": 6, "gruppierungId": 9999},
            4: {"taetigkeitId": 6, "gruppierungId": 1234},
        }
        aufrufe = []

        def get(url, params=None):
            aufrufe.append(url)
            if url.endswith("/flist"):
                return aktivitaeten if params["start"] == 0 else []
            return details[int(url.rsplit("/", 1)[-1])]

        nami = FakeNaMi({})
        nami.s.get = get
        self.assertTrue(ist_leiter(nami, 1, heute))
        self.assertEqual([url.rsplit("/", 1)[-1] for url in aufrufe], ["flist", "3", "4"])
        details[4]["taetigkeitId"] = 1
        self.assertFalse(ist_leiter(nami, 1, heute))

    def test_taetigkeiten_werden_vollstaendig_paginiert(self):
        nami = FakeNaMi({})
        starts = []

        def get(url, params=None):
            if url.endswith("/flist"):
                starts.append(params["start"])
                if params["start"] == 0:
                    return [{"id": 1, "entries_aktivVon": "2020-01-01 00:00:00",
                             "entries_aktivBis": None}]
                if params["start"] == 1:
                    return [{"id": 2, "entries_aktivVon": "2020-01-01 00:00:00",
                             "entries_aktivBis": None}]
                return []
            return {"taetigkeitId": 6 if url.endswith("/2") else 1, "gruppierungId": 1234}

        nami.s.get = get
        self.assertTrue(ist_leiter(nami, 1, date(2026, 12, 22)))
        self.assertEqual(starts, [0, 1])

    def test_mehrere_aktive_stufen_werden_geladen(self):
        nami = FakeNaMi({})
        nami.seiten = [[eintrag(1)], []]
        def get(url, params=None):
            if url.endswith("/flist"):
                return ([{"id": 11, "entries_aktivVon": "2020-01-01 00:00:00",
                          "entries_aktivBis": None},
                         {"id": 12, "entries_aktivVon": "2020-01-01 00:00:00",
                          "entries_aktivBis": None},
                         {"id": 13, "entries_aktivVon": "2020-01-01 00:00:00",
                          "entries_aktivBis": None}] if params["start"] == 0 else [])
            if url.endswith("/11"):
                return {"taetigkeitId": 1, "gruppierungId": 1234, "untergliederungId": 1}
            if url.endswith("/12"):
                return {"taetigkeitId": 1, "gruppierungId": 1234, "untergliederungId": "2"}
            if url.endswith("/13"):
                return {"taetigkeitId": 6, "gruppierungId": 1234, "untergliederungId": ""}
            return nami.get_detail(url, params)
        nami.s.get = get
        messungen = []
        with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
            mitglied = mitglieder_laden("123", "passwort", messung=messungen.append)[0]
        self.assertEqual(mitglied.aktive_stufen, ("Wölfling", "Jungpfadfinder"))
        self.assertEqual(stufen(mitglied), ("Wölflinge", "Jungpfadfinder", "Leiter"))
        self.assertEqual(messungen[0].taetigkeitslisten.anzahl, 2)
        self.assertEqual(messungen[0].taetigkeitsdetails.anzahl, 3)

    def test_fehlende_daten_sind_in_der_vorschau_erkennbar(self):
        nami = FakeNaMi({})
        nami.seiten = [[eintrag(1)], []]
        with patch.object(nami.s, "get", side_effect=lambda url, params=None:
                          [] if url.endswith("/flist") else {
                              "beitragsart": "Normal", "eintrittsdatum": None, "strasse": None,
                          }):
            with patch("nami_easyverein_sync.nami_service.NaMi", return_value=nami):
                mitglied = mitglieder_laden("123", "passwort")[0]
        self.assertIsNone(mitglied.eintrittsdatum)
        self.assertEqual((mitglied.strasse, mitglied.plz, mitglied.ort), ("", "", ""))


if __name__ == "__main__":
    unittest.main()
