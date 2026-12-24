import unittest
from functools import partial
from unittest.mock import MagicMock, patch

import requests

from nami_easyverein_sync.api_daten import ApiDaten
from nami_easyverein_sync.easyverein_service import AenderungsFehler, mitgliedsaenderungen_schreiben


class ApiDatenTests(unittest.TestCase):
    def test_feldzuordnung_und_mitglied_mit_gleicher_id_bleiben_getrennt(self):
        speicher = ApiDaten()
        speicher.lesedaten_setzen("easyVerein", {
            11: {"mitglied": "Anna"},
            ("feldzuordnung", 11): {"value": "123", "token": "geheim"},
        })
        self.assertEqual(speicher.lesedaten("easyVerein", 11)[1], {"mitglied": "Anna"})
        self.assertEqual(speicher.lesedaten("easyVerein", ("feldzuordnung", 11))[1],
                         {"value": "123", "token": "[geschützt]"})
        speicher.lesedaten_leeren("easyVerein")
        self.assertIsNone(speicher.lesedaten("easyVerein", 11))
        self.assertIsNone(speicher.lesedaten("easyVerein", ("feldzuordnung", 11)))

    def test_sitzungsspeicher_trennt_mitglieder_und_schuetzt_zugangsdaten(self):
        speicher = ApiDaten()
        quelle = {1: {"name": "Anna", "password": "geheim", "info": "token-123"}}
        speicher.lesedaten_setzen("NaMi", quelle, schutzwerte=("token-123",))
        quelle[1]["name"] = "Geändert"
        daten = speicher.lesedaten("NaMi", 1)[1]
        self.assertEqual(daten, {
            "name": "Anna", "password": "[geschützt]", "info": "[geschützt]",
        })
        self.assertIsNone(speicher.lesedaten("NaMi", 2))
        speicher.schreiben(
            1, "Anna", "easyVerein", "PATCH", "member/1", {"name": "Anna"},
            403, '{"token":"wert","message":"token-123"}',
            schutzwerte=("token-123",),
        )
        self.assertNotIn("token-123", speicher.vorgaenge(1)[0].antwort)
        self.assertNotIn('"wert"', speicher.vorgaenge(1)[0].antwort)
        self.assertEqual(speicher.vorgaenge(2), [])
        speicher.lesedaten_leeren("NaMi")
        self.assertIsNone(speicher.lesedaten("NaMi", 1))
        self.assertEqual(len(speicher.vorgaenge()), 1)

    def test_schreibschritte_und_timeout_bleiben_nach_teilfehler_erhalten(self):
        session = MagicMock()
        antwort = MagicMock(status_code=200, text='{"id": 3}')
        antwort.json.return_value = {"id": 3}
        session.request.side_effect = [antwort, requests.Timeout()]
        speicher = ApiDaten()
        beobachter = partial(speicher.schreiben, 1, "Anna")
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaises(AenderungsFehler):
                mitgliedsaenderungen_schreiben(
                    "token", 2, 3, {"vorname": "Anne"}, (20,), (),
                    beobachter=beobachter,
                )
        vorgaenge = speicher.vorgaenge(1)
        self.assertEqual(len(vorgaenge), 2)
        self.assertEqual((vorgaenge[0].methode, vorgaenge[0].status), ("PATCH", 200))
        self.assertEqual(vorgaenge[0].payload, {"first_name": "Anne"})
        self.assertEqual((vorgaenge[1].methode, vorgaenge[1].status), ("DELETE", None))
        self.assertIsNone(vorgaenge[1].antwort)
        self.assertEqual(vorgaenge[1].fehler, "Timeout")
        self.assertEqual(session.request.call_count, 2)

