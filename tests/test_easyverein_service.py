import json
import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from nami_easyverein_sync.easyverein_service import (
    AenderungsFehler, AnlageDaten, AnlageFehler, EasyVereinFehler, EasyVereinStatus, FeldzuordnungOhneMitglied,
    _referenz_id, _vergleichsdaten, gruppen_laden, mitglied_anlegen, mitgliedsgruppen_laden,
    kontakt_eindeutig_pruefen, mitgliedsaenderungen_schreiben, mitgliedsnummern_laden,
    schluessel_speichern,
)
from nami_easyverein_sync.einstellungen import Gruppe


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


def anlage_daten(**aenderungen):
    daten = dict(
        nummer="00123", nami_vorname="Anna", nami_nachname="Muster",
        vorname="Anna", nachname="Muster", anmeldename="anna-muster",
        geburtsdatum=date(2012, 4, 3), eintrittsdatum=date(2020, 1, 2),
        strasse="Musterweg 1", plz="01234", ort="Musterort", gruppen_ids=(4,),
    )
    daten.update(aenderungen)
    return AnlageDaten(**daten)


def anlage_session(*, kontakte=None, zuordnungen=None):
    session = MagicMock()
    session.get.side_effect = [
        seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
        seite([{"id": 2}]),
        seite(zuordnungen if zuordnungen is not None else []),
        seite(kontakte if kontakte is not None else [
            {"id": 3, "first_name": "Andere", "family_name": "Person"}]),
        seite([{"id": 4}]),
    ]
    def erstellt(daten):
        antwort = MagicMock(status_code=201)
        antwort.json.return_value = daten
        antwort.text = json.dumps(daten)
        return antwort
    session.post.side_effect = [
        erstellt({"id": 11}), erstellt({"id": 22}),
        erstellt([{"status": 201, "data": {"success": True}}]), erstellt({"id": 33}),
    ]
    return session


class MitgliedsgruppenTests(unittest.TestCase):
    def laden(self, daten):
        session = MagicMock()
        session.get.return_value = seite(daten)
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsgruppen_laden("test-token", 2, heute=date(2026, 12, 23))
        return result, session

    def test_alle_aktuellen_gruppen_mit_zuordnungs_id(self):
        def eintrag(id_, name, start=None, end=None):
            return {
                "id": id_, "user_object": f"{BASE}/member/2",
                "member_group": {"id": id_ + 10, "name": name},
                "start": start, "end": end,
            }

        ergebnis, session = self.laden([
            eintrag(1, "Stufe", "2020-01-01"),
            eintrag(2, "Andere Gruppe"),
            eintrag(3, "Abgelaufen", end="2026-12-23"),
            eintrag(4, "Zukünftig", start="2026-12-24"),
        ])
        self.assertEqual([(z.id, z.gruppe.name) for z in ergebnis], [
            (2, "Andere Gruppe"), (1, "Stufe"),
        ])
        self.assertEqual(ergebnis[1].beginn, date(2020, 1, 1))
        self.assertEqual(session.get.call_args.kwargs["params"]["user_object"], 2)

    def test_unlesbare_oder_fremde_zuordnung_wird_abgelehnt(self):
        basis = {
            "id": 1, "user_object": f"{BASE}/member/2",
            "member_group": {"id": 11, "name": "Stufe"}, "start": None, "end": None,
        }
        for aenderung in (
            {"user_object": f"{BASE}/member/3"},
            {"member_group": {"id": 11}},
            {"start": "ungültig"},
            {"start": "2027-01-01", "end": "2026-01-01"},
        ):
            with self.subTest(aenderung=aenderung), self.assertRaises(EasyVereinFehler):
                self.laden([{**basis, **aenderung}])
        with self.assertRaises(EasyVereinFehler):
            self.laden([basis, basis])


