import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

from nami_easyverein_sync.oberflaeche import fenster


class StartTests(unittest.TestCase):
    def test_bisheriger_starter_ruft_paketstart_auf(self):
        starter = Path(__file__).resolve().parent.parent / "app.py"
        with patch("nami_easyverein_sync.oberflaeche.fenster.main") as main:
            runpy.run_path(str(starter), run_name="__main__")
        main.assert_called_once_with()

    def test_modulstart_ruft_hauptfunktion_auf(self):
        with patch("nami_easyverein_sync.oberflaeche.fenster.main") as main:
            runpy.run_module("nami_easyverein_sync", run_name="__main__")
        main.assert_called_once_with()

    def test_hauptfunktion_startet_fenster_mit_geladenen_einstellungen(self):
        with patch.object(fenster, "einstellungen_laden", return_value="einstellungen"), \
             patch.object(fenster, "Anwendung") as anwendung:
            fenster.main()
        anwendung.assert_called_once_with("einstellungen")
        anwendung.return_value.mainloop.assert_called_once_with()

    def test_hauptfunktion_meldet_ungueltige_einstellungen(self):
        with patch.object(fenster, "einstellungen_laden", side_effect=ValueError), \
             patch.object(fenster.messagebox, "showerror") as fehler, \
             patch.object(fenster, "Anwendung") as anwendung:
            fenster.main()
        fehler.assert_called_once()
        anwendung.assert_not_called()
