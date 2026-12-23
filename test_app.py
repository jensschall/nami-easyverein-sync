import queue
import tkinter as tk
import unittest
from datetime import date
from tkinter import font as tkfont
from types import SimpleNamespace
from unittest.mock import patch

from marshmallow import ValidationError
from requests import HTTPError

from app import Anwendung, UngespeicherteEinstellungenDialog, validierungsdetails
from easyverein_service import Abgleichsergebnis, EasyVereinStatus, FeldzuordnungOhneMitglied
from einstellungen import Einstellungen, Gruppe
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
        patcher = patch("app.einstellungen_laden", return_value=Einstellungen())
        patcher.start()
        self.addCleanup(patcher.stop)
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
        self.anwendung.progressbar.stop()
        for timer in self.anwendung.tk.splitlist(self.anwendung.tk.call("after", "info")):
            self.anwendung.after_cancel(timer)
        self.anwendung.destroy()

    def test_ohne_zugangsdaten_hat_einstellungen_button_den_fokus(self):
        self.anwendung.update()
        self.assertEqual(self.anwendung.focus_lastfor(), self.anwendung.einstellungen_button)
        self.assertIn("in den Einstellungen speichern", self.anwendung.meldung.get())

    def test_mit_zugangsdaten_hat_laden_button_den_fokus(self):
        with patch("app.zugangsdaten_laden", return_value=("123", "testpasswort")):
            zweite_anwendung = Anwendung()
        try:
            zweite_anwendung.update()
            self.assertEqual(zweite_anwendung.focus_lastfor(), zweite_anwendung.laden)
            self.assertIn("Gültigkeit nicht geprüft", zweite_anwendung.zugangsdaten_status.get())
            self.assertIn("Zugangsdaten gespeichert", zweite_anwendung.meldung.get())
        finally:
            for timer in zweite_anwendung.tk.splitlist(zweite_anwendung.tk.call("after", "info")):
                zweite_anwendung.after_cancel(timer)
            zweite_anwendung.destroy()

    def test_abruf_und_abgleich_sind_im_selben_aktionsbereich(self):
        anwendung = self.anwendung
        self.assertIs(anwendung.laden.master, anwendung.abgleich_button.master)
        self.assertEqual(anwendung.laden.grid_info()["row"], anwendung.abgleich_button.grid_info()["row"])
        self.assertLess(anwendung.laden.grid_info()["column"], anwendung.abgleich_button.grid_info()["column"])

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
            self.assertIn("NaMi-Mitglieder werden geladen", anwendung.liste_meldung.get())

    def test_zugangsdaten_speichern_und_ersetzen_setzt_ergebnisse_zurueck(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")]
        anwendung.easy_status = {
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        }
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
        anwendung.easy_status = {
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        }
        with patch("app.simpledialog.askstring", side_effect=["123", None]), \
             patch("app.zugangsdaten_speichern") as speichern:
            anwendung.zugangsdaten_eingeben()
            speichern.assert_not_called()
        with patch("app.simpledialog.askstring", side_effect=["123", "testpasswort"]), \
             patch("app.zugangsdaten_speichern", side_effect=RuntimeError("testpasswort")), \
             patch("app.messagebox.showerror") as fehler:
            anwendung.zugangsdaten_eingeben()
            self.assertNotIn("testpasswort", fehler.call_args.args[1])
        self.assertEqual(
            anwendung.easy_status,
            {"1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value},
        )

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
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            "3": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
        }, False), None, None))
        anwendung.easy_ergebnis_pruefen()
        zeilen = anwendung.tabelle.get_children()
        self.assertEqual([anwendung.tabelle.item(z, "values")[-1] for z in zeilen],
                         [
                             EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
                             EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
                             EasyVereinStatus.NICHT_ABGEGLICHEN_INAKTIV.value,
                         ])

    def test_abgleichuebersicht_zaehlt_statusse_und_filtert_abweichungen(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("2", "Ben", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("3", "Clara", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("4", "Dana", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("", "Eli", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("6", "Frank", "Muster", None, "Normal", "Rover", "Inaktiv"),
        ]
        anwendung.easy_abgeglichen = True
        anwendung.easy_status = {
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            "2": EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            "3": EasyVereinStatus.MEHRERE_TREFFER.value,
            "4": EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value,
        }
        anwendung.filter["Status"].set("Alle")
        anwendung.zusammenfassung_aktualisieren()
        self.assertEqual(
            {status: variable.get() for status, variable in anwendung.zusammenfassung_werte.items()},
            {
                EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN: "1",
                EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN: "1",
                EasyVereinStatus.MEHRERE_TREFFER: "1",
                EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR: "1",
                EasyVereinStatus.MITGLIEDSNUMMER_FEHLT: "1",
            },
        )
        self.assertEqual(str(anwendung.abweichungen_check["state"]), "normal")
        anwendung.nur_abweichungen.set(True)
        anwendung.anzeigen()
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[0] for row in anwendung.tabelle.get_children()],
            ["2", "3", "4", ""],
        )

    def test_easyverein_statusfilter_unterscheidet_ungeprueft_und_nicht_abgeglichen(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("2", "Ben", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("3", "Clara", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("4", "Dana", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("", "Eli", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("6", "Frank", "Muster", None, "Normal", "Rover", "Inaktiv"),
        ]
        anwendung.easy_abgeglichen = True
        anwendung.easy_status = {
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            "2": EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            "3": EasyVereinStatus.MEHRERE_TREFFER.value,
            "4": EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value,
        }
        anwendung.filter["Status"].set("Alle")
        anwendung.filter["easyVerein-Status"].set(EasyVereinStatus.MEHRERE_TREFFER.value)
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[0] for row in anwendung.tabelle.get_children()],
            ["3"],
        )
        anwendung.filter["easyVerein-Status"].set(EasyVereinStatus.MITGLIEDSNUMMER_FEHLT.value)
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[0] for row in anwendung.tabelle.get_children()],
            [""],
        )
        anwendung.filter["easyVerein-Status"].set(EasyVereinStatus.NICHT_ABGEGLICHEN_INAKTIV.value)
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[0] for row in anwendung.tabelle.get_children()],
            ["6"],
        )
        anwendung.easy_abgeglichen = False
        anwendung.easy_status = {}
        anwendung.filter["easyVerein-Status"].set(EasyVereinStatus.NOCH_NICHT_GEPRUEFT.value)
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[0] for row in anwendung.tabelle.get_children()],
            ["1", "2", "3", "4"],
        )

    def test_weitere_filter_werden_bei_bedarf_eingeblendet(self):
        anwendung = self.anwendung
        anwendung.update()
        self.assertFalse(anwendung.erweiterte_filter.winfo_ismapped())
        anwendung.filter["Stufe"].set("Rover")
        self.assertIn("1 aktiv", anwendung.weitere_filter_button["text"])
        anwendung.weitere_filter_button.invoke()
        anwendung.update_idletasks()
        self.assertTrue(anwendung.erweiterte_filter.winfo_ismapped())
        self.assertIn("ausblenden", anwendung.weitere_filter_button["text"])
        anwendung.weitere_filter_button.invoke()
        anwendung.update_idletasks()
        self.assertFalse(anwendung.erweiterte_filter.winfo_ismapped())
        self.assertIn("1 aktiv", anwendung.weitere_filter_button["text"])
        anwendung.filter["Stufe"].set("Alle")
        self.assertNotIn("aktiv", anwendung.weitere_filter_button["text"])

    def test_tabellenhinweis_erklaert_leerzustand_und_filtertreffer(self):
        anwendung = self.anwendung
        anwendung.anzeigen()
        self.assertIn("Noch keine Mitglieder geladen", anwendung.liste_meldung.get())
        anwendung.nami_geladen = True
        anwendung.anzeigen()
        self.assertIn("NaMi hat keine Mitglieder zurückgegeben", anwendung.liste_meldung.get())
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")
        ]
        anwendung.nami_geladen = True
        anwendung.filter["Status"].set("Alle")
        anwendung.filter["Name"].set("nicht vorhanden")
        self.assertEqual(
            anwendung.liste_meldung.get(), "Keine Mitglieder entsprechen den gesetzten Filtern."
        )

    def test_auswahl_bleibt_erhalten_solange_der_filter_sie_nicht_entfernt(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv"),
            Mitglied("2", "Ben", "Muster", None, "Normal", "Rover", "Aktiv"),
        ]
        anwendung.filter["Status"].set("Alle")
        zeile = anwendung.tabelle.get_children()[0]
        anwendung.tabelle.selection_set(zeile)
        anwendung.auswahl_aktualisieren()
        anwendung.filter["Name"].set("Anna")
        self.assertEqual(len(anwendung.tabelle.selection()), 1)
        self.assertEqual(anwendung.detail_werte["vorname"].get(), "Anna")
        anwendung.filter["Name"].set("Ben")
        self.assertEqual(anwendung.tabelle.selection(), ())
        self.assertTrue(anwendung.detail_leer.winfo_manager())

    def test_tabelle_sortieren_und_filter_zuruecksetzen(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Zoe", "Zulu", None, "Normal", "Rover", "Aktiv"),
            Mitglied("2", "Anna", "Alpha", None, "Normal", "Rover", "Aktiv"),
        ]
        anwendung.filter["Status"].set("Alle")
        anwendung.tabelle_sortieren("nachname")
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[2] for row in anwendung.tabelle.get_children()],
            ["Alpha", "Zulu"],
        )
        anwendung.tabelle_sortieren("nachname")
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[2] for row in anwendung.tabelle.get_children()],
            ["Zulu", "Alpha"],
        )
        anwendung.filter["Name"].set("Zoe")
        anwendung.filter["Stufe"].set("Rover")
        anwendung.filter["easyVerein-Status"].set(
            EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        )
        anwendung.nur_abweichungen.set(True)
        anwendung.filter_zuruecksetzen()
        self.assertEqual(anwendung.filter["Name"].get(), "")
        self.assertEqual(anwendung.filter["Stufe"].get(), "Alle")
        self.assertEqual(anwendung.filter["Status"].get(), "Alle")
        self.assertEqual(anwendung.filter["easyVerein-Status"].get(), "Alle")
        self.assertFalse(anwendung.nur_abweichungen.get())
        self.assertEqual(len(anwendung.tabelle.get_children()), 2)

    def test_markierte_zeile_kopieren(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("123", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")
        ]
        anwendung.filter["Status"].set("Alle")
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        with patch.object(anwendung, "clipboard_clear") as leeren, \
             patch.object(anwendung, "clipboard_append") as kopieren:
            anwendung.zeile_kopieren()
        leeren.assert_called_once()
        kopieren.assert_called_once_with(
            "123\tAnna\tMuster\t\tNormal\tRover\t"
            f"{EasyVereinStatus.NOCH_NICHT_GEPRUEFT.value}"
        )
        self.assertIn("Zeile", anwendung.meldung.get())

    def test_mitgliederdetails_zeigen_alle_nami_daten_und_easyverein_status(self):
        anwendung = self.anwendung
        anwendung.update()
        self.assertTrue(anwendung.detail_leer.winfo_ismapped())
        self.assertFalse(anwendung.detail_nami.winfo_ismapped())
        mitglied = Mitglied(
            "123", "Anna", "Muster", date(2012, 4, 3), "Normal", "Rover", "Aktiv",
            eintrittsdatum=date(2021, 6, 1), strasse="Musterstraße 7a",
            plz="01234", ort="Musterstadt", aktive_stufen=("Rover",), leiter=True,
        )
        anwendung.mitglieder = [mitglied]
        anwendung.easy_abgeglichen = True
        anwendung.easy_status = {
            "123": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        }
        anwendung.filter["Status"].set("Alle")
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        anwendung.auswahl_aktualisieren()
        anwendung.update_idletasks()
        self.assertFalse(anwendung.detail_leer.winfo_ismapped())
        self.assertTrue(anwendung.detail_nami.winfo_ismapped())
        self.assertEqual(
            {key: variable.get() for key, variable in anwendung.detail_werte.items()},
            {
                "nummer": "123", "vorname": "Anna", "nachname": "Muster",
                "geburtsdatum": "03.04.2012", "beitragsart": "Normal",
                "stufe": "Rover", "aktive_stufen": "Rover", "leiter": "Ja",
                "status": "Aktiv", "eintrittsdatum": "01.06.2021",
                "strasse": "Musterstraße 7a", "plz": "01234",
                "ort": "Musterstadt",
                "easyverein": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            },
        )
        self.assertFalse(hasattr(anwendung, "vorschau_button"))

    def test_fehlgeschlagener_abgleich_zeigt_keine_nein_ergebnisse(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")]
        anwendung.easy_status = {
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        }
        anwendung.filter["Status"].set("Alle")
        with patch("app.schluessel_laden", return_value="test-token"), \
             patch("app.threading.Thread"), \
             patch("app.messagebox.showerror") as anzeigen:
            anwendung.abgleichen()
            anwendung.easy_ergebnisse.put((None, "Testfehler", None))
            anwendung.easy_ergebnis_pruefen()
        zeile = anwendung.tabelle.get_children()[0]
        self.assertEqual(
            anwendung.tabelle.item(zeile, "values")[-1],
            EasyVereinStatus.NOCH_NICHT_GEPRUEFT.value,
        )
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
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({
            "1": EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value
        }, False, felder), None, None))
        with patch("app.messagebox.showwarning") as warnung:
            anwendung.easy_ergebnis_pruefen()
        zeilen = anwendung.tabelle.get_children()
        self.assertEqual(len(zeilen), 1)
        self.assertEqual(
            anwendung.tabelle.item(zeilen[0], "values")[-1],
            EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR.value,
        )
        zuordnungen = anwendung.unzugeordnet_tabelle.get_children()
        self.assertEqual(len(zuordnungen), 2)
        self.assertEqual(anwendung.unzugeordnet_tabelle.item(zuordnungen[0], "values"), ("11", "1"))
        self.assertEqual(anwendung.unzugeordnet_tabelle.item(zuordnungen[1], "values"),
                         ("12", "(keine Nummer)"))
        self.assertIn("(2)", anwendung.notebook.tab(1, "text"))
        warnung.assert_not_called()
        for filtername, wert in (("Name", "Anna"), ("Stufe", "Rover"),
                                 ("Status", "Aktiv"), ("Beitragsart", "Normal")):
            with self.subTest(filter=filtername):
                anwendung.filter[filtername].set(wert)
                self.assertEqual(len(anwendung.tabelle.get_children()), 1)
                anwendung.filter[filtername].set("" if filtername == "Name" else "Alle")
                self.assertEqual(len(anwendung.tabelle.get_children()), 1)

    def test_erneuerungshinweis_und_fehlende_referenz_bleiben_getrennt(self):
        anwendung = self.anwendung
        felder = (FeldzuordnungOhneMitglied(11, "1"),)
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({}, True, felder), None, None))
        with patch("app.messagebox.showwarning") as warnung:
            anwendung.easy_ergebnis_pruefen()
        warnung.assert_called_once()
        self.assertIn("Erneuerung", warnung.call_args.args[1])
        self.assertNotIn("Feldzuordnung", warnung.call_args.args[1])
        self.assertIn("(1)", anwendung.notebook.tab(1, "text"))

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
        anwendung.easy_status = {
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        }
        anwendung.easy_unzugeordnet = (FeldzuordnungOhneMitglied(11, "1"),)
        with patch("app.simpledialog.askstring", return_value="neuer-test-token"), \
             patch("app.schluessel_speichern") as speichern, \
             patch("app.messagebox.showinfo"):
            anwendung.schluessel_eingeben()
        speichern.assert_called_once_with("neuer-test-token")
        self.assertEqual(anwendung.easy_status, {})
        self.assertEqual(anwendung.easy_unzugeordnet, ())
        self.assertIn("Gültigkeit nicht geprüft", anwendung.schluessel_status.get())

    def test_einstellungen_speichern_aendert_feld_und_setzt_abgleich_zurueck(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.easy_abgeglichen = True
        anwendung.easy_status = {"1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value}
        anwendung.feldname_eingabe.set("Neue Nummer")
        anwendung._gruppen_anzeigen([Gruppe(42, "Rovergruppe")], {}, geladen=True)
        anwendung.gruppen_auswahl["Rover"].set("Rovergruppe (ID 42)")
        with patch("app.einstellungen_speichern") as speichern:
            anwendung.einstellungen_anwenden()
        speichern.assert_called_once_with(Einstellungen("Neue Nummer", {"Rover": Gruppe(42, "Rovergruppe")}))
        self.assertFalse(anwendung.easy_abgeglichen)
        self.assertEqual(anwendung.easy_status, {})
        with patch("app.mitgliedsnummern_laden", return_value=Abgleichsergebnis({}, False)) as laden:
            anwendung.easy_im_hintergrund("test-token")
        laden.assert_called_once_with("test-token", feldname="Neue Nummer")

    def test_gruppen_abruf_behaelt_nicht_mehr_verfuegbare_zuordnung(self):
        anwendung = self.anwendung
        anwendung.einstellungen = Einstellungen(gruppen={"Rover": Gruppe(42, "Alte Gruppe")})
        anwendung.einstellungen_oeffnen()
        anwendung.gruppen_ergebnisse.put(([Gruppe(7, "Neue Gruppe")], None))
        anwendung.gruppen_ergebnis_pruefen()
        self.assertIn("nicht verfügbar", anwendung.gruppen_auswahl["Rover"].get())
        self.assertEqual(anwendung._ausgewaehlte_gruppen(), {"Rover": Gruppe(42, "Alte Gruppe")})

    def test_erneutes_oeffnen_verwirft_keine_ungespeicherten_eingaben(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.feldname_eingabe.set("Neuer Feldname")
        anwendung.einstellungen_oeffnen()
        self.assertEqual(anwendung.feldname_eingabe.get(), "Neuer Feldname")

    def test_einstellungen_schliessen_fuehrt_speichern_verwerfen_oder_abbrechen_aus(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.feldname_eingabe.set("Neue Nummer")
        with patch("app.UngespeicherteEinstellungenDialog") as dialog, \
             patch("app.einstellungen_speichern") as speichern:
            dialog.return_value.result = None
            self.assertFalse(anwendung.einstellungen_schliessen())
            self.assertEqual(anwendung.einstellungen_fenster.state(), "normal")
            speichern.assert_not_called()
            dialog.return_value.result = True
            self.assertTrue(anwendung.einstellungen_schliessen())
            speichern.assert_called_once_with(Einstellungen("Neue Nummer"))
            self.assertEqual(anwendung.einstellungen_fenster.state(), "withdrawn")
        anwendung.einstellungen_oeffnen()
        anwendung.feldname_eingabe.set("Verwerfen")
        with patch("app.UngespeicherteEinstellungenDialog") as dialog, \
             patch("app.einstellungen_speichern") as speichern:
            dialog.return_value.result = False
            self.assertTrue(anwendung.einstellungen_schliessen())
            speichern.assert_not_called()
        anwendung.einstellungen_oeffnen()
        self.assertEqual(anwendung.feldname_eingabe.get(), "Neue Nummer")

    def test_dialog_bietet_drei_funktionierende_entscheidungen(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        for beschriftung, erwartet in (("Speichern", True), ("Verwerfen", False), ("Abbrechen", None)):
            with self.subTest(beschriftung=beschriftung):
                fehler = []

                def antworten():
                    dialog = next(
                        kind for kind in anwendung.einstellungen_fenster.winfo_children()
                        if isinstance(kind, UngespeicherteEinstellungenDialog)
                    )
                    try:
                        buttons = [
                            button
                            for rahmen in dialog.winfo_children()
                            for button in rahmen.winfo_children()
                            if button.winfo_class() == "TButton"
                        ]
                        next(button for button in buttons if button["text"] == beschriftung).invoke()
                    except (StopIteration, tk.TclError) as ausnahme:
                        fehler.append(ausnahme)
                        dialog.cancel()

                anwendung.after(50, antworten)
                dialog = UngespeicherteEinstellungenDialog(anwendung.einstellungen_fenster)
                self.assertEqual(fehler, [])
                self.assertIs(dialog.result, erwartet)

    def test_unveraenderte_einstellungen_schliessen_ohne_rueckfrage(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        with patch("app.UngespeicherteEinstellungenDialog") as dialog:
            self.assertTrue(anwendung.einstellungen_schliessen())
        dialog.assert_not_called()

    def test_speicherfehler_beim_schliessen_laesst_fenster_offen(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.feldname_eingabe.set("Neu")
        with patch("app.UngespeicherteEinstellungenDialog") as dialog, \
             patch("app.einstellungen_speichern", side_effect=OSError), \
             patch("app.messagebox.showerror"):
            dialog.return_value.result = True
            self.assertFalse(anwendung.einstellungen_schliessen())
        self.assertEqual(anwendung.einstellungen_fenster.state(), "normal")
        self.assertEqual(anwendung.feldname_eingabe.get(), "Neu")

    def test_hauptfenster_schuetzt_ungespeicherte_gruppenaenderung(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung._gruppen_anzeigen([Gruppe(42, "Rover")], {}, geladen=True)
        anwendung.gruppen_auswahl["Rover"].set("Rover (ID 42)")
        with patch("app.UngespeicherteEinstellungenDialog") as dialog, \
             patch.object(anwendung, "destroy") as schliessen:
            dialog.return_value.result = None
            anwendung.schliessen()
            schliessen.assert_not_called()
        self.assertEqual(anwendung._ausgewaehlte_gruppen(), {"Rover": Gruppe(42, "Rover")})

    def test_statusleiste_bei_standard_und_mindestgroesse_sichtbar(self):
        anwendung = self.anwendung
        for groesse in ("1320x780", "1040x680"):
            for weitere_filter in (False, True):
                with self.subTest(groesse=groesse, weitere_filter=weitere_filter):
                    anwendung.geometry(groesse)
                    if anwendung._erweiterte_filter_sichtbar != weitere_filter:
                        anwendung._weitere_filter_umschalten()
                    anwendung.update()
                    for widget in (anwendung.meldung_label, anwendung.progressbar):
                        self.assertTrue(widget.winfo_ismapped())
                        self.assertLessEqual(
                            widget.winfo_rooty() + widget.winfo_height(),
                            anwendung.winfo_rooty() + anwendung.winfo_height(),
                        )

    def test_tabellenueberschriften_sind_bei_standardgroesse_vollstaendig(self):
        anwendung = self.anwendung
        max_breite, max_hoehe = anwendung.maxsize()
        anwendung.maxsize(max(1320, max_breite), max(780, max_hoehe))
        anwendung.geometry("1320x780")
        anwendung.update()
        self.assertEqual(anwendung.winfo_width(), 1320)
        schrift = tkfont.Font(root=anwendung, font=anwendung.style.lookup("Treeview.Heading", "font"))
        for spalte, titel in anwendung.spalten_titel.items():
            with self.subTest(spalte=spalte):
                self.assertGreaterEqual(
                    anwendung.tabelle.column(spalte, "width"), schrift.measure(titel) + 14
                )
        self.assertAlmostEqual(anwendung.tabelle.xview()[1], 1.0)

    def test_tabellenueberschriften_bei_groesserer_schrift_und_manueller_aufteilung(self):
        tk_init = tk.Tk.__init__
        design_einrichten = Anwendung._design_einrichten

        def init_mit_skalierung(root, *args, **kwargs):
            tk_init(root, *args, **kwargs)
            root.tk.call("tk", "scaling", 1.333)
            max_breite, max_hoehe = root.maxsize()
            root.maxsize(max(1320, max_breite), max(780, max_hoehe))

        def design_mit_groesserer_schrift(root):
            design_einrichten(root)
            root.style.configure("Treeview.Heading", font=("Segoe UI", 12, "bold"))

        with patch.object(tk.Tk, "__init__", init_mit_skalierung), \
             patch.object(Anwendung, "_design_einrichten", design_mit_groesserer_schrift):
            anwendung = Anwendung()
        try:
            anwendung.update()
            self.assertEqual(anwendung.winfo_width(), 1320)
            self.assertAlmostEqual(anwendung.tabelle.xview()[1], 1.0)
            inhalt = anwendung.notebook.master.master
            inhalt.sashpos(0, 600)
            anwendung.update()
            self.assertLess(anwendung.tabelle.xview()[1], 1.0)
            anwendung.notebook.select(1)
            anwendung.update()
            anwendung.notebook.select(0)
            anwendung.update()
            self.assertEqual(inhalt.sashpos(0), 600)
            self.assertLess(anwendung.tabelle.xview()[1], 1.0)
        finally:
            for timer in anwendung.tk.splitlist(anwendung.tk.call("after", "info")):
                anwendung.after_cancel(timer)
            anwendung.destroy()

    def test_tabellenueberschriften_sind_bei_begrenzter_fensterbreite_erreichbar(self):
        tk_init = tk.Tk.__init__

        def init_mit_begrenzter_breite(root, *args, **kwargs):
            tk_init(root, *args, **kwargs)
            root.tk.call("tk", "scaling", 1.333)
            root.maxsize(1040, 780)

        with patch.object(tk.Tk, "__init__", init_mit_begrenzter_breite):
            anwendung = Anwendung()
        try:
            anwendung.update()
            self.assertEqual(anwendung.winfo_width(), 1040)
            self.assertLess(anwendung.tabelle.xview()[1], 1.0)
            anwendung.tabelle.xview_moveto(1)
            anwendung.update()
            self.assertAlmostEqual(anwendung.tabelle.xview()[1], 1.0)
        finally:
            for timer in anwendung.tk.splitlist(anwendung.tk.call("after", "info")):
                anwendung.after_cancel(timer)
            anwendung.destroy()

    def test_tabellenhinweis_passt_sich_der_fensterbreite_an(self):
        anwendung = self.anwendung
        for groesse in ("1320x780", "1040x680"):
            with self.subTest(groesse=groesse):
                anwendung.geometry(groesse)
                anwendung.update()
                hinweis = anwendung.listen_hinweis
                self.assertLessEqual(int(hinweis["wraplength"]), hinweis.master.winfo_width())
                self.assertLessEqual(hinweis.winfo_width(), hinweis.master.winfo_width())

    def test_gruppen_laden_steht_vor_den_auswahllisten(self):
        anwendung = self.anwendung
        self.assertLess(
            anwendung.gruppen_button.grid_info()["row"],
            anwendung.gruppen_auswahl["Wölfling"].grid_info()["row"],
        )

    def test_gruppenabruf_sperrt_aktionen_und_fehler_behaelt_zuordnung(self):
        anwendung = self.anwendung
        anwendung.einstellungen = Einstellungen(gruppen={"Rover": Gruppe(42, "Rover")})
        anwendung.einstellungen_oeffnen()
        with patch("app.schluessel_laden", return_value="test-token"), \
             patch("app.threading.Thread") as thread:
            anwendung.gruppen_abrufen()
        thread.assert_called_once()
        self.assertTrue(anwendung.laeuft)
        self.assertEqual(str(anwendung.einstellungen_speichern_button["state"]), "disabled")
        anwendung.gruppen_ergebnisse.put((None, "Gruppenabruf fehlgeschlagen"))
        with patch("app.messagebox.showerror") as fehler:
            anwendung.gruppen_ergebnis_pruefen()
        fehler.assert_called_once()
        self.assertFalse(anwendung.laeuft)
        self.assertEqual(anwendung._ausgewaehlte_gruppen(), {"Rover": Gruppe(42, "Rover")})

    def test_nur_gruppenaenderung_erhaelt_abgleich(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.easy_abgeglichen = True
        anwendung.easy_status = {"1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value}
        anwendung._gruppen_anzeigen([Gruppe(42, "Rover")], {}, geladen=True)
        anwendung.gruppen_auswahl["Rover"].set("Rover (ID 42)")
        with patch("app.einstellungen_speichern"):
            anwendung.einstellungen_anwenden()
        self.assertTrue(anwendung.easy_abgeglichen)
        self.assertIn("1", anwendung.easy_status)

    def test_speicherfehler_aendert_weder_einstellungen_noch_abgleich(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.feldname_eingabe.set("Anderes Feld")
        anwendung.easy_abgeglichen = True
        with patch("app.einstellungen_speichern", side_effect=OSError), \
             patch("app.messagebox.showerror") as fehler:
            anwendung.einstellungen_anwenden()
        fehler.assert_called_once()
        self.assertEqual(anwendung.einstellungen, Einstellungen())
        self.assertTrue(anwendung.easy_abgeglichen)


if __name__ == "__main__":
    unittest.main()
