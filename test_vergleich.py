import unittest
from datetime import date

from easyverein_service import EasyVereinMitglied
from einstellungen import Gruppe
from nami_service import Mitglied
from vergleich import VergleichStatus, daten_vergleichen


def mitglieder():
    nami = Mitglied(
        "123", "Anna", "Muster", date(2012, 4, 3), "Normal", "Wölflinge", "Aktiv",
        eintrittsdatum=date(2021, 6, 1), strasse="Musterstraße 7a",
        plz="01234", ort="Musterstadt", aktive_stufen=("Rover",),
    )
    easy = EasyVereinMitglied(
        " Anna ", "Muster", date(2012, 4, 3), date(2021, 6, 1),
        "Musterstraße 7a", "01234", "Musterstadt", frozenset({1, 4, 99}),
    )
    gruppen = {
        "Wölfling": Gruppe(1, "Wölflinge"), "Jungpfadfinder": Gruppe(2, "Jupfis"),
        "Pfadfinder": Gruppe(3, "Pfadis"), "Rover": Gruppe(4, "Rover"),
    }
    return nami, easy, gruppen


class VergleichTests(unittest.TestCase):
    def test_gleiche_werte_stufen_und_unbeteiligte_gruppe(self):
        nami, easy, gruppen = mitglieder()
        ergebnis = daten_vergleichen(nami, easy, gruppen)
        self.assertEqual(ergebnis.status, VergleichStatus.GLEICH)
        self.assertTrue(all(feld.ergebnis == "Gleich" for feld in ergebnis.felder))

    def test_abweichungen_und_unvollstaendige_stufen_sind_beide_sichtbar(self):
        nami, easy, gruppen = mitglieder()
        easy = EasyVereinMitglied(
            "anna", "Muster", None, date(2021, 6, 1), "", "01234", "Musterstadt",
            frozenset({4}), frozenset({"ort"}),
        )
        del gruppen["Rover"]
        gruppen["Pfadfinder"] = gruppen["Jungpfadfinder"]
        ergebnis = daten_vergleichen(nami, easy, gruppen)
        felder = {feld.titel: feld for feld in ergebnis.felder}
        self.assertTrue(ergebnis.hat_abweichungen)
        self.assertTrue(ergebnis.unvollstaendig)
        self.assertIn("Abweichungen", ergebnis.status)
        self.assertIn("Nicht vollständig prüfbar", ergebnis.status)
        self.assertEqual(felder["Vorname"].ergebnis, "Abweichung")
        self.assertEqual(felder["Geburtsdatum"].easyverein, "(leer)")
        self.assertEqual(felder["Straße und Hausnummer"].ergebnis, "Abweichung")
        self.assertEqual(felder["Ort"].easyverein, "Nicht verfügbar")
        self.assertEqual(felder["Stufe: Wölfling"].ergebnis, "Abweichung")
        self.assertIn("Keine Gruppe", felder["Stufe: Rover"].grund)
        self.assertIn("mehreren Stufen", felder["Stufe: Pfadfinder"].grund)

    def test_leere_felder_und_fehlende_nami_daten_unterscheiden(self):
        nami = Mitglied("1", "", "", None, "", "", "Aktiv",
                        unbekannte_felder=frozenset({"ort"}))
        easy = EasyVereinMitglied(gruppen_ids=frozenset())
        ergebnis = daten_vergleichen(nami, easy, {})
        felder = {feld.titel: feld for feld in ergebnis.felder}
        self.assertEqual(felder["Vorname"].ergebnis, "Gleich")
        self.assertEqual(felder["Geburtsdatum"].ergebnis, "Gleich")
        self.assertEqual(felder["Ort"].nami, "Nicht verfügbar")
        self.assertEqual(felder["Ort"].ergebnis, "Nicht prüfbar")

    def test_unbekannte_stufe_und_nicht_verfuegbare_gruppen(self):
        nami = Mitglied("1", "", "", None, "", "Unbekannt", "Aktiv",
                        aktive_stufen=("Rover",), unbekannte_felder=frozenset({"aktive_stufen"}))
        easy = EasyVereinMitglied()
        gruppen = {"Rover": Gruppe(1, "Rover")}
        ergebnis = daten_vergleichen(nami, easy, gruppen)
        felder = {feld.titel: feld for feld in ergebnis.felder}
        self.assertIn("Unbekannte NaMi-Stufe", felder)
        self.assertEqual(felder["Stufe: Rover"].nami, "Ja")
        self.assertEqual(felder["Stufe: Rover"].ergebnis, "Nicht prüfbar")
        self.assertEqual(felder["Stufe: Wölfling"].nami, "Nicht verfügbar")

    def test_nicht_lesbare_konfigurierte_gruppe_ist_nicht_pruefbar(self):
        nami, easy, gruppen = mitglieder()
        ergebnis = daten_vergleichen(nami, easy, gruppen, frozenset({1}))
        feld = next(feld for feld in ergebnis.felder if feld.titel == "Stufe: Wölfling")
        self.assertEqual(feld.ergebnis, "Nicht prüfbar")
        self.assertIn("nicht lesbar", feld.grund)


if __name__ == "__main__":
    unittest.main()
