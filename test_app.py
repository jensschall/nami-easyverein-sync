import queue
import tkinter as tk
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

from marshmallow import ValidationError
from requests import HTTPError

from app import Anwendung, validierungsdetails
from easyverein_service import Abgleichsergebnis, FeldzuordnungOhneMitglied
from nami_service import Mitglied


class FehlermeldungTests(unittest.TestCase):
    def test_validierungsfehler_zeigt_feldnamen_ohne_werte(self):
        fehler = ValidationError({
            "email": ["Ungültiger Wert: privat@example.com"],
            "kontoverbindung": {"iban": ["Vertraulicher Wert"]},
        })
        anwendung = SimpleNamespace(ergebnisse=queue.Queue())
        with patch("app.mitglieder_laden", side_effect=fehler):
            Anwendung.laden_im_hintergrund(anwendung, "nummer", "passwort")
        mitglieder, meldung = anwendung.ergebnisse.get_nowait()
        self.assertIsNone(mitglieder)
        self.assertIn("email", meldung)
        self.assertIn("kontoverbindung.iban", meldung)
        self.assertNotIn("privat@example.com", meldung)
        self.assertNotIn("Vertraulicher Wert", meldung)

    def test_allgemeiner_validierungsfehler(self):
        self.assertEqual(validierungsdetails(["Fehler mit vertraulichem Wert"]), ["(allgemein)"])


