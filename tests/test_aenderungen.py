import unittest
from dataclasses import replace
from datetime import date
from unittest.mock import patch

from nami_easyverein_sync.aenderungen import (
    Auswahl, Feldaenderung, Momentaufnahme, Schreibfehler, aenderungen_ausfuehren,
    auswahl_pruefen, momentaufnahme_laden, vorgeschlagene_gruppen,
)
from nami_easyverein_sync.easyverein_service import (
    Abgleichsergebnis, AktuelleGruppenzuordnung, AenderungsFehler, EasyVereinMitglied, EasyVereinStatus,
)
from nami_easyverein_sync.einstellungen import Einstellungen, Gruppe
from nami_easyverein_sync.nami_service import Mitglied


def beispiel():
    nami = Mitglied(
        "123", "Anna", "Muster", date(2012, 1, 1), "", "Wölflinge", "Aktiv",
        strasse="A 1", plz="12345", ort="Ort", id=1,
    )
    easy = EasyVereinMitglied(
        vorname="Anne", nachname="Muster", geburtsdatum=date(2012, 1, 1),
        strasse="A 1", plz="12345", ort="Ort", gruppen_ids=frozenset({10, 11}),
        id=2, kontakt_id=3,
    )
    gruppen = (
        AktuelleGruppenzuordnung(20, Gruppe(10, "Andere"), None, None),
        AktuelleGruppenzuordnung(21, Gruppe(11, "Behalten"), None, None),
    )
    return Momentaufnahme(nami, easy, gruppen), Einstellungen(gruppen={"Wölfling": Gruppe(1, "Wölflinge")})