class MitgliedsaenderungsTests(unittest.TestCase):
    def test_nur_ausgewaehlte_felder_und_gruppen_schreiben(self):
        session = MagicMock()
        kontakt = MagicMock(status_code=200)
        kontakt.json.return_value = {"id": 3}
        entfernt = MagicMock(status_code=204)
        hinzugefuegt = MagicMock(status_code=201)
        hinzugefuegt.json.return_value = {"id": 99}
        session.request.side_effect = [kontakt, entfernt, hinzugefuegt]
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsaenderungen_schreiben(
                "token", 2, 3, {"vorname": "Anne"}, (20,), (1,),
            )
        self.assertEqual(len(result), 3)
        aufrufe = session.request.call_args_list
        self.assertEqual(aufrufe[0].args, ("PATCH", f"{BASE}/contact-details/3"))
        self.assertEqual(aufrufe[0].kwargs["json"], {"first_name": "Anne"})
        self.assertEqual(aufrufe[1].args, ("DELETE", f"{BASE}/member-group-assignment/20"))
        self.assertEqual(aufrufe[2].kwargs["json"], {"user_object": 2, "member_group": 1})

    def test_fehler_stoppt_nachfolgende_schritte(self):
        session = MagicMock()
        antwort = MagicMock(status_code=403)
        session.request.return_value = antwort
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaises(AenderungsFehler) as fehler:
                mitgliedsaenderungen_schreiben("token", 2, 3, {"vorname": "Anne"}, (20,), (1,))
        self.assertIn("403", str(fehler.exception))
        self.assertEqual(session.request.call_count, 1)

    def test_gemeinsam_genutzter_kontakt_sperrt_schreiben(self):
        session = MagicMock()
        session.get.return_value = seite([
            {"id": 2, "contact_details": f"{BASE}/contact-details/3"},
            {"id": 4, "contact_details": f"{BASE}/contact-details/3"},
        ])
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "nicht eindeutig"):
                kontakt_eindeutig_pruefen("token", 2, 3)
        session.request.assert_not_called()


