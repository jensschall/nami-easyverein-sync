import json
import runpy
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nami_easyverein_sync import einstellungen
from nami_easyverein_sync.einstellungen import Einstellungen, Gruppe, laden, speichern


class EinstellungenTests(unittest.TestCase):
    def test_bisheriger_standardpfad_liest_und_speichert_einstellungen(self):
        with tempfile.TemporaryDirectory() as verzeichnis:
            wurzel = Path(verzeichnis)
            paket = wurzel / "nami_easyverein_sync"
            paket.mkdir()
            moduldatei = paket / "einstellungen.py"
            shutil.copyfile(einstellungen.__file__, moduldatei)
            bisheriger_pfad = wurzel / "einstellungen.json"
            bisheriger_pfad.write_text(json.dumps({
                "feldname": "Bisheriges Feld",
                "gruppen": {"Rover": {"id": 42, "name": "Rover"}},
            }), encoding="utf-8")

            modul = runpy.run_path(str(moduldatei))
            self.assertEqual(modul["PFAD"], bisheriger_pfad.resolve())
            bisher = modul["laden"]()
            self.assertEqual(bisher.feldname, "Bisheriges Feld")
            self.assertEqual(bisher.gruppen["Rover"].id, 42)

            modul["speichern"](modul["Einstellungen"]("Neues Feld", bisher.gruppen))
            self.assertEqual(json.loads(bisheriger_pfad.read_text(encoding="utf-8"))["feldname"],
                             "Neues Feld")
            self.assertFalse((paket / "einstellungen.json").exists())

    def test_standardeinstellung_und_dauerhaftes_speichern(self):
        with tempfile.TemporaryDirectory() as verzeichnis:
            pfad = Path(verzeichnis) / "einstellungen.json"
            self.assertEqual(laden(pfad), Einstellungen())
            wert = Einstellungen("DPSG Nummer", {"Rover": Gruppe(42, "Rover")})
            speichern(wert, pfad)
            self.assertEqual(laden(pfad), wert)

    def test_leitergruppe_speichern_und_bisherige_einstellungen_lesen(self):
        with tempfile.TemporaryDirectory() as verzeichnis:
            pfad = Path(verzeichnis) / "einstellungen.json"
            bisher = Einstellungen("DPSG Nummer", {"Rover": Gruppe(42, "Rover")})
            speichern(bisher, pfad)
            self.assertEqual(laden(pfad), bisher)
            neu = Einstellungen("DPSG Nummer", {
                **bisher.gruppen, "Leiter": Gruppe(43, "Leitung"),
            })
            speichern(neu, pfad)
            self.assertEqual(laden(pfad), neu)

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
            with patch("nami_easyverein_sync.einstellungen.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    speichern(Einstellungen("Neu"), pfad)
            self.assertEqual(laden(pfad), Einstellungen())
            self.assertEqual(list(Path(verzeichnis).iterdir()), [pfad])


if __name__ == "__main__":
    unittest.main()
