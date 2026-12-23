import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from einstellungen import Einstellungen, Gruppe, laden, speichern


class EinstellungenTests(unittest.TestCase):
    def test_standardeinstellung_und_dauerhaftes_speichern(self):
        with tempfile.TemporaryDirectory() as verzeichnis:
            pfad = Path(verzeichnis) / "einstellungen.json"
            self.assertEqual(laden(pfad), Einstellungen())
            wert = Einstellungen("DPSG Nummer", {"Rover": Gruppe(42, "Rover")})
            speichern(wert, pfad)
            self.assertEqual(laden(pfad), wert)

    def test_beschaedigte_oder_ungueltige_einstellungen_werden_gemeldet(self):
        with tempfile.TemporaryDirectory() as verzeichnis:
            pfad = Path(verzeichnis) / "einstellungen.json"
            for inhalt in ("{", json.dumps({"feldname": "", "gruppen": {}}),
                           json.dumps({"feldname": "Nr", "gruppen": {"Rover": {"id": True, "name": "A"}}})):
                with self.subTest(inhalt=inhalt):
                    pfad.write_text(inhalt, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        laden(pfad)

    def test_fehlgeschlagenes_speichern_erhaelt_bisherige_datei(self):
        with tempfile.TemporaryDirectory() as verzeichnis:
            pfad = Path(verzeichnis) / "einstellungen.json"
            speichern(Einstellungen(), pfad)
            with patch("einstellungen.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    speichern(Einstellungen("Neu"), pfad)
            self.assertEqual(laden(pfad), Einstellungen())
            self.assertEqual(list(Path(verzeichnis).iterdir()), [pfad])


if __name__ == "__main__":
    unittest.main()