class AnmeldungTests(unittest.TestCase):
    def setUp(self):
        patcher = patch("app.schluessel_laden", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("app.zugangsdaten_laden", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        try:
            self.anwendung = Anwendung()
        except tk.TclError as fehler:
            self.skipTest(f"Grafische Oberfläche nicht verfügbar: {fehler}")
        self.anwendung.update_idletasks()

    def tearDown(self):
        for timer in self.anwendung.tk.splitlist(self.anwendung.tk.call("after", "info")):
            self.anwendung.after_cancel(timer)
        self.anwendung.destroy()

    def test_ohne_zugangsdaten_hat_speichern_button_den_fokus(self):
        self.anwendung.update()
        self.assertEqual(self.anwendung.focus_lastfor(), self.anwendung.zugangsdaten_button)

    def test_mit_zugangsdaten_hat_laden_button_den_fokus(self):
        with patch("app.zugangsdaten_laden", return_value=("123", "testpasswort")):
            zweite_anwendung = Anwendung()
        try:
            zweite_anwendung.update()
            self.assertEqual(zweite_anwendung.focus_lastfor(), zweite_anwendung.laden)
            self.assertIn("Gültigkeit nicht geprüft", zweite_anwendung.zugangsdaten_status.get())
        finally:
            for timer in zweite_anwendung.tk.splitlist(zweite_anwendung.tk.call("after", "info")):
                zweite_anwendung.after_cancel(timer)
            zweite_anwendung.destroy()

    def test_strg_c_kopiert_zelle_unter_maus_in_markierter_zeile(self):
        anwendung = self.anwendung
        tabelle = anwendung.tabelle
        zeile = tabelle.insert("", "end", values=("123", "Anna", "Muster"))
        andere_zeile = tabelle.insert("", "end", values=("456", "Ben", "Muster"))
        tabelle.selection_set(zeile)
        tabelle.focus_force()
        anwendung.update()
        x, y, breite, hoehe = tabelle.bbox(zeile, "#2")
        maus = (tabelle.winfo_rootx() + x + breite // 2,
                tabelle.winfo_rooty() + y + hoehe // 2)
        with patch.object(tabelle, "winfo_pointerxy", return_value=maus), \
             patch.object(anwendung, "clipboard_clear") as leeren, \
             patch.object(anwendung, "clipboard_append") as kopieren:
            tabelle.event_generate("<Control-c>")
            anwendung.update()
            leeren.assert_called_once()
            kopieren.assert_called_once_with("Anna")
            tabelle.selection_set(andere_zeile)
            tabelle.event_generate("<Control-c>")
            anwendung.update()
            kopieren.assert_called_once_with("Anna")
            self.assertIn("markierten Zeile", anwendung.meldung.get())

    def test_gespeicherte_zugangsdaten_starten_nur_einen_abruf(self):
        anwendung = self.anwendung
        with patch("app.zugangsdaten_laden", return_value=("123", "testpasswort")), \
             patch("app.threading.Thread") as thread:
            anwendung.laden.invoke()
            thread.assert_called_once()
            self.assertEqual(thread.call_args.kwargs["args"], ("123", "testpasswort"))
            anwendung.laden.invoke()
            thread.assert_called_once()
            self.assertEqual(str(anwendung.zugangsdaten_button["state"]), "disabled")

    def test_zugangsdaten_speichern_und_ersetzen_setzt_ergebnisse_zurueck(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")]
        anwendung.easy_status = {"1": "Ja"}
        anwendung.abgleich_button.configure(state="normal")
        with patch("app.simpledialog.askstring", side_effect=["123", " testpasswort "]) as eingabe, \
             patch("app.zugangsdaten_speichern") as speichern, \
             patch("app.messagebox.showinfo"):
            anwendung.zugangsdaten_eingeben()
        speichern.assert_called_once_with("123", " testpasswort ")
        self.assertEqual(eingabe.call_args.kwargs["show"], "*")
        self.assertEqual(anwendung.mitglieder, [])
        self.assertEqual(anwendung.easy_status, {})
        self.assertEqual(str(anwendung.abgleich_button["state"]), "disabled")
        self.assertIn("Gültigkeit nicht geprüft", anwendung.zugangsdaten_status.get())

    def test_abbruch_oder_speicherfehler_lassen_alte_ergebnisse_unveraendert(self):
        anwendung = self.anwendung
        anwendung.easy_status = {"1": "Ja"}
        with patch("app.simpledialog.askstring", side_effect=["123", None]), \
             patch("app.zugangsdaten_speichern") as speichern:
            anwendung.zugangsdaten_eingeben()
            speichern.assert_not_called()
        with patch("app.simpledialog.askstring", side_effect=["123", "testpasswort"]), \
             patch("app.zugangsdaten_speichern", side_effect=RuntimeError("testpasswort")), \
             patch("app.messagebox.showerror") as fehler:
            anwendung.zugangsdaten_eingeben()
            self.assertNotIn("testpasswort", fehler.call_args.args[1])
        self.assertEqual(anwendung.easy_status, {"1": "Ja"})

    def test_fehlende_oder_nicht_lesbare_zugangsdaten_starten_keinen_abruf(self):
        anwendung = self.anwendung
        with patch("app.threading.Thread") as thread, \
             patch("app.messagebox.showwarning") as warnung:
            anwendung.starten()
            warnung.assert_called_once()
            thread.assert_not_called()
        with patch("app.zugangsdaten_laden", side_effect=RuntimeError("geheim")), \
             patch("app.threading.Thread") as thread, \
             patch("app.messagebox.showerror") as fehler:
            anwendung.starten()
            thread.assert_not_called()
            self.assertNotIn("geheim", fehler.call_args.args[1])

    def test_easyverein_ergebnis_nur_fuer_aktive_mitglieder(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("2", "Ben", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("3", "Clara", "Muster", None, "Normal", "Rover", "Inaktiv"),
        ]
        anwendung.filter["Status"].set("Alle")
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({"1": "Ja", "3": "Ja"}, False), None, None))
        anwendung.easy_ergebnis_pruefen()
        zeilen = anwendung.tabelle.get_children()
        self.assertEqual([anwendung.tabelle.item(z, "values")[-1] for z in zeilen],
                         ["Ja", "Nein", "Nicht geprüft"])

    def test_vorschau_zeigt_daten_ohne_uebertragung(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [Mitglied(
            "123", "Anna", "Muster", date(2012, 4, 3), "Normal", "Rover", "Aktiv",
            eintrittsdatum=date(2021, 6, 1), strasse="Musterstraße 7a",
            plz="01234", ort="Musterstadt", aktive_stufen=("Rover",),
        )]
        anwendung.filter["Status"].set("Alle")
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        with patch("app.messagebox.showinfo") as info:
            anwendung.uebertragungsvorschau()
        text = info.call_args.args[1]
        for wert in ("Anna", "Muster", "03.04.2012", "01.06.2021", "Rover",
                     "Musterstraße 7a", "01234", "Musterstadt"):
            self.assertIn(wert, text)
        self.assertIn("keine Daten verändert", text)

    def test_vorschau_lehnt_unzugeordnete_zeile_ab(self):
        anwendung = self.anwendung
        anwendung.easy_unzugeordnet = (FeldzuordnungOhneMitglied(11, "123"),)
        anwendung.filter["Status"].set("Alle")
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        with patch("app.messagebox.showwarning") as warnung, \
             patch("app.messagebox.showinfo") as info:
            anwendung.uebertragungsvorschau()
        warnung.assert_called_once()
        info.assert_not_called()

    def test_fehlgeschlagener_abgleich_zeigt_keine_nein_ergebnisse(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")]
        anwendung.easy_status = {"1": "Ja"}
        anwendung.filter["Status"].set("Alle")
        with patch("app.schluessel_laden", return_value="test-token"), \
             patch("app.threading.Thread"), \
             patch("app.messagebox.showerror") as anzeigen:
            anwendung.abgleichen()
            anwendung.easy_ergebnisse.put((None, "Testfehler", None))
            anwendung.easy_ergebnis_pruefen()
        zeile = anwendung.tabelle.get_children()[0]
        self.assertEqual(anwendung.tabelle.item(zeile, "values")[-1], "Nicht geprüft")
        anzeigen.assert_called_once_with("easyVerein", "Testfehler")

    def test_erneuerungshinweis_wird_angezeigt(self):
        anwendung = self.anwendung
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({}, True), None, None))
        with patch("app.messagebox.showwarning") as warnung:
            anwendung.easy_ergebnis_pruefen()
        self.assertIn("erneuern", anwendung.schluessel_status.get())
        warnung.assert_called_once()

    def test_fehlende_referenzen_werden_angezeigt(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")]
        anwendung.filter["Status"].set("Alle")
        felder = (FeldzuordnungOhneMitglied(11, "1"), FeldzuordnungOhneMitglied(12, ""))
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({"1": "Ungeklärt"}, False, felder), None, None))
        with patch("app.messagebox.showwarning") as warnung:
            anwendung.easy_ergebnis_pruefen()
        zeilen = anwendung.tabelle.get_children()
        self.assertEqual(len(zeilen), 3)
        self.assertEqual(anwendung.tabelle.item(zeilen[0], "values")[-1], "Ungeklärt")
        self.assertEqual(anwendung.tabelle.item(zeilen[1], "values")[0], "1")
        self.assertEqual(anwendung.tabelle.item(zeilen[1], "values")[-1], "Ohne Mitglied (Zuord. 11)")
        self.assertEqual(anwendung.tabelle.item(zeilen[2], "values")[0], "(keine Nummer)")
        self.assertEqual(anwendung.tabelle.item(zeilen[2], "values")[-1], "Ohne Mitglied (Zuord. 12)")
        warnung.assert_not_called()
        self.assertIn("2 Feldzuordnung(en) ohne Mitglied zusätzlich angezeigt", anwendung.meldung.get())
        for filtername, wert in (("Name", "Anna"), ("Stufe", "Rover"),
                                 ("Status", "Aktiv"), ("Beitragsart", "Normal")):
            with self.subTest(filter=filtername):
                anwendung.filter[filtername].set(wert)
                self.assertEqual(len(anwendung.tabelle.get_children()), 1)
                self.assertIn("wegen Filter ausgeblendet", anwendung.meldung.get())
                anwendung.filter[filtername].set("" if filtername == "Name" else "Alle")
                self.assertEqual(len(anwendung.tabelle.get_children()), 3)

    def test_erneuerungshinweis_und_fehlende_referenz_bleiben_getrennt(self):
        anwendung = self.anwendung
        felder = (FeldzuordnungOhneMitglied(11, "1"),)
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({}, True, felder), None, None))
        with patch("app.messagebox.showwarning") as warnung:
            anwendung.easy_ergebnis_pruefen()
        warnung.assert_called_once()
        self.assertIn("Erneuerung", warnung.call_args.args[1])
        self.assertNotIn("Feldzuordnung", warnung.call_args.args[1])
        self.assertIn("1 Feldzuordnung(en) ohne Mitglied", anwendung.meldung.get())

    def test_abgelehnter_schluessel_wird_verstaendlich_gemeldet(self):
        anwendung = self.anwendung
        fehler = HTTPError(response=SimpleNamespace(status_code=401))
        with patch("app.mitgliedsnummern_laden", side_effect=fehler):
            anwendung.easy_im_hintergrund("test-token")
        with patch("app.messagebox.showerror") as anzeigen:
            anwendung.easy_ergebnis_pruefen()
        self.assertIn("abgelehnt", anwendung.schluessel_status.get())
        self.assertIn("ersetzen", anzeigen.call_args.args[1])
        self.assertNotIn("test-token", anzeigen.call_args.args[1])

    def test_schluessel_ersetzen_setzt_abgleich_zurueck(self):
        anwendung = self.anwendung
        anwendung.easy_status = {"1": "Ja"}
        anwendung.easy_unzugeordnet = (FeldzuordnungOhneMitglied(11, "1"),)
        with patch("app.simpledialog.askstring", return_value="neuer-test-token"), \
             patch("app.schluessel_speichern") as speichern, \
             patch("app.messagebox.showinfo"):
            anwendung.schluessel_eingeben()
        speichern.assert_called_once_with("neuer-test-token")
        self.assertEqual(anwendung.easy_status, {})
        self.assertEqual(anwendung.easy_unzugeordnet, ())
        self.assertIn("Gültigkeit nicht geprüft", anwendung.schluessel_status.get())


if __name__ == "__main__":
    unittest.main()