class AnlageTests(unittest.TestCase):
    def ausfuehren(self, session, daten=None):
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            return mitglied_anlegen("test-token", daten or anlage_daten())

    def test_anlage_erfasst_payload_und_antwort_jedes_schrittes(self):
        session = anlage_session()
        vorgaenge = []
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            mitglied_anlegen("test-token", anlage_daten(), beobachter=lambda *v: vorgaenge.append(v))
        self.assertEqual(len(vorgaenge), 4)
        self.assertEqual([v[2] for v in vorgaenge], [
            "contact-details", "member", "member-custom-field-assignment/bulk-create",
            "member-group-assignment",
        ])
        self.assertEqual(vorgaenge[1][3]["contact_details"], 11)
        self.assertEqual(json.loads(vorgaenge[1][5]), {"id": 22})

    def test_anlage_schreibt_kontakt_mitglied_nummer_und_gruppe(self):
        session = anlage_session()
        self.ausfuehren(session)
        aufrufe = session.post.call_args_list
        self.assertEqual([aufruf.args[0].removeprefix(BASE + "/") for aufruf in aufrufe], [
            "contact-details", "member", "member-custom-field-assignment/bulk-create",
            "member-group-assignment",
        ])
        self.assertEqual(aufrufe[0].kwargs["json"]["zip"], "01234")
        self.assertEqual(aufrufe[1].kwargs["json"]["contact_details"], 11)
        self.assertEqual(aufrufe[1].kwargs["json"]["email_or_user_name"], "anna-muster")
        self.assertEqual(aufrufe[2].kwargs["json"]["entries"], [
            {"user_object": 22, "custom_field": 7, "value": "00123"}])
        self.assertEqual(aufrufe[3].kwargs["json"], {"user_object": 22, "member_group": 4})
        self.assertTrue(all(aufruf.kwargs["allow_redirects"] is False for aufruf in aufrufe))

    def test_anlage_meldet_pruefung_und_schreibschritte(self):
        session = anlage_session()
        fortschritt = []
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            mitglied_anlegen("test-token", anlage_daten(), fortschritt=fortschritt.append)
        self.assertIn("Dubletten", fortschritt[0])
        self.assertIn("Kontakt", fortschritt[1])
        self.assertIn("Mitglied", fortschritt[2])
        self.assertIn("DPSG-Nummer", fortschritt[3])
        self.assertIn("Gruppe", fortschritt[4])

    def test_bereits_vorhandene_nummer_sperrt_auch_ohne_aktiven_status(self):
        session = anlage_session(zuordnungen=[zuordnung(2, "00123")])
        with self.assertRaisesRegex(AnlageFehler, "bereits"):
            self.ausfuehren(session, anlage_daten(nummer=" 00123 "))
        session.post.assert_not_called()

    def test_gleicher_name_oder_unlesbarer_kontakt_sperrt(self):
        faelle = (
            [{"id": 3, "first_name": "  ANNA ", "family_name": "muster"}],
            [{"id": 3, "first_name": None, "family_name": "Muster"}],
            [{"id": 3, "first_name": "", "family_name": "Muster"}],
        )
        for kontakte in faelle:
            with self.subTest(kontakte=kontakte):
                session = anlage_session(kontakte=kontakte)
                with self.assertRaises(AnlageFehler):
                    self.ausfuehren(session)
                session.post.assert_not_called()

    def test_urspruenglicher_name_bleibt_auch_nach_bearbeitung_geschuetzt(self):
        session = anlage_session(kontakte=[
            {"id": 3, "first_name": "Anna", "family_name": "Muster"}])
        with self.assertRaisesRegex(AnlageFehler, "Kontakt"):
            self.ausfuehren(session, anlage_daten(vorname="Anne"))
        session.post.assert_not_called()

    def test_unlesbare_feldzuordnung_blockiert_schreiben(self):
        session = anlage_session(zuordnungen=[{
            "id": 1, "value": "andere", "user_object": None,
            "custom_field": f"{BASE}/custom-field/7",
        }])
        with self.assertRaisesRegex(AnlageFehler, "kein lesbares Mitglied"):
            self.ausfuehren(session)
        session.post.assert_not_called()

    def test_timeout_nach_kontakt_meldet_teilanlage_ohne_wiederholung(self):
        import requests
        session = anlage_session()
        erster_aufruf = list(session.post.side_effect)[0]
        session.post.side_effect = [erster_aufruf, requests.Timeout()]
        with self.assertRaises(AnlageFehler) as fehler:
            self.ausfuehren(session)
        self.assertTrue(fehler.exception.schreibversuch)
        self.assertIn("Bestätigte Schritte: Kontakt (ID 11)", str(fehler.exception))
        self.assertEqual(session.post.call_count, 2)

    def test_bulk_teilfehler_stoppt_vor_gruppenzuordnung(self):
        session = anlage_session()
        antworten = list(session.post.side_effect)
        antworten[2].json.return_value = [{"status": 400, "data": {}}]
        session.post.side_effect = antworten
        with self.assertRaises(AnlageFehler) as fehler:
            self.ausfuehren(session)
        self.assertTrue(fehler.exception.schreibversuch)
        self.assertIn("Kontakt (ID 11), Mitglied (ID 22)", str(fehler.exception))
        self.assertEqual(session.post.call_count, 3)

    def test_fehlende_gruppe_oder_leserecht_sperrt_vor_dem_schreiben(self):
        import requests
        for zugriff in ("gruppe", "rechte"):
            with self.subTest(zugriff=zugriff):
                session = anlage_session()
                antworten = list(session.get.side_effect)
                if zugriff == "gruppe":
                    antworten[-1] = seite([])
                else:
                    antworten[0].raise_for_status.side_effect = requests.HTTPError("403")
                session.get.side_effect = antworten
                with self.assertRaises(AnlageFehler) as fehler:
                    self.ausfuehren(session)
                self.assertFalse(fehler.exception.schreibversuch)
                session.post.assert_not_called()

    def test_schreibberechtigungsfehler_zeigt_schritt_und_http_status(self):
        session = anlage_session()
        antworten = list(session.post.side_effect)
        antworten[1].status_code = 403
        session.post.side_effect = antworten
        with self.assertRaises(AnlageFehler) as fehler:
            self.ausfuehren(session)
        self.assertIn("HTTP 403", str(fehler.exception))
        self.assertIn("Schreibrechte", str(fehler.exception))
        self.assertIn("Kontakt (ID 11)", str(fehler.exception))
        self.assertEqual(session.post.call_count, 2)

    def test_fehlender_anmeldename_verhindert_schon_vorpruefung(self):
        session = anlage_session()
        with self.assertRaises(AnlageFehler):
            self.ausfuehren(session, anlage_daten(anmeldename=" "))
        session.get.assert_not_called()
        session.post.assert_not_called()

    def test_zu_lange_kontaktfelder_werden_vor_dem_schreiben_abgelehnt(self):
        session = anlage_session()
        with self.assertRaisesRegex(AnlageFehler, "Postleitzahl"):
            self.ausfuehren(session, anlage_daten(plz="1" * 21))
        session.get.assert_not_called()
        session.post.assert_not_called()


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
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            mitgliedsnummern_laden("test-token", feldname="Andere Nummer")
        self.assertEqual(session.get.call_args_list[0].kwargs["params"]["name"], "Andere Nummer")

    def test_gruppen_laden_mit_paginierung_und_gleichen_namen(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 2, "name": "Rover"}], f"{BASE}/member-group?page=2"),
            seite([{"id": 1, "name": "Rover"}]),
        ]
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
                with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
                    factory.return_value.__enter__.return_value = session
                    with self.assertRaises(EasyVereinFehler):
                        gruppen_laden("test-token")

    def test_schluessel_wird_im_windows_speicher_abgelegt(self):
        with patch("nami_easyverein_sync.easyverein_service.WinVaultKeyring") as vault:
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
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
        rohdaten = {}
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden(
                "test-token", date(2026, 12, 22), nummern={"123", "456"}, rohdaten=rohdaten,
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
        self.assertEqual(rohdaten["123"]["Mitgliedschaft"], [mitglied(1)])
        self.assertEqual(rohdaten["123"]["Feldzuordnungen"], [zuordnung(1, "123")])
        self.assertEqual(rohdaten["123"]["Vergleichsdaten"][0]["contact_details"], kontakt)
        self.assertIn("nicht eindeutig", rohdaten["456"]["Hinweis"])
        self.assertNotIn("Mitgliedschaft", rohdaten["456"])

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
                with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
                with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
                with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden("test-token")
        self.assertIsNone(result.erneuerung_empfohlen)

    def test_falsche_felddefinition_nicht_als_leere_liste_werten(self):
        session = MagicMock()
        session.get.return_value = seite([])
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
                with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "Mitglieds-IDs"):
                mitgliedsnummern_laden("test-token")
        self.assertEqual(session.get.call_count, 2)

    def test_ungueltiger_eintrag_in_ergebnisliste_wird_abgelehnt(self):
        session = MagicMock()
        session.get.return_value = seite(["kein Mitgliedsobjekt"])
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "unerwartetes Format"):
                mitgliedsnummern_laden("test-token")
        self.assertEqual(session.get.call_count, 1)

    def test_fremde_folgeseite_wird_nicht_aufgerufen(self):
        session = MagicMock()
        session.get.return_value = seite([], "https://example.org/api/v3.0/custom-field?page=2")
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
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
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaisesRegex(EasyVereinFehler, "anderen Feld"):
                mitgliedsnummern_laden("test-token")

    def test_fehlende_mitgliedsreferenzen_werden_als_ungeklaert_gemeldet(self):
        session = MagicMock()
        ohne_mitglied = [
            {**zuordnung(11, " 123 "), "user_object": None},
            {**zuordnung(12, "456"), "user_object": None},
            {**zuordnung(13, ""), "user_object": None},
        ]
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1)]),
            seite([zuordnung(1, "123"), *ohne_mitglied]),
        ]
        rohdaten = {}
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            result = mitgliedsnummern_laden("test-token", unzugeordnete_rohdaten=rohdaten)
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
        self.assertEqual(set(rohdaten), {11, 12, 13})
        self.assertEqual(rohdaten[11]["Feldzuordnung"], ohne_mitglied[0])
        self.assertEqual(rohdaten[13]["Feldzuordnung"], ohne_mitglied[2])
        self.assertEqual(rohdaten[11]["Mitgliedsnummernfeld"]["id"], 7)
        self.assertNotIn(1, rohdaten)

    def test_ungueltige_nichtleere_mitgliedsreferenz_bleibt_fehler(self):
        session = MagicMock()
        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([mitglied(1)]),
            seite([{**zuordnung(1, "123"), "user_object": "https://example.org/member/1"}]),
        ]
        with patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory:
            factory.return_value.__enter__.return_value = session
            with self.assertRaises(EasyVereinFehler):
                mitgliedsnummern_laden("test-token")


if __name__ == "__main__":
    unittest.main()
