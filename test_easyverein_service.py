import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from easyverein_service import (
    EasyVereinFehler, EasyVereinStatus, FeldzuordnungOhneMitglied,
    _referenz_id, _vergleichsdaten, gruppen_laden, mitgliedsnummern_laden, schluessel_speichern,
)
from einstellungen import Gruppe


BASE = "https://easyverein.com/api/v3.0"


def seite(results, next_url=None, refresh=None):
    antwort = MagicMock(status_code=200)
    antwort.json.return_value = {"results": results, "next": next_url}
    antwort.headers = {} if refresh is None else {"token_refresh_needed": refresh}
    return antwort


def mitglied(id_, eintritt="2020-01-01", austritt=None, antrag=False):
    return {"id": id_, "join_date": eintritt, "resignation_date": austritt,
            "is_application": antrag}


def zuordnung(id_, nummer, feld=7):
    return {"id": id_, "value": nummer, "user_object": f"{BASE}/member/{id_}",
            "custom_field": f"{BASE}/custom-field/{feld}"}


class EasyVereinTests(unittest.TestCase):
    def test_referenzfehler_nennt_typ_und_ursache_ohne_rohdaten(self):
        faelle = (
            (7, "statt einer URL: Zahl"),
            ({"id": 7}, "statt einer URL: Objekt"),
            ("http://easyverein.com/api/v3.0/member-group/7", "kein HTTPS"),
            ("https://example.org/api/v3.0/member-group/7", "unerwarteter Host"),
            ("https://easyverein.com/api/v2.0/member-group/7", "unerwarteter API-Pfad"),
            (f"{BASE}/member-group/7?token=vertraulich", "Query oder Fragment"),
            (f"{BASE}/member-group/vertraulich", "ungültige Referenz-ID"),
            ("https://[ungueltig", "ungültiges URL-Format"),
        )
        for wert, grund in faelle:
            with self.subTest(grund=grund):
                with self.assertRaises(EasyVereinFehler) as fehler:
                    _referenz_id(wert, "member-group")
                meldung = str(fehler.exception)
                self.assertIn("member-group", meldung)
                self.assertIn(grund, meldung)
                self.assertNotIn("vertraulich", meldung)
                self.assertNotIn("example.org", meldung)

    def test_konfiguriertes_feld_wird_verwendet(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "Andere Nummer", "kind": "e"}]),
            seite([]), seite([]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            mitgliedsnummern_laden("test-token", feldname="Andere Nummer")
        self.assertEqual(session.get.call_args_list[0].kwargs["params"]["name"], "Andere Nummer")

    def test_gruppen_laden_mit_paginierung_und_gleichen_namen(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 2, "name": "Rover"}], f"{BASE}/member-group?page=2"),
            seite([{"id": 1, "name": "Rover"}]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = gruppen_laden("test-token")
        self.assertEqual(result, [Gruppe(1, "Rover"), Gruppe(2, "Rover")])
        self.assertEqual(session.get.call_args_list[0].args[0], f"{BASE}/member-group")

    def test_ungueltige_gruppen_werden_abgelehnt(self):
        for daten in ([{"id": True, "name": "Rover"}],
                      [{"id": 1, "name": ""}],
                      [{"id": 1, "name": "A"}, {"id": 1, "name": "B"}]):
            with self.subTest(daten=daten):
                session = MagicMock()
                session.get.return_value = seite(daten)
                with patch("easyverein_service.requests.Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    with self.assertRaises(EasyVereinFehler):
                        gruppen_laden("test-token")

    def test_schluessel_wird_im_windows_speicher_abgelegt(self):
        with patch("easyverein_service.WinVaultKeyring") as vault:
            schluessel_speichern("test-token")
        vault.return_value.set_password.assert_called_once_with(
            "NaMi-Mitgliederliste", "easyVerein-API", "test-token"
        )

    def test_abgleich_paginierung_status_und_doppelte_nummern(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1), mitglied(2), mitglied(3, austritt="2025-01-01"),
                   mitglied(4, eintritt=None), mitglied(5, antrag=True)],
                  f"{BASE}/member?limit=100&page=2"),
            seite([mitglied(6), mitglied(7, eintritt="2027-01-01")], refresh="True"),
            seite([zuordnung(1, "123"), zuordnung(2, "456"), zuordnung(3, "789"),
                   zuordnung(4, "333"), zuordnung(5, "444"), zuordnung(6, "456"),
                   zuordnung(7, "555")]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden("test-token", date(2026, 12, 22))
        self.assertEqual(result.status, {
            "123": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            "456": EasyVereinStatus.MEHRERE_TREFFER.value,
            "333": EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value,
        })
        self.assertTrue(result.erneuerung_empfohlen)
        self.assertEqual(session.get.call_args_list[2].kwargs["params"]["page"], 2)
        self.assertTrue(all(call.kwargs["allow_redirects"] is False
                            for call in session.get.call_args_list))

    def test_vergleichsdaten_werden_nur_fuer_eindeutige_treffer_geladen(self):
        session = MagicMock()
        kontakt = {"first_name": " Anna ", "family_name": "Muster",
                   "date_of_birth": "2012-04-03", "street": None,
                   "zip": "01234", "city": "Musterstadt"}
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1), mitglied(2), mitglied(3)]),
            seite([zuordnung(1, "123"), zuordnung(2, "456"), zuordnung(3, "456")]),
            seite([{**mitglied(1), "contact_details": kontakt,
                    "member_groups": [
                        {"member_group": f"{BASE}/member-group/4", "start": None, "end": None}
                    ]}]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden(
                "test-token", date(2026, 12, 22), nummern={"123", "456"}
            )
        self.assertEqual(set(result.mitglieder), {"123"})
        daten = result.mitglieder["123"]
        self.assertEqual((daten.vorname, daten.geburtsdatum, daten.strasse, daten.plz),
                         ("Anna", date(2012, 4, 3), "", "01234"))
        self.assertEqual(daten.gruppen_ids, frozenset({4}))
        self.assertFalse(daten.unbekannte_felder)
        params = session.get.call_args_list[3].kwargs["params"]
        query = params["query"]
        self.assertIn("contact_details{first_name", query)
        self.assertIn("member_groups{member_group,start,end}", query)
        self.assertEqual(params["id__in"], "1")

    def test_fehlende_felder_sind_nicht_bekannt_und_fremde_gruppenreferenz_fehlerhaft(self):
        fremde_gruppe = [{"member_group": "https://example.org/member-group/4",
                          "start": None, "end": None}]
        for gruppen, fehler in ((None, False), (fremde_gruppe, True)):
            with self.subTest(gruppen=gruppen):
                session = MagicMock()
                session.get.side_effect = [
                    seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
                    seite([mitglied(1)]),
                    seite([zuordnung(1, "123")]),
                    seite([{**mitglied(1),
                            "contact_details": {"first_name": None}, "member_groups": gruppen}]),
                ]
                with patch("easyverein_service.requests.Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    if fehler:
                        with self.assertRaises(EasyVereinFehler):
                            mitgliedsnummern_laden("test-token", nummern={"123"})
                    else:
                        daten = mitgliedsnummern_laden("test-token", nummern={"123"}).mitglieder["123"]
                        self.assertEqual(daten.vorname, "")
                        self.assertNotIn("vorname", daten.unbekannte_felder)
                        self.assertIn("nachname", daten.unbekannte_felder)
                        self.assertIsNone(daten.gruppen_ids)

    def test_gruppenzuordnungen_werden_nach_gueltigkeitszeitraum_verglichen(self):
        heute = date(2026, 12, 23)
        gruppen = [
            {"member_group": f"{BASE}/member-group/1", "start": None, "end": None},
            {"member_group": f"{BASE}/member-group/2", "start": "2026-12-23", "end": None},
            {"member_group": f"{BASE}/member-group/3", "start": "2026-12-24", "end": None},
            {"member_group": f"{BASE}/member-group/4", "start": None, "end": "2026-12-23"},
            {"member_group": f"{BASE}/member-group/5", "start": None, "end": "2026-12-24"},
        ]
        daten = _vergleichsdaten({**mitglied(1), "member_groups": gruppen}, heute)
        self.assertEqual(daten.gruppen_ids, frozenset({1, 2, 5}))

    def test_unvollstaendige_gruppenzuordnung_ist_nicht_pruefbar(self):
        heute = date(2026, 12, 23)
        for zuordnung in (
            {"member_group": f"{BASE}/member-group/1", "start": None},
            {"member_group": None, "start": None, "end": None},
        ):
            with self.subTest(zuordnung=zuordnung):
                daten = _vergleichsdaten({**mitglied(1), "member_groups": [zuordnung]}, heute)
                self.assertIsNone(daten.gruppen_ids)

    def test_mehrere_nummern_fuer_ein_mitglied_sind_nicht_eindeutig(self):
        for ohne_mitglied in (False, True):
            with self.subTest(ohne_mitglied=ohne_mitglied):
                session = MagicMock()
                zuordnungen = [zuordnung(1, "123"), zuordnung(1, "456")]
                if ohne_mitglied:
                    zuordnungen.append({**zuordnung(2, "456"), "user_object": None})
                session.get.side_effect = [
                    seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
                    seite([mitglied(1)]),
                    seite(zuordnungen),
                ]
                with patch("easyverein_service.requests.Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    result = mitgliedsnummern_laden("test-token", nummern={"123", "456"})
                self.assertEqual(set(result.status.values()), {EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR})
                self.assertFalse(result.mitglieder)
                self.assertEqual(session.get.call_count, 3)

    def test_vergleichsabruf_lehnt_fremde_ids_und_geaenderten_status_ab(self):
        for daten in ([mitglied(99)], [mitglied(1, austritt="2025-01-01")]):
            with self.subTest(daten=daten):
                session = MagicMock()
                session.get.side_effect = [
                    seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
                    seite([mitglied(1)]),
                    seite([zuordnung(1, "123")]),
                    seite(daten),
                ]
                with patch("easyverein_service.requests.Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    with self.assertRaises(EasyVereinFehler):
                        mitgliedsnummern_laden("test-token", date(2026, 12, 22), nummern={"123"})

    def test_nicht_mehr_lesbare_gruppen_werden_ausgewiesen(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1)]),
            seite([zuordnung(1, "123")]),
            seite([{**mitglied(1), "contact_details": {}, "member_groups": []}]),
            seite([{"id": 4}], refresh="true"),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden(
                "test-token", nummern={"123"}, gruppen_ids={4, 5}
            )
        self.assertEqual(result.nicht_lesbare_gruppen, frozenset({5}))
        self.assertTrue(result.erneuerung_empfohlen)
        self.assertEqual(session.get.call_args_list[4].kwargs["params"]["id__in"], "4,5")

    def test_fehlender_erneuerungshinweis_bleibt_unbekannt(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}], refresh="False"),
            seite([], refresh="False"),
            seite([]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden("test-token")
        self.assertIsNone(result.erneuerung_empfohlen)

    def test_falsche_felddefinition_nicht_als_leere_liste_werten(self):
        session = MagicMock()
        session.get.return_value = seite([])
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "nicht eindeutig"):
                mitgliedsnummern_laden("test-token")

    def test_ungueltige_feld_id_wird_abgelehnt(self):
        for feld_id in (True, 0, -1):
            with self.subTest(feld_id=feld_id):
                session = MagicMock()
                session.get.return_value = seite([
                    {"id": feld_id, "name": "DPSG Mitglieds-Nr.", "kind": "e"},
                ])
                with patch("easyverein_service.requests.Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    with self.assertRaisesRegex(EasyVereinFehler, "nicht eindeutig"):
                        mitgliedsnummern_laden("test-token")
                self.assertEqual(session.get.call_count, 1)

    def test_boolesche_mitglieds_id_wird_abgelehnt(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(True)]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "Mitglieds-IDs"):
                mitgliedsnummern_laden("test-token")
        self.assertEqual(session.get.call_count, 2)

    def test_ungueltiger_eintrag_in_ergebnisliste_wird_abgelehnt(self):
        session = MagicMock()
        session.get.return_value = seite(["kein Mitgliedsobjekt"])
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "unerwartetes Format"):
                mitgliedsnummern_laden("test-token")
        self.assertEqual(session.get.call_count, 1)

    def test_fremde_folgeseite_wird_nicht_aufgerufen(self):
        session = MagicMock()
        session.get.return_value = seite([], "https://example.org/api/v3.0/custom-field?page=2")
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "Folgeseite"):
                mitgliedsnummern_laden("test-token")
        self.assertEqual(session.get.call_count, 1)

    def test_fremde_feldzuordnung_wird_gemeldet(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1)]),
            seite([zuordnung(1, "123", feld=8)]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "anderen Feld"):
                mitgliedsnummern_laden("test-token")

    def test_fehlende_mitgliedsreferenzen_werden_als_ungeklaert_gemeldet(self):
        session = MagicMock()
        ohne_mitglied = [
            {**zuordnung(11, "123"), "user_object": None},
            {**zuordnung(12, "456"), "user_object": None},
            {**zuordnung(13, ""), "user_object": None},
        ]
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1)]),
            seite([zuordnung(1, "123"), *ohne_mitglied]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden("test-token")
        self.assertEqual(result.status, {
            "123": EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value,
            "456": EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value,
        })
        self.assertEqual(result.referenzen_ohne_mitglied, 3)
        self.assertEqual(result.unzugeordnete_felder, (
            FeldzuordnungOhneMitglied(11, "123"),
            FeldzuordnungOhneMitglied(12, "456"),
            FeldzuordnungOhneMitglied(13, ""),
        ))

    def test_ungueltige_nichtleere_mitgliedsreferenz_bleibt_fehler(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1)]),
            seite([{**zuordnung(1, "123"), "user_object": "https://example.org/member/1"}]),
        ]
        with patch("easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaises(EasyVereinFehler):
                mitgliedsnummern_laden("test-token")


if __name__ == "__main__":
    unittest.main()