class AenderungenTests(unittest.TestCase):
    def test_momentaufnahme_erfordert_eindeutige_uebereinstimmende_gruppen(self):
        vorher, einstellungen = beispiel()
        ergebnis = Abgleichsergebnis(
            {"123": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN}, False,
            mitglieder={"123": vorher.easy},
        )
        fortschritt = []
        with patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[vorher.nami]) as laden, \
             patch("nami_easyverein_sync.aenderungen.mitgliedsnummern_laden", return_value=ergebnis), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=vorher.gruppen):
            self.assertEqual(momentaufnahme_laden(
                ("1", "pass"), "token", einstellungen, "123", fortschritt=fortschritt.append,
            ), vorher)
        laden.assert_called_once_with("1", "pass", zielnummer="123")
        self.assertEqual(len(fortschritt), 3)
        with patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[vorher.nami]), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsnummern_laden", return_value=ergebnis), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=()):
            with self.assertRaisesRegex(ValueError, "Gruppen"):
                momentaufnahme_laden(("1", "pass"), "token", einstellungen, "123")

    def test_doppelte_nami_nummer_verhindert_momentaufnahme(self):
        vorher, einstellungen = beispiel()
        with patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[
                vorher.nami, replace(vorher.nami, id=99)]), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsnummern_laden") as easy:
            with self.assertRaisesRegex(ValueError, "nicht eindeutig"):
                momentaufnahme_laden(("1", "pass"), "token", einstellungen, "123")
        easy.assert_not_called()

    def test_nur_eindeutige_fehlende_nami_gruppen_vorschlagen(self):
        vorher, einstellungen = beispiel()
        self.assertEqual(vorgeschlagene_gruppen(vorher, einstellungen), (1,))
        self.assertEqual(vorgeschlagene_gruppen(
            replace(vorher, nicht_lesbare_gruppen=frozenset({1})), einstellungen
        ), ())

    def test_leitergruppe_ist_einziger_hinzufuegevorschlag(self):
        vorher, einstellungen = beispiel()
        vorher = replace(vorher, nami=replace(vorher.nami, leiter=True))
        einstellungen = replace(einstellungen, gruppen={
            **einstellungen.gruppen, "Leiter": Gruppe(5, "Leitung"),
        })
        self.assertEqual(vorgeschlagene_gruppen(vorher, einstellungen), (5,))
        auswahl_pruefen(vorher, Auswahl(hinzufuegen=(5,)), einstellungen)
        with self.assertRaises(ValueError):
            auswahl_pruefen(vorher, Auswahl(hinzufuegen=(1,)), einstellungen)
        self.assertEqual(vorgeschlagene_gruppen(
            replace(vorher, nicht_lesbare_gruppen=frozenset({5})), einstellungen,
        ), ())

    def test_leitergruppe_wird_ohne_loeschen_anderer_gruppen_geschrieben(self):
        vorher, einstellungen = beispiel()
        vorher = replace(vorher, nami=replace(vorher.nami, leiter=True))
        einstellungen = replace(einstellungen, gruppen={
            **einstellungen.gruppen, "Leiter": Gruppe(5, "Leitung"),
        })
        easy_neu = replace(vorher.easy, gruppen_ids=frozenset({5, 10, 11}))
        gruppen_neu = (*vorher.gruppen, AktuelleGruppenzuordnung(25, Gruppe(5, "Leitung"), None, None))
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=vorher), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsaenderungen_schreiben", return_value=("Gruppe 5 hinzufügen",)) as schreiben, \
             patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[vorher.nami]), \
             patch("nami_easyverein_sync.aenderungen.einzelmitglied_laden", return_value=easy_neu), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=gruppen_neu):
            ergebnis = aenderungen_ausfuehren(
                ("1", "pass"), "token", einstellungen, vorher, Auswahl(hinzufuegen=(5,)),
            )
        self.assertEqual(ergebnis, ("Gruppe 5 hinzufügen",))
        self.assertEqual(schreiben.call_args.args[3:6], ({}, (), (5,)))

    def test_vollstaendige_auswahl_pruefen(self):
        vorher, einstellungen = beispiel()
        gueltig = Auswahl((Feldaenderung("vorname", "Andrea", True, True),), (20,), (1,))
        auswahl_pruefen(vorher, gueltig, einstellungen)
        for ungültig in (
            Auswahl(), Auswahl((Feldaenderung("vorname", "Andrea", False, False),)),
            Auswahl((Feldaenderung("nachname", "Neu", True, True),)),
            Auswahl((Feldaenderung("vorname", "Anna", True, False),)),
            Auswahl(entfernen=(99,)), Auswahl(hinzufuegen=(99,)),
        ):
            with self.subTest(auswahl=ungültig), self.assertRaises(ValueError):
                auswahl_pruefen(vorher, ungültig, einstellungen)
        leer = replace(vorher, easy=replace(vorher.easy, geburtsdatum=None))
        auswahl_pruefen(
            leer, Auswahl((Feldaenderung("geburtsdatum", None, True, False),)), einstellungen,
        )

    def test_schreiben_und_nachpruefen_beider_systeme(self):
        vorher, einstellungen = beispiel()
        auswahl = Auswahl((Feldaenderung("vorname", "Andrea", True, True),), (20,), (1,))
        nami_neu = replace(vorher.nami, vorname="Andrea")
        easy_neu = replace(vorher.easy, vorname="Andrea", gruppen_ids=frozenset({1, 11}))
        gruppen_neu = (
            vorher.gruppen[1], AktuelleGruppenzuordnung(22, Gruppe(1, "Wölflinge"), None, None),
        )
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=vorher), \
             patch("nami_easyverein_sync.aenderungen.kontakt_eindeutig_pruefen") as kontakt, \
             patch("nami_easyverein_sync.aenderungen.mitglied_aktualisieren") as nami, \
             patch("nami_easyverein_sync.aenderungen.mitgliedsaenderungen_schreiben", return_value=("Kontakt ändern",)) as easy, \
             patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[nami_neu]) as nachladen, \
             patch("nami_easyverein_sync.aenderungen.einzelmitglied_laden", return_value=easy_neu), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=gruppen_neu):
            ergebnis = aenderungen_ausfuehren(("1", "pass"), "token", einstellungen, vorher, auswahl)
        self.assertEqual(ergebnis, ("NaMi-Mitglied", "Kontakt ändern"))
        nachladen.assert_called_once_with("1", "pass", zielnummer="123")
        kontakt.assert_called_once_with("token", 2, 3)
        self.assertEqual(nami.call_args.args[-1], {"vorname": "Andrea"})
        self.assertEqual(easy.call_args.args[3:6], ({"vorname": "Andrea"}, (20,), (1,)))

    def test_veralteter_vergleich_schreibt_nicht(self):
        vorher, einstellungen = beispiel()
        auswahl = Auswahl((Feldaenderung("vorname", "Andrea", True, True),))
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=replace(
                vorher, nami=replace(vorher.nami, ort="Anders"))), \
             patch("nami_easyverein_sync.aenderungen.mitglied_aktualisieren") as nami, \
             patch("nami_easyverein_sync.aenderungen.mitgliedsaenderungen_schreiben") as easy:
            with self.assertRaisesRegex(ValueError, "geändert") as fehler:
                aenderungen_ausfuehren(("1", "pass"), "token", einstellungen, vorher, auswahl)
        self.assertIn("NaMi · Ort: Ort → Anders", str(fehler.exception))
        nami.assert_not_called()
        easy.assert_not_called()

    def test_unveraenderter_zielwert_loest_keinen_nami_put_aus(self):
        vorher, einstellungen = beispiel()
        auswahl = Auswahl((Feldaenderung("vorname", "Anna", True, True),))
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=vorher), \
             patch("nami_easyverein_sync.aenderungen.kontakt_eindeutig_pruefen"), \
             patch("nami_easyverein_sync.aenderungen.mitglied_aktualisieren") as nami, \
             patch("nami_easyverein_sync.aenderungen.mitgliedsaenderungen_schreiben", return_value=("Kontakt",)), \
             patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[vorher.nami]), \
             patch("nami_easyverein_sync.aenderungen.einzelmitglied_laden", return_value=replace(vorher.easy, vorname="Anna")), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=vorher.gruppen):
            aenderungen_ausfuehren(("1", "pass"), "token", einstellungen, vorher, auswahl)
        nami.assert_not_called()

    def test_teilfehler_stoppt_und_meldet_bestaetigte_schritte(self):
        vorher, einstellungen = beispiel()
        auswahl = Auswahl((Feldaenderung("vorname", "Andrea", True, True),))
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=vorher), \
             patch("nami_easyverein_sync.aenderungen.kontakt_eindeutig_pruefen"), \
             patch("nami_easyverein_sync.aenderungen.mitglied_aktualisieren"), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsaenderungen_schreiben",
                   side_effect=AenderungsFehler("Gruppe", ("Kontakt ändern",))), \
             patch("nami_easyverein_sync.aenderungen.mitglieder_laden") as nachpruefen:
            with self.assertRaises(Schreibfehler) as fehler:
                aenderungen_ausfuehren(("1", "pass"), "token", einstellungen, vorher, auswahl)
        self.assertEqual(fehler.exception.abgeschlossen, ("NaMi-Mitglied", "Kontakt ändern"))
        nachpruefen.assert_not_called()

    def test_nami_schreibfehler_benennt_unklaren_schritt(self):
        vorher, einstellungen = beispiel()
        auswahl = Auswahl((Feldaenderung("vorname", "Andrea", True, False),))
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=vorher), \
             patch("nami_easyverein_sync.aenderungen.mitglied_aktualisieren", side_effect=TimeoutError), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsaenderungen_schreiben") as easy:
            with self.assertRaisesRegex(Schreibfehler, "NaMi-Mitglied ändern.*Ergebnis unklar"):
                aenderungen_ausfuehren(("1", "pass"), "token", einstellungen, vorher, auswahl)
        easy.assert_not_called()

    def test_nicht_bestaetigter_zielwert_ist_kein_erfolg(self):
        vorher, einstellungen = beispiel()
        auswahl = Auswahl((Feldaenderung("vorname", "Andrea", True, False),))
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=vorher), \
             patch("nami_easyverein_sync.aenderungen.mitglied_aktualisieren"), \
             patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[vorher.nami]), \
             patch("nami_easyverein_sync.aenderungen.einzelmitglied_laden", return_value=vorher.easy), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=vorher.gruppen):
            with self.assertRaisesRegex(Schreibfehler, "nicht bestätigt"):
                aenderungen_ausfuehren(("1", "pass"), "token", einstellungen, vorher, auswahl)

    def test_ungewaehlte_gruppe_muss_nach_schreiben_erhalten_bleiben(self):
        vorher, einstellungen = beispiel()
        auswahl = Auswahl(entfernen=(20,))
        with patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=vorher), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsaenderungen_schreiben", return_value=("Gruppe gelöscht",)), \
             patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[vorher.nami]), \
             patch("nami_easyverein_sync.aenderungen.einzelmitglied_laden", return_value=vorher.easy), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=()):
            with self.assertRaisesRegex(Schreibfehler, "nicht ausgewählte Gruppenzuordnung"):
                aenderungen_ausfuehren(("1", "pass"), "token", einstellungen, vorher, auswahl)


if __name__ == "__main__":
    unittest.main()
