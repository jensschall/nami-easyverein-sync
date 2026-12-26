import json
import queue
import threading
import tkinter as tk
import unittest
from dataclasses import replace
from datetime import date
from tkinter import font as tkfont
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from marshmallow import ValidationError
from requests import HTTPError

from nami_easyverein_sync.aenderungen import Auswahl, Feldaenderung, Momentaufnahme, Schreibfehler
from nami_easyverein_sync.api_daten import ApiDaten
from nami_easyverein_sync.oberflaeche.dialoge import (
    AbweichungenBearbeitenDialog, AenderungsVorschauDialog, ApiDatenDialog, MitgliedAnlegenDialog,
    UngespeicherteEinstellungenDialog,
)
from nami_easyverein_sync.oberflaeche.fenster import Anwendung, validierungsdetails
from nami_easyverein_sync.oberflaeche.hilfen import fenstergroesse_an_bildschirm_anpassen
from nami_easyverein_sync.easyverein_service import (
    Abgleichsergebnis, AktuelleGruppenzuordnung, AnlageFehler, EasyVereinMitglied, EasyVereinStatus,
    FeldzuordnungOhneMitglied,
)
from nami_easyverein_sync.einstellungen import Einstellungen, Gruppe
from nami_easyverein_sync.nami_service import Mitglied, NaMiFortschritt
from nami_easyverein_sync.vergleich import Datenvergleich, Feldvergleich, VergleichStatus


def _dialoggroesse_abwarten(dialog, breite, hoehe, timeout_ms=5000):
    if (dialog.winfo_width(), dialog.winfo_height()) == (breite, hoehe):
        dialog.update_idletasks()
        return True

    zustand = tk.StringVar(master=dialog, value="")

    def konfiguriert(event):
        if event.widget is dialog and (event.width, event.height) == (breite, hoehe):
            zustand.set("bereit")

    bindung = dialog.bind("<Configure>", konfiguriert, add="+")
    timeout_id = dialog.after(timeout_ms, lambda: zustand.set("timeout"))
    try:
        dialog.geometry(f"{breite}x{hoehe}")
        dialog.wait_variable(zustand)
        dialog.update_idletasks()
        return zustand.get() == "bereit"
    finally:
        dialog.unbind("<Configure>", bindung)
        dialog.after_cancel(timeout_id)


class FehlermeldungTests(unittest.TestCase):
    def test_api_dialog_zeigt_lesedaten_und_schreibfehler(self):
        try:
            root = tk.Tk()
        except tk.TclError as fehler:
            self.skipTest(f"Grafische Oberfläche nicht verfügbar: {fehler}")
        root.withdraw()
        self.addCleanup(root.destroy)
        speicher = ApiDaten()
        speicher.lesedaten_setzen("NaMi", {42: {
            "vorname": "Anna", "lang": "x" * 300, "details": {"werte": [True, None, {}, []]},
        }})
        speicher.schreiben(42, "Anna", "NaMi", "PUT", "mitglied/42", {"name": "Anne"},
                           None, None, "Timeout")
        speicher.schreiben(42, "Anna", "easyVerein", "POST", "member", {"aktiv": True},
                           201, '{"id": 7, "gruppen": ["Rover"]}')
        speicher.schreiben(42, "Anna", "easyVerein", "DELETE", "member/7", None,
                           403, "Nicht erlaubt")
        speicher.schreiben(42, "Anna", "easyVerein", "DELETE", "member/8", None, 204, "")
        speicher.schreiben(42, "Anna", "easyVerein", "PATCH", "member/9", {},
                           200, "null")
        dialog = ApiDatenDialog.__new__(ApiDatenDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog.withdraw()
        dialog.speicher = speicher
        dialog.mitglied_id = 42
        dialog.feldzuordnung_id = None
        inhalt = ttk.Frame(dialog)
        dialog.body(inhalt)
        tabs = next(widget for widget in inhalt.winfo_children() if isinstance(widget, ttk.Notebook))
        self.assertEqual([tabs.tab(tab, "text") for tab in tabs.tabs()],
                         ["NaMi", "easyVerein", "Schreibvorgänge"])
        teilungen = [
            next(widget for widget in tabs.nametowidget(tab).winfo_children()
                 if isinstance(widget, ttk.Panedwindow))
            for tab in tabs.tabs()
        ]
        self.assertTrue(all(str(teilung["orient"]) == "horizontal" for teilung in teilungen))
        bereiche = [
            [teilung.nametowidget(pane) for pane in teilung.panes()]
            for teilung in teilungen
        ]
        baeume = [next(widget for widget in links.winfo_children() if isinstance(widget, ttk.Treeview))
                  for links, rechts in bereiche]
        rohtexte = [next(widget for widget in rechts.winfo_children() if isinstance(widget, tk.Text))
                    for links, rechts in bereiche]
        self.assertTrue(all(str(rohtext["state"]) == "disabled" for rohtext in rohtexte))
        roh_nami = json.loads(rohtexte[0].get("1.0", "end"))
        roh_easy = json.loads(rohtexte[1].get("1.0", "end"))
        roh_vorgaenge = list(json.loads(rohtexte[2].get("1.0", "end")).values())
        self.assertEqual(roh_nami["Daten"]["details"]["werte"], [True, None, {}, []])
        self.assertIn("Keine aktuellen", roh_easy["Hinweis"])
        self.assertEqual(roh_vorgaenge[1]["Payload"], {"aktiv": True})
        self.assertEqual(roh_vorgaenge[1]["Antwort"]["gruppen"], ["Rover"])
        self.assertEqual(roh_vorgaenge[2]["Antwort (kein JSON)"], "Nicht erlaubt")
        self.assertEqual(roh_vorgaenge[3]["Antwort"], "Leerer Antwort-Body")
        self.assertIsNone(roh_vorgaenge[4]["Antwort"])

        def knoten(baum, eltern, name):
            return next(id_ for id_ in baum.get_children(eltern)
                        if baum.item(id_, "text") == name)

        daten = knoten(baeume[0], "", "Daten")
        self.assertEqual(baeume[0].set(knoten(baeume[0], daten, "vorname"), "wert"), '"Anna"')
        self.assertGreater(int(baeume[0].column("wert", "width")), 500)
        details = knoten(baeume[0], daten, "details")
        liste = knoten(baeume[0], details, "werte")
        for baum in baeume:
            offen = list(baum.get_children())
            while offen:
                id_ = offen.pop()
                kinder = baum.get_children(id_)
                if kinder:
                    self.assertTrue(baum.item(id_, "open"), baum.item(id_, "text"))
                    offen.extend(kinder)
        baeume[0].item(details, open=False)
        self.assertFalse(baeume[0].item(details, "open"))
        baeume[0].item(details, open=True)
        self.assertTrue(baeume[0].item(details, "open"))
        for index, erwartet in enumerate(("true", "null", "{}", "[]")):
            self.assertEqual(baeume[0].set(knoten(baeume[0], liste, f"[{index}]"), "wert"), erwartet)
        hinweis = knoten(baeume[1], "", "Hinweis")
        self.assertIn("Keine aktuellen", baeume[1].set(hinweis, "wert"))
        timeout, erfolg, textfehler, leer, json_null = baeume[2].get_children()
        self.assertEqual(baeume[2].set(knoten(baeume[2], timeout, "Fehler"), "wert"), '"Timeout"')
        self.assertEqual(baeume[2].set(knoten(baeume[2], timeout, "Antwort"), "wert"),
                         '"Keine Antwort erhalten"')
        payload = knoten(baeume[2], timeout, "Payload")
        self.assertEqual(baeume[2].set(knoten(baeume[2], payload, "name"), "wert"), '"Anne"')
        antwort = knoten(baeume[2], erfolg, "Antwort")
        self.assertEqual(baeume[2].set(knoten(baeume[2], antwort, "id"), "wert"), "7")
        gruppen = knoten(baeume[2], antwort, "gruppen")
        self.assertEqual(baeume[2].set(knoten(baeume[2], gruppen, "[0]"), "wert"), '"Rover"')
        self.assertEqual(baeume[2].set(knoten(baeume[2], textfehler, "Antwort (kein JSON)"), "wert"),
                         '"Nicht erlaubt"')
        self.assertEqual(baeume[2].set(knoten(baeume[2], leer, "Antwort"), "wert"),
                         '"Leerer Antwort-Body"')
        self.assertEqual(baeume[2].set(knoten(baeume[2], json_null, "Antwort"), "wert"), "null")

    def test_api_daten_dialog_verwendet_die_interne_id_des_ausgewaehlten_mitglieds(self):
        mitglied = Mitglied("123", "Anna", "Muster", None, "", "", "Aktiv", id=42)
        tabelle = MagicMock()
        tabelle.selection.return_value = ("zeile",)
        speicher = object()
        anwendung = SimpleNamespace(
            tabelle=tabelle, tabellen_mitglieder={"zeile": mitglied}, api_daten=speicher,
        )
        with patch("nami_easyverein_sync.oberflaeche.fenster.ApiDatenDialog") as dialog:
            Anwendung.api_daten_oeffnen(anwendung)
        self.assertEqual(dialog.call_args.args[1:3], (speicher, 42))

    def test_api_daten_fuer_ausgewaehlte_feldzuordnung_oeffnen(self):
        tabelle = MagicMock()
        tabelle.selection.return_value = ("auswahl",)
        tabelle.set.return_value = "11"
        speicher = ApiDaten()
        anwendung = SimpleNamespace(
            unzugeordnet_tabelle=tabelle, easy_unzugeordnet=(
                FeldzuordnungOhneMitglied(11, ""), FeldzuordnungOhneMitglied(12, "123"),
            ), api_daten=speicher,
        )
        with patch("nami_easyverein_sync.oberflaeche.fenster.ApiDatenDialog") as dialog:
            Anwendung.api_feldzuordnung_oeffnen(anwendung)
        dialog.assert_called_once_with(
            anwendung, speicher, titel="API-Daten: Feldzuordnung 11", feldzuordnung_id=11,
        )
        tabelle.selection.return_value = ()
        with patch("nami_easyverein_sync.oberflaeche.fenster.ApiDatenDialog") as dialog, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showwarning") as warnung:
            Anwendung.api_feldzuordnung_oeffnen(anwendung)
        dialog.assert_not_called()
        warnung.assert_called_once()

    def test_abgleich_speichert_rohdaten_der_feldzuordnung_getrennt_vom_mitglied(self):
        mitglied = Mitglied("123", "Anna", "Muster", None, "", "", "Aktiv", id=11)
        speicher = ApiDaten()
        anwendung = SimpleNamespace(
            mitglieder=[mitglied], einstellungen=Einstellungen(), api_daten=speicher,
            easy_ergebnisse=queue.Queue(),
        )

        def laden(_schluessel, *, rohdaten, unzugeordnete_rohdaten, **_optionen):
            rohdaten["123"] = {"mitglied": "Anna"}
            unzugeordnete_rohdaten[11] = {
                "Feldzuordnung": {"id": 11, "user_object": None, "value": "123", "token": "geheim"},
            }
            return Abgleichsergebnis({}, False, (FeldzuordnungOhneMitglied(11, "123"),))

        with patch("nami_easyverein_sync.oberflaeche.fenster.mitgliedsnummern_laden", side_effect=laden):
            Anwendung.easy_im_hintergrund(anwendung, "test-token")
        ergebnis, fehler, _status = anwendung.easy_ergebnisse.get_nowait()
        self.assertIsNone(fehler)
        self.assertEqual(ergebnis.unzugeordnete_felder, (FeldzuordnungOhneMitglied(11, "123"),))
        self.assertEqual(speicher.lesedaten("easyVerein", 11)[1], {"mitglied": "Anna"})
        self.assertEqual(speicher.lesedaten("easyVerein", ("feldzuordnung", 11))[1], {
            "Feldzuordnung": {"id": 11, "user_object": None, "value": "123", "token": "[geschützt]"},
        })

    def test_api_dialog_zeigt_nur_die_ausgewaehlte_feldzuordnung(self):
        try:
            root = tk.Tk()
        except tk.TclError as fehler:
            self.skipTest(f"Grafische Oberfläche nicht verfügbar: {fehler}")
        root.withdraw()
        self.addCleanup(root.destroy)
        speicher = ApiDaten()
        speicher.lesedaten_setzen("easyVerein", {
            11: {"mitglied": "Nicht zuordnen"},
            ("feldzuordnung", 11): {"Feldzuordnung": {"id": 11, "user_object": None, "value": ""}},
            ("feldzuordnung", 12): {"Feldzuordnung": {"id": 12, "value": "Fremd"}},
        })
        speicher.schreiben(11, "Mitglied", "easyVerein", "PATCH", "member/11", {}, 200, "{}")
        dialog = ApiDatenDialog.__new__(ApiDatenDialog)
        tk.Toplevel.__init__(dialog, root)
        dialog.withdraw()
        dialog.speicher = speicher
        dialog.mitglied_id = None
        dialog.feldzuordnung_id = 11
        inhalt = ttk.Frame(dialog)
        dialog.body(inhalt)
        tabs = next(w for w in inhalt.winfo_children() if isinstance(w, ttk.Notebook))
        self.assertEqual([tabs.tab(tab, "text") for tab in tabs.tabs()], ["easyVerein"])
        teilung = next(w for w in tabs.nametowidget(tabs.tabs()[0]).winfo_children()
                       if isinstance(w, ttk.Panedwindow))
        links, rechts = [teilung.nametowidget(pane) for pane in teilung.panes()]
        baum = next(w for w in links.winfo_children() if isinstance(w, ttk.Treeview))
        daten = next(id_ for id_ in baum.get_children() if baum.item(id_, "text") == "Daten")
        self.assertTrue(baum.item(daten, "open"))
        rohtext = next(w for w in rechts.winfo_children() if isinstance(w, tk.Text))
        roh = json.loads(rohtext.get("1.0", "end"))
        self.assertEqual(roh["Daten"]["Feldzuordnung"], {"id": 11, "user_object": None, "value": ""})
        self.assertNotIn("Fremd", rohtext.get("1.0", "end"))
        self.assertNotIn("Nicht zuordnen", rohtext.get("1.0", "end"))

    def test_api_baum_kopiert_teilbaum_oder_textwert(self):
        baum = MagicMock()
        baum.selection.return_value = ("auswahl",)
        teilbaum = {"stufen": ["Rover"], "aktiv": True}
        self.assertEqual(ApiDatenDialog._knoten_kopieren(baum, {"auswahl": teilbaum}), "break")
        self.assertEqual(json.loads(baum.clipboard_append.call_args.args[0]), teilbaum)
        ApiDatenDialog._knoten_kopieren(baum, {"auswahl": "Zeile 1\nZeile 2"})
        baum.clipboard_append.assert_called_with("Zeile 1\nZeile 2")
        baum.selection.return_value = ()
        baum.clipboard_append.reset_mock()
        ApiDatenDialog._knoten_kopieren(baum, {})
        baum.clipboard_append.assert_not_called()

    def test_dialoggroesse_beruecksichtigt_kleinen_bildschirm(self):
        fenster = MagicMock()
        fenster.winfo_screenwidth.return_value = 640
        fenster.winfo_screenheight.return_value = 480
        fenstergroesse_an_bildschirm_anpassen(fenster, 940, 700, 680, 480)
        fenster.geometry.assert_called_once_with("600x380")
        fenster.minsize.assert_called_once_with(600, 380)

    def test_validierungsfehler_zeigt_feldnamen_ohne_werte(self):
        fehler = ValidationError({
            "email": ["Ungültiger Wert: privat@example.com"],
            "kontoverbindung": {"iban": ["Vertraulicher Wert"]},
        })
        anwendung = SimpleNamespace(ergebnisse=queue.Queue(), nami_ereignisse=queue.Queue())
        with patch("nami_easyverein_sync.oberflaeche.fenster.mitglieder_laden", side_effect=fehler):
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
        patcher = patch("nami_easyverein_sync.oberflaeche.fenster.einstellungen_laden", return_value=Einstellungen())
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_laden", return_value=None)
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

    def test_dialoggroesse_wartet_auf_fenstermanager_und_meldet_timeout(self):
        dialog = tk.Toplevel(self.anwendung)
        try:
            dialog.geometry("900x700")
            button = ttk.Button(dialog, text="Prüfen")
            button.pack(side="bottom", anchor="e")
            dialog.update()
            geometry = dialog.geometry
            with patch.object(dialog, "geometry",
                              side_effect=lambda wert: dialog.after(100, geometry, wert)):
                self.assertTrue(_dialoggroesse_abwarten(dialog, 680, 480))
            self.assertEqual((dialog.winfo_width(), dialog.winfo_height()), (680, 480))
            self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                 dialog.winfo_rootx() + dialog.winfo_width())
            self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                 dialog.winfo_rooty() + dialog.winfo_height())
            self.assertTrue(_dialoggroesse_abwarten(dialog, 680, 480))
            with patch.object(dialog, "geometry"):
                self.assertFalse(_dialoggroesse_abwarten(dialog, 700, 500, timeout_ms=100))
        finally:
            dialog.destroy()

    def test_mitgliedsaktionen_liegen_direkt_ueber_der_mitgliedertabelle(self):
        anwendung = self.anwendung
        for breite, hoehe in ((1040, 680), (1320, 780)):
            with self.subTest(groesse=(breite, hoehe)):
                anwendung.geometry(f"{breite}x{hoehe}")
                anwendung.update()
                for button in (anwendung.anlage_button, anwendung.bearbeiten_button):
                    self.assertTrue(button.winfo_ismapped())
                    abstand = anwendung.tabelle.winfo_rooty() - (
                        button.winfo_rooty() + button.winfo_height()
                    )
                    self.assertGreaterEqual(abstand, 0)
                    self.assertLessEqual(abstand, 12)
                    self.assertGreaterEqual(button.winfo_rootx(), anwendung.tabelle.winfo_rootx())
                    self.assertLessEqual(
                        button.winfo_rootx() + button.winfo_width(),
                        anwendung.tabelle.winfo_rootx() + anwendung.tabelle.winfo_width(),
                    )
        anwendung.notebook.select(1)
        anwendung.update()
        self.assertFalse(anwendung.anlage_button.winfo_ismapped())
        self.assertFalse(anwendung.bearbeiten_button.winfo_ismapped())

    def test_ohne_zugangsdaten_hat_einstellungen_button_den_fokus(self):
        self.anwendung.update()
        self.assertEqual(self.anwendung.focus_lastfor(), self.anwendung.einstellungen_button)
        self.assertIn("in den Einstellungen speichern", self.anwendung.meldung.get())

    def test_mit_zugangsdaten_hat_laden_button_den_fokus(self):
        with patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_laden", return_value=("123", "testpasswort")):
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

    def test_textfarben_haben_ausreichenden_kontrast(self):
        anwendung = self.anwendung

        def helligkeit(farbe):
            werte = [wert / 65535 for wert in anwendung.winfo_rgb(farbe)]
            linear = [wert / 12.92 if wert <= 0.04045 else ((wert + 0.055) / 1.055) ** 2.4
                      for wert in werte]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        for stil in ("Dialog.TLabel", "DialogHint.TLabel", "DialogError.TLabel",
                     "CardSubtitle.TLabel", "Status.Neutral.TLabel", "Status.Pending.TLabel",
                     "Status.Success.TLabel", "Status.Error.TLabel", "Accent.TButton"):
            with self.subTest(stil=stil):
                vordergrund = helligkeit(anwendung.style.lookup(stil, "foreground"))
                hintergrund = helligkeit(anwendung.style.lookup(stil, "background"))
                hell, dunkel = sorted((vordergrund, hintergrund), reverse=True)
                self.assertGreaterEqual((hell + 0.05) / (dunkel + 0.05), 4.5)
        fokusrand = helligkeit(anwendung.style.lookup("TEntry", "bordercolor", ("focus",)))
        for flaeche in ("#FFFFFF", anwendung.style.lookup("TFrame", "background")):
            hell, dunkel = sorted((fokusrand, helligkeit(flaeche)), reverse=True)
            self.assertGreaterEqual((hell + 0.05) / (dunkel + 0.05), 3)

    def test_suche_und_kontextmenue_sind_per_tastatur_erreichbar(self):
        anwendung = self.anwendung
        anwendung.update()
        self.assertTrue(anwendung.bind("<Control-f>"))
        self.assertTrue(anwendung.tabelle.bind("<Shift-F10>"))
        self.assertEqual(anwendung._namensfilter_fokussieren(), "break")
        self.assertIs(anwendung.focus_lastfor(), anwendung.namensfilter)
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        anwendung.mitglieder = [m]
        anwendung.anzeigen()
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        anwendung.update()
        with patch.object(anwendung, "_kontextmenue_oeffnen") as menue:
            self.assertEqual(anwendung.kontextmenue_tastatur(), "break")
        menue.assert_called_once()
        with patch.object(anwendung, "_zwischenablage_befuellen") as kopieren:
            anwendung.zelle_kopieren()
        kopieren.assert_called_once_with("1", "Zellinhalt in die Zwischenablage kopiert.")

    def test_einstellungen_bleiben_bei_mindestgroesse_scrollbar(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.einstellungen_fenster.geometry("480x360")
        anwendung.update()
        canvas = anwendung.einstellungen_canvas
        self.assertGreater(canvas.bbox("all")[3], canvas.winfo_height())
        button = anwendung.einstellungen_speichern_button
        self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                             anwendung.einstellungen_fenster.winfo_rooty()
                             + anwendung.einstellungen_fenster.winfo_height())
        auswahl = anwendung.gruppen_auswahl["Rover"]
        anwendung._einstellungen_fokus_sichtbar(SimpleNamespace(widget=auswahl))
        anwendung.update_idletasks()
        self.assertLessEqual(auswahl.winfo_rooty() + auswahl.winfo_height(),
                             canvas.winfo_rooty() + canvas.winfo_height())

    def test_leitergruppe_ist_in_einstellungen_auswaehlbar(self):
        anwendung = self.anwendung
        anwendung.einstellungen = Einstellungen(gruppen={"Leiter": Gruppe(43, "Leitung")})
        anwendung.einstellungen_oeffnen()
        anwendung.einstellungen_fenster.geometry("480x360")
        anwendung.update()
        auswahl = anwendung.gruppen_auswahl["Leiter"]
        anwendung._einstellungen_fokus_sichtbar(SimpleNamespace(widget=auswahl))
        anwendung.update_idletasks()
        self.assertEqual(anwendung._ausgewaehlte_gruppen(), {"Leiter": Gruppe(43, "Leitung")})
        self.assertLessEqual(auswahl.winfo_rooty() + auswahl.winfo_height(),
                             anwendung.einstellungen_canvas.winfo_rooty()
                             + anwendung.einstellungen_canvas.winfo_height())

    def test_aktionsbereich_zeigt_keine_nami_messung(self):
        labels = []
        for widget in self.anwendung.laden.master.winfo_children():
            if widget.winfo_class() == "TLabel":
                variable = widget.cget("textvariable")
                labels.append(self.anwendung.getvar(variable) if variable else widget.cget("text"))
        self.assertFalse(any("NaMi-Messung" in text for text in labels))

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

    def test_strg_c_kopiert_zellen_aus_feldzuordnungen_ohne_mitglied(self):
        anwendung = self.anwendung
        tabelle = anwendung.unzugeordnet_tabelle
        anwendung.notebook.select(1)
        zeile = tabelle.insert("", "end", values=("zuordnung-1", "123"))
        andere_zeile = tabelle.insert("", "end", values=("zuordnung-2", "456"))
        tabelle.selection_set(zeile)
        tabelle.focus_force()
        anwendung.update()

        anwendung._kopierposition = (0, 0)
        with patch.object(tabelle, "winfo_pointerxy") as zeiger, \
             patch.object(anwendung, "clipboard_clear"), \
             patch.object(anwendung, "clipboard_append") as kopieren:
            for spalte, wert, ereignis in (("#1", "zuordnung-1", "<Control-c>"),
                                          ("#2", "123", "<Control-C>")):
                x, y, breite, hoehe = tabelle.bbox(zeile, spalte)
                zeiger.return_value = (tabelle.winfo_rootx() + x + breite // 2,
                                       tabelle.winfo_rooty() + y + hoehe // 2)
                tabelle.event_generate(ereignis)
                anwendung.update()
                kopieren.assert_called_with(wert)
            tabelle.selection_set(andere_zeile)
            tabelle.event_generate("<Control-c>")
            anwendung.update()
            self.assertEqual(kopieren.call_count, 2)
            self.assertIn("markierten Zeile", anwendung.meldung.get())

    def test_feldzuordnungen_filtern_und_sortieren_unabhaengig_von_mitgliedern(self):
        anwendung = self.anwendung
        anwendung.easy_unzugeordnet = (
            FeldzuordnungOhneMitglied(21, "ABC123"),
            FeldzuordnungOhneMitglied(12, "xyz456"),
            FeldzuordnungOhneMitglied(31, ""),
        )
        anwendung._unzugeordnete_anzeigen()
        tabelle = anwendung.unzugeordnet_tabelle

        def werte():
            return [tabelle.item(zeile, "values") for zeile in tabelle.get_children()]

        anwendung.unzugeordnete_sortieren("id")
        self.assertEqual([wert[0] for wert in werte()], ["12", "21", "31"])
        anwendung.unzugeordnete_sortieren("id")
        self.assertEqual([wert[0] for wert in werte()], ["31", "21", "12"])
        self.assertTrue(tabelle.heading("id", "text").endswith("↓"))
        tabelle.selection_set(tabelle.get_children()[1])
        anwendung.unzugeordnet_filter.set("  AbC  ")
        self.assertEqual(werte(), [("21", "ABC123")])
        self.assertEqual(tabelle.item(tabelle.selection()[0], "values"), ("21", "ABC123"))
        anwendung.unzugeordnet_filter.set("1")
        self.assertEqual([wert[0] for wert in werte()], ["31", "21", "12"])
        anwendung.unzugeordnet_filter.set("XYZ")
        self.assertEqual(werte(), [("12", "xyz456")])
        anwendung.unzugeordnet_filter.set("unbekannt")
        self.assertEqual(werte(), [])
        self.assertIn("(3)", anwendung.notebook.tab(1, "text"))
        zuruecksetzen = next(
            widget for widget in anwendung.unzugeordnet_suche.master.winfo_children()
            if widget.winfo_class() == "TButton"
        )
        zuruecksetzen.invoke()
        anwendung.unzugeordnete_sortieren("nummer")
        self.assertEqual([wert[1] for wert in werte()], ["(keine Nummer)", "ABC123", "xyz456"])
        anwendung.unzugeordnete_sortieren("nummer")
        self.assertEqual([wert[1] for wert in werte()], ["xyz456", "ABC123", "(keine Nummer)"])
        anwendung.filter["Name"].set("unbekannt")
        self.assertEqual(len(werte()), 3)
        anwendung.notebook.select(1)
        anwendung.update()
        anwendung._namensfilter_fokussieren()
        self.assertIs(anwendung.focus_lastfor(), anwendung.unzugeordnet_suche)

    def test_api_daten_button_oeffnet_gefilterte_feldzuordnung(self):
        anwendung = self.anwendung
        anwendung.easy_unzugeordnet = (
            FeldzuordnungOhneMitglied(21, "ABC123"),
            FeldzuordnungOhneMitglied(12, "xyz456"),
        )
        anwendung._unzugeordnete_anzeigen()
        anwendung.unzugeordnete_sortieren("id")
        anwendung.unzugeordnet_filter.set("XYZ")
        tabelle = anwendung.unzugeordnet_tabelle
        tabelle.selection_set(tabelle.get_children()[0])
        button = next(
            widget for widget in anwendung.unzugeordnet_suche.master.winfo_children()
            if isinstance(widget, ttk.Button) and widget["text"] == "API-Daten"
        )
        with patch("nami_easyverein_sync.oberflaeche.fenster.ApiDatenDialog") as dialog:
            button.invoke()
        dialog.assert_called_once_with(
            anwendung, anwendung.api_daten, titel="API-Daten: Feldzuordnung 12",
            feldzuordnung_id=12,
        )

    def test_feldzuordnungen_kontextmenue_kopiert_zelle_und_zeile(self):
        anwendung = self.anwendung
        anwendung.notebook.select(1)
        tabelle = anwendung.unzugeordnet_tabelle
        erste = tabelle.insert("", "end", values=("11", "123"))
        zweite = tabelle.insert("", "end", values=("22", "456"))
        tabelle.selection_set(erste)
        tabelle.focus_force()
        anwendung.update()
        x, y, breite, hoehe = tabelle.bbox(zweite, "#2")
        with patch("nami_easyverein_sync.oberflaeche.fenster.tk.Menu") as menue_klasse, \
             patch.object(anwendung, "clipboard_clear"), \
             patch.object(anwendung, "clipboard_append") as kopieren:
            tabelle.event_generate("<Button-3>", x=x + breite // 2, y=y + hoehe // 2)
            anwendung.update()
            self.assertEqual(tabelle.selection(), (zweite,))
            befehle = {call.kwargs["label"]: call.kwargs["command"]
                        for call in menue_klasse.return_value.add_command.call_args_list}
            befehle["Zelle kopieren"]()
            kopieren.assert_called_with("456")
            befehle["Markierte Zeile kopieren"]()
            kopieren.assert_called_with("22\t456")

        with patch.object(anwendung, "_kontextmenue_oeffnen") as menue:
            tabelle.event_generate("<Shift-F10>")
            anwendung.update()
            menue.assert_called_once()
        with patch.object(anwendung, "_zwischenablage_befuellen") as kopieren:
            anwendung.zelle_kopieren()
        kopieren.assert_called_once_with("22", "Zellinhalt in die Zwischenablage kopiert.")

    def test_gespeicherte_zugangsdaten_starten_nur_einen_abruf(self):
        anwendung = self.anwendung
        with patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_laden", return_value=("123", "testpasswort")), \
             patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread") as thread:
            anwendung.laden.invoke()
            thread.assert_called_once()
            self.assertEqual(thread.call_args.kwargs["args"], ("123", "testpasswort"))
            anwendung.laden.invoke()
            thread.assert_called_once()
            self.assertEqual(str(anwendung.zugangsdaten_button["state"]), "disabled")
            self.assertIn("NaMi-Mitglieder werden geladen", anwendung.liste_meldung.get())

    def test_nami_fortschritt_anzeigen(self):
        anwendung = self.anwendung
        anwendung._ladevorgang_starten("NaMi lädt Mitglieder …")
        anwendung.nami_ereignisse.put(NaMiFortschritt(2, 5))
        anwendung.ergebnis_pruefen()
        self.assertEqual(str(anwendung.progressbar["mode"]), "determinate")
        self.assertEqual(float(anwendung.progressbar["maximum"]), 5)
        self.assertEqual(float(anwendung.progressbar["value"]), 2)
        self.assertIn("2 von 5", anwendung.liste_meldung.get())
        self.assertEqual(str(anwendung.abgleich_button["state"]), "disabled")

        anwendung.ergebnisse.put(([Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")], None))
        anwendung.ergebnis_pruefen()
        self.assertEqual(str(anwendung.progressbar["mode"]), "indeterminate")
        self.assertTrue(anwendung.nami_geladen)

    def test_na_mi_hintergrundprozess_leitet_ereignisse_und_ergebnis_weiter(self):
        anwendung = self.anwendung
        mitglied = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")

        def laden(nummer, passwort, *, fortschritt, rohdaten):
            fortschritt(NaMiFortschritt(0, 1))
            fortschritt(NaMiFortschritt(1, 1))
            return [mitglied]

        anwendung._ladevorgang_starten("NaMi lädt Mitglieder …")
        with patch("nami_easyverein_sync.oberflaeche.fenster.mitglieder_laden", side_effect=laden):
            anwendung.laden_im_hintergrund("nummer", "passwort")
        anwendung.ergebnis_pruefen()
        self.assertEqual(anwendung.mitglieder, [mitglied])
        self.assertIn("abgeschlossen", anwendung.meldung.get())

    def test_fortschritt_kurz_vor_ergebnis_ueberschreibt_nicht_den_abschluss(self):
        anwendung = self.anwendung
        anwendung._ladevorgang_starten("NaMi lädt Mitglieder …")

        def ergebnis():
            anwendung.nami_ereignisse.put(NaMiFortschritt(1, 1))
            return [Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")], None

        with patch.object(anwendung.ergebnisse, "get_nowait", side_effect=ergebnis):
            anwendung.ergebnis_pruefen()
        self.assertEqual(str(anwendung.progressbar["mode"]), "indeterminate")
        self.assertIn("abgeschlossen", anwendung.meldung.get())
        self.assertTrue(anwendung.nami_ereignisse.empty())

    def test_fehler_beendet_fortschritt_und_sperrt_abgleich(self):
        anwendung = self.anwendung
        anwendung._ladevorgang_starten("NaMi lädt Mitglieder …")
        anwendung.nami_ereignisse.put(NaMiFortschritt(1, 5))
        anwendung.ergebnisse.put((None, "Testfehler"))
        with patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror"):
            anwendung.ergebnis_pruefen()
        self.assertEqual(str(anwendung.progressbar["mode"]), "indeterminate")
        self.assertFalse(anwendung.nami_geladen)
        self.assertEqual(str(anwendung.abgleich_button["state"]), "disabled")

    def test_zugangsdaten_speichern_und_ersetzen_setzt_ergebnisse_zurueck(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [Mitglied("1", "Anna", "Muster", None, "Normal", "Rover", "Aktiv")]
        anwendung.easy_status = {
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        }
        anwendung.abgleich_button.configure(state="normal")
        with patch("nami_easyverein_sync.oberflaeche.fenster.simpledialog.askstring", side_effect=["123", " testpasswort "]) as eingabe, \
             patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_speichern") as speichern, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showinfo"):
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.simpledialog.askstring", side_effect=["123", None]), \
             patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_speichern") as speichern:
            anwendung.zugangsdaten_eingeben()
            speichern.assert_not_called()
        with patch("nami_easyverein_sync.oberflaeche.fenster.simpledialog.askstring", side_effect=["123", "testpasswort"]), \
             patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_speichern", side_effect=RuntimeError("testpasswort")), \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror") as fehler:
            anwendung.zugangsdaten_eingeben()
            self.assertNotIn("testpasswort", fehler.call_args.args[1])
        self.assertEqual(
            anwendung.easy_status,
            {"1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value},
        )

    def test_fehlende_oder_nicht_lesbare_zugangsdaten_starten_keinen_abruf(self):
        anwendung = self.anwendung
        with patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread") as thread, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showwarning") as warnung:
            anwendung.starten()
            warnung.assert_called_once()
            thread.assert_not_called()
        with patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_laden", side_effect=RuntimeError("geheim")), \
             patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread") as thread, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror") as fehler:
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

    def test_anlage_nur_nach_abgleich_fuer_eindeutiges_aktives_mitglied(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "Rover", "Aktiv")
        anwendung.mitglieder = [m]
        self.assertFalse(anwendung._anlage_moeglich(m))
        anwendung.easy_abgeglichen = True
        self.assertTrue(anwendung._anlage_moeglich(m))
        anwendung.mitglieder.append(Mitglied("1", "Ben", "Muster", None, "", "", "Inaktiv"))
        self.assertFalse(anwendung._anlage_moeglich(m))
        anwendung.mitglieder.pop()
        anwendung.easy_status["1"] = EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN
        self.assertFalse(anwendung._anlage_moeglich(m))
        anwendung.easy_status.clear()
        anwendung.anlage_gesperrt.add("1")
        self.assertFalse(anwendung._anlage_moeglich(m))

    def test_inaktive_dublette_aus_suche_verhindert_anlage(self):
        anwendung = self.anwendung
        mitglied = Mitglied("1", "Anna", "Muster", None, "", "Rover", "Aktiv",
                            nummer_mehrfach=True)
        anwendung.mitglieder = [mitglied]
        anwendung.easy_abgeglichen = True
        self.assertIn("mehrfach", anwendung._anlage_hinderungsgrund(mitglied))

    def test_abweichungsdialog_bestaetigt_leeren_und_explizite_gruppenauswahl(self):
        self._abweichungsdialog_bestaetigt_leeren_und_explizite_gruppenauswahl()

    def test_abweichungsdialog_schaltflaechen_bei_hoher_skalierung_sichtbar(self):
        skalierung = self.anwendung.tk.call("tk", "scaling")
        self.anwendung.tk.call("tk", "scaling", 2.5)
        self.anwendung.style.configure("TLabel", font=("Segoe UI", 22))
        try:
            self._abweichungsdialog_bestaetigt_leeren_und_explizite_gruppenauswahl()
        finally:
            self.anwendung.tk.call("tk", "scaling", skalierung)

    def _abweichungsdialog_bestaetigt_leeren_und_explizite_gruppenauswahl(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "Wölflinge", "Aktiv",
                        strasse="", id=1)
        easy = EasyVereinMitglied(
            vorname="Anna", nachname="Muster", strasse="Weg 1",
            gruppen_ids=frozenset({10}), id=2, kontakt_id=3,
        )
        snapshot = Momentaufnahme(nami, easy, (
            AktuelleGruppenzuordnung(20, Gruppe(10, "Andere"), None, None),
        ))
        einstellungen = Einstellungen(gruppen={"Wölfling": Gruppe(1, "Wölflinge")})
        beobachtet = []
        geometrie = []
        groesse_bestaetigt = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            quelle, wert, nami_ziel, easy_ziel, eingabe = dialog.felder["strasse"]
            beobachtet.append((nami_ziel.get(), easy_ziel.get(),
                               dialog.entfernen[20].get(), dialog.hinzufuegen[1].get()))
            quelle.set("NaMi")
            dialog._quelle_geaendert("strasse")
            easy_ziel.set(True)
            dialog.entfernen[20].set(True)
            dialog.hinzufuegen[1].set(True)
            groesse_bestaetigt.append(_dialoggroesse_abwarten(dialog, 680, 480))
            if not groesse_bestaetigt[-1]:
                dialog.cancel()
                return
            schaltflaechen = (dialog.speichern_button, dialog.schliessen_button)
            beobachtet.append(tuple(
                bool(button.winfo_ismapped())
                and button.winfo_width() >= button.winfo_reqwidth()
                and button.winfo_height() >= button.winfo_reqheight()
                and dialog.winfo_rootx() <= button.winfo_rootx()
                and button.winfo_rootx() + button.winfo_width()
                <= dialog.winfo_rootx() + dialog.winfo_width()
                and dialog.winfo_rooty() <= button.winfo_rooty()
                and button.winfo_rooty() + button.winfo_height()
                <= dialog.winfo_rooty() + dialog.winfo_height()
                for button in schaltflaechen
            ))
            geometrie.append({
                "dialog": (dialog.winfo_rootx(), dialog.winfo_rooty(),
                           dialog.winfo_width(), dialog.winfo_height()),
                "schaltflaechen": [
                    (button.winfo_ismapped(), button.winfo_rootx(), button.winfo_rooty(),
                     button.winfo_width(), button.winfo_height(),
                     button.winfo_reqwidth(), button.winfo_reqheight())
                    for button in schaltflaechen
                ],
            })
            dialog.speichern()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot), \
             patch("nami_easyverein_sync.oberflaeche.dialoge.aenderungen_ausfuehren") as schreiben, \
             patch("nami_easyverein_sync.oberflaeche.dialoge.AenderungsVorschauDialog", return_value=SimpleNamespace(result=True)) as vorschau, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.askyesno", return_value=True) as bestaetigen:
            dialog = AbweichungenBearbeitenDialog(
                anwendung, "1", ("1", "pass"), "token", einstellungen,
            )
        self.assertEqual(groesse_bestaetigt, [True], "Dialoggröße nicht rechtzeitig bestätigt")
        self.assertEqual(dialog.result, (True, True))
        self.assertEqual(beobachtet, [(False, False, False, False), (True, True)], geometrie)
        bestaetigen.assert_called_once()
        self.assertIn("Gruppe löschen: Andere", vorschau.call_args.args[1])
        self.assertIn("Gruppe hinzufügen: Wölflinge", vorschau.call_args.args[1])
        self.assertEqual(schreiben.call_args.args[-1], Auswahl(
            (Feldaenderung("strasse", "", False, True),), (20,), (1,),
        ))

    def test_abweichungsdialog_abbruch_der_vorschau_schreibt_nichts(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv", id=1)
        easy = EasyVereinMitglied(vorname="Anne", nachname="Muster",
                                  gruppen_ids=frozenset(), id=2, kontakt_id=3)
        snapshot = Momentaufnahme(nami, easy, ())

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            quelle, _wert, _nami_ziel, easy_ziel, _eingabe = dialog.felder["vorname"]
            quelle.set("NaMi")
            dialog._quelle_geaendert("vorname")
            easy_ziel.set(True)
            dialog.speichern()
            dialog.cancel()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot), \
             patch("nami_easyverein_sync.oberflaeche.dialoge.aenderungen_ausfuehren") as schreiben, \
             patch("nami_easyverein_sync.oberflaeche.dialoge.AenderungsVorschauDialog", return_value=SimpleNamespace(result=None)):
            dialog = AbweichungenBearbeitenDialog(
                anwendung, "1", ("1", "pass"), "token", Einstellungen(),
            )
        self.assertIsNone(dialog.result)
        schreiben.assert_not_called()

    def test_gruppensuche_erhaelt_auswahl_und_vorschau_zeigt_ausgeblendete_gruppe(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "Wölflinge", "Aktiv", id=1)
        gruppen = tuple(
            AktuelleGruppenzuordnung(100 + i, Gruppe(200 + i, f"Gruppe {i:02}"), None, None)
            for i in range(30)
        )
        easy = EasyVereinMitglied(
            vorname="Anna", nachname="Muster", gruppen_ids=frozenset(g.gruppe.id for g in gruppen),
            id=2, kontakt_id=3,
        )
        snapshot = Momentaufnahme(nami, easy, gruppen)
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            dialog.tabs.select(1)
            dialog.geometry("680x480")
            dialog.update()
            scrollbar = dialog.gruppen_canvas.yview()[1] < 1
            hinweis = next(w for w in dialog.gruppen_inhalt.winfo_children()
                           if isinstance(w, tk.ttk.Label) and str(w.cget("text")).startswith(
                               "Aktuelle NaMi-Stufen:"))
            vorher = dialog.gruppen_canvas.yview()[0]
            hinweis.event_generate("<MouseWheel>", delta=-120)
            dialog.update_idletasks()
            mausrad = dialog.gruppen_canvas.yview()[0] > vorher
            dialog.entfernen[100].set(True)
            dialog.gruppen_suche.set("GRUPPE 29")
            dialog.update_idletasks()
            beobachtet.append((
                scrollbar, mausrad, dialog.entfernen[100].get(), dialog.gruppen_zeilen[0][1].winfo_ismapped(),
                dialog.gruppen_zeilen[29][1].winfo_ismapped(), dialog.gruppen_treffer.get(),
                dialog.auswahl_text.get(),
            ))
            dialog.speichern()
            dialog.gruppen_suche.set("")
            dialog.update_idletasks()
            beobachtet.append(dialog.gruppen_zeilen[0][1].winfo_ismapped())
            dialog.cancel()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot), \
             patch("nami_easyverein_sync.oberflaeche.dialoge.aenderungen_ausfuehren") as schreiben, \
             patch("nami_easyverein_sync.oberflaeche.dialoge.AenderungsVorschauDialog", return_value=SimpleNamespace(result=None)) as vorschau:
            AbweichungenBearbeitenDialog(anwendung, "1", ("1", "pass"), "token", Einstellungen())
        self.assertEqual(beobachtet[0][:5], (True, True, True, 0, 1))
        self.assertIn("1 von 30", beobachtet[0][5])
        self.assertIn("Zuordnungen entfernen 1", beobachtet[0][6])
        self.assertTrue(beobachtet[1])
        self.assertIn("Gruppe löschen: Gruppe 00 (Zuordnung 100)", vorschau.call_args.args[1])
        schreiben.assert_not_called()

    def test_stufentabelle_zeigt_abweichungen_und_moegliche_aktionen(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "Wölflinge", "Aktiv",
                        aktive_stufen=("Jungpfadfinder",), id=1)
        gruppen = (
            AktuelleGruppenzuordnung(20, Gruppe(2, "Jung"), None, None),
            AktuelleGruppenzuordnung(30, Gruppe(3, "Pfad"), None, None),
            AktuelleGruppenzuordnung(40, Gruppe(4, "Leiter"), None, None),
        )
        easy = EasyVereinMitglied(vorname="Anna", nachname="Muster",
                                  gruppen_ids=frozenset({2, 3, 4}), id=2, kontakt_id=3)
        snapshot = Momentaufnahme(nami, easy, gruppen)
        einstellungen = Einstellungen(gruppen={
            "Wölfling": Gruppe(1, "Wölfe"), "Jungpfadfinder": Gruppe(2, "Jung"),
            "Pfadfinder": Gruppe(3, "Pfad"),
        })
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            try:
                dialog.tabs.select(1)
                dialog.geometry("680x480")
                dialog.update_idletasks()
                tabelle = dialog.stufen_tabelle
                zeilen = [
                    tuple(str(tabelle.grid_slaves(row=zeile, column=spalte)[0].cget("text"))
                          for spalte in range(5))
                    for zeile in range(1, 5)
                ]
                zusatz = [str(widget.cget("text")) for widget in dialog.gruppen_inhalt.winfo_children()
                          if isinstance(widget, tk.ttk.Label)]
                auswahl_vorher = (dialog.hinzufuegen[1].get(), dialog.entfernen[30].get())
                tabelle.grid_slaves(row=1, column=4)[0].invoke()
                dialog.entfernen[30].set(True)
                beobachtet.append((
                    zeilen, zusatz, auswahl_vorher, dialog._auswahl_erstellen(),
                    (tabelle.winfo_width(), tabelle.winfo_reqwidth(),
                     dialog.gruppen_inhalt.winfo_width(), dialog.gruppen_inhalt.winfo_reqwidth(),
                     dialog.gruppen_canvas.winfo_width()),
                ))
            finally:
                dialog.cancel()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot):
            AbweichungenBearbeitenDialog(anwendung, "1", ("1", "pass"), "token", einstellungen)
        zeilen, zusatz, vorher, auswahl, breiten = beobachtet[0]
        self.assertEqual(zeilen[0], ("Wölfling", "Ja", "Wölfe\nnicht zugeordnet", "Abweichung", "Hinzufügen"))
        self.assertEqual(zeilen[1][1:], ("Ja", "Jung\nzugeordnet", "Gleich", "Entfernen: siehe unten"))
        self.assertEqual(zeilen[2][1:], ("Nein", "Pfad\nzugeordnet", "Abweichung", "Entfernen: siehe unten"))
        self.assertEqual(zeilen[3][2:], ("Nicht zugeordnet\nnicht prüfbar", "Nicht prüfbar", "Hinzufügen gesperrt"))
        self.assertFalse(any("Bei Leitung wird nur die Leitergruppe" in text for text in zusatz))
        self.assertEqual(vorher, (False, False))
        self.assertEqual(auswahl, Auswahl(entfernen=(30,), hinzufuegen=(1,)))
        self.assertLessEqual(breiten[0] + 32, breiten[4], breiten)

    def test_leiterdialog_bietet_nur_leitergruppe_zum_hinzufuegen_an(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "Wölflinge", "Aktiv",
                        leiter=True, aktive_stufen=("Rover",), id=1)
        gruppen = (AktuelleGruppenzuordnung(20, Gruppe(10, "Andere"), None, None),)
        easy = EasyVereinMitglied(vorname="Anna", nachname="Muster",
                                  gruppen_ids=frozenset({10}), id=2, kontakt_id=3)
        snapshot = Momentaufnahme(nami, easy, gruppen)
        einstellungen = Einstellungen(gruppen={
            "Wölfling": Gruppe(1, "Wölfe"), "Rover": Gruppe(2, "Rover"),
            "Leiter": Gruppe(5, "Leitung"),
        })
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            try:
                dialog.tabs.select(1)
                dialog.update_idletasks()
                tabelle = dialog.stufen_tabelle
                zeile = tuple(str(tabelle.grid_slaves(row=1, column=spalte)[0].cget("text"))
                              for spalte in range(5))
                hinweise = [str(widget.cget("text")) for widget in dialog.gruppen_inhalt.winfo_children()
                            if isinstance(widget, tk.ttk.Label)]
                standard = (tuple(dialog.hinzufuegen), dialog.hinzufuegen[5].get(),
                            dialog.entfernen[20].get())
                tabelle.grid_slaves(row=1, column=4)[0].invoke()
                dialog.speichern()
                beobachtet.append((zeile, hinweise, standard, dialog._auswahl_erstellen()))
            finally:
                dialog.cancel()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot), \
             patch("nami_easyverein_sync.oberflaeche.dialoge.aenderungen_ausfuehren") as schreiben, \
             patch("nami_easyverein_sync.oberflaeche.dialoge.AenderungsVorschauDialog", return_value=SimpleNamespace(result=None)) as vorschau:
            AbweichungenBearbeitenDialog(anwendung, "1", ("1", "pass"), "token", einstellungen)
        zeile, hinweise, standard, auswahl = beobachtet[0]
        self.assertEqual(zeile, ("Leiter", "Ja", "Leitung\nnicht zugeordnet", "Abweichung", "Hinzufügen"))
        self.assertTrue(any("nur die Leitergruppe" in text for text in hinweise))
        self.assertEqual(standard, ((5,), False, False))
        self.assertEqual(auswahl, Auswahl(hinzufuegen=(5,)))
        self.assertIn("Gruppe hinzufügen: Leitung", vorschau.call_args.args[1])
        schreiben.assert_not_called()

    def test_unvollstaendige_feldauswahl_wird_nicht_stillschweigend_uebergangen(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv", id=1)
        easy = EasyVereinMitglied(vorname="Anne", nachname="Muster",
                                  gruppen_ids=frozenset({10}), id=2, kontakt_id=3)
        snapshot = Momentaufnahme(nami, easy, (
            AktuelleGruppenzuordnung(20, Gruppe(10, "Andere"), None, None),
        ))
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            quelle, wert, _, _, _ = dialog.felder["vorname"]
            quelle.set("NaMi")
            dialog._quelle_geaendert("vorname")
            dialog.entfernen[20].set(True)
            try:
                dialog._auswahl_erstellen()
            except ValueError as fehler:
                beobachtet.append(str(fehler))
            quelle.set("Nicht ändern")
            dialog._quelle_geaendert("vorname")
            beobachtet.append((wert.get(), dialog._auswahl_erstellen()))
            dialog.cancel()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot):
            AbweichungenBearbeitenDialog(anwendung, "1", ("1", "pass"), "token", Einstellungen())
        self.assertIn("Vorname: Zielsystem auswählen", beobachtet[0])
        self.assertEqual(beobachtet[1], ("", Auswahl(entfernen=(20,))))

    def test_abweichungsdialog_teilfehler_sperrt_erneute_uebertragung(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv", id=1)
        easy = EasyVereinMitglied(vorname="Anne", nachname="Muster",
                                  gruppen_ids=frozenset(), id=2, kontakt_id=3)
        snapshot = Momentaufnahme(nami, easy, ())
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            quelle, _wert, _nami_ziel, easy_ziel, _eingabe = dialog.felder["vorname"]
            quelle.set("NaMi")
            dialog._quelle_geaendert("vorname")
            easy_ziel.set(True)
            dialog.speichern()
            anwendung.after(150, pruefen)

        def pruefen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.laeuft:
                anwendung.after(50, pruefen)
                return
            beobachtet.append((dialog.schreibversuch, str(dialog.speichern_button["state"])))
            dialog.speichern()
            dialog.cancel()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot), \
             patch("nami_easyverein_sync.oberflaeche.dialoge.aenderungen_ausfuehren", side_effect=Schreibfehler("Unklar")) as schreiben, \
             patch("nami_easyverein_sync.oberflaeche.dialoge.AenderungsVorschauDialog", return_value=SimpleNamespace(result=True)), \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror"):
            dialog = AbweichungenBearbeitenDialog(
                anwendung, "1", ("1", "pass"), "token", Einstellungen(),
            )
        self.assertEqual(dialog.result, (True, False))
        self.assertEqual(beobachtet, [(True, "disabled")])
        schreiben.assert_called_once()

    def test_dialog_schreibt_nach_bestaetigung_in_simulierte_apis(self):
        anwendung = self.anwendung
        nami = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv", id=1)
        easy = EasyVereinMitglied(vorname="Anne", nachname="Muster",
                                  gruppen_ids=frozenset(), id=2, kontakt_id=3)
        snapshot = Momentaufnahme(nami, easy, ())
        fake_nami = MagicMock()
        fake_nami.grpId = 12
        fake_nami.s.get.return_value = {
            "id": 1, "mitgliedsNummer": 1, "status": "Aktiv", "version": 2,
            "vorname": "Anna", "nachname": "Muster", "geburtsDatum": None,
            "eintrittsdatum": None, "strasse": "", "plz": "", "ort": "",
        }
        fake_nami._check_response.side_effect = lambda antwort: antwort
        nami_request = fake_nami.s.request
        session = MagicMock()
        seite = MagicMock(status_code=200, headers={})
        seite.json.return_value = {
            "results": [{"id": 2, "contact_details":
                         "https://easyverein.com/api/v3.0/contact-details/3"}],
            "next": None,
        }
        session.get.return_value = seite
        antwort = MagicMock(status_code=200)
        antwort.json.return_value = {"id": 3}
        session.request.return_value = antwort

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AbweichungenBearbeitenDialog))
            if dialog.momentaufnahme is None:
                anwendung.after(50, bedienen)
                return
            quelle, wert, nami_ziel, easy_ziel, _eingabe = dialog.felder["vorname"]
            quelle.set("Neuer Wert")
            dialog._quelle_geaendert("vorname")
            wert.set("Anika")
            nami_ziel.set(True)
            easy_ziel.set(True)
            dialog.speichern()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.momentaufnahme_laden", return_value=snapshot), \
             patch("nami_easyverein_sync.aenderungen.momentaufnahme_laden", return_value=snapshot), \
             patch("nami_easyverein_sync.nami_service.NaMi", return_value=fake_nami), \
             patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory, \
             patch("nami_easyverein_sync.aenderungen.mitglieder_laden", return_value=[replace(nami, vorname="Anika")]), \
             patch("nami_easyverein_sync.aenderungen.einzelmitglied_laden", return_value=replace(easy, vorname="Anika")), \
             patch("nami_easyverein_sync.aenderungen.mitgliedsgruppen_laden", return_value=()), \
             patch("nami_easyverein_sync.oberflaeche.dialoge.AenderungsVorschauDialog", return_value=SimpleNamespace(result=True)):
            factory.return_value.__enter__.return_value = session
            dialog = AbweichungenBearbeitenDialog(
                anwendung, "1", ("1", "pass"), "token", Einstellungen(),
            )
        self.assertEqual(dialog.result, (True, True))
        self.assertEqual(nami_request.call_args.kwargs["json"]["vorname"], "Anika")
        self.assertEqual(session.request.call_args.args[0], "PATCH")
        self.assertEqual(session.request.call_args.kwargs["json"], {"first_name": "Anika"})

    def test_vorschau_bleibt_bei_vielen_aenderungen_scrollbar(self):
        anwendung = self.anwendung
        beobachtet = []

        def pruefen():
            dialog = next(w for w in anwendung.winfo_children()
                          if isinstance(w, AenderungsVorschauDialog))
            dialog.geometry("480x340")
            dialog.update_idletasks()
            beobachtet.append(dialog.ansicht.yview()[1] < 1)
            dialog.cancel()

        anwendung.after(50, pruefen)
        dialog = AenderungsVorschauDialog(anwendung, "\n".join(f"Änderung {i}" for i in range(100)))
        self.assertIsNone(dialog.result)
        self.assertEqual(beobachtet, [True])

    def test_abweichung_schreibfehler_startet_erneutes_einlesen(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        anwendung.mitglieder = [m]
        anwendung.easy_abgeglichen = True
        anwendung.easy_status["1"] = EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN
        anwendung.datenvergleiche["1"] = Datenvergleich((
            Feldvergleich("Vorname", "Anna", "Anne", "Abweichung"),
        ))
        anwendung.anzeigen()
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        with patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value="token"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_laden", return_value=("1", "pass")), \
             patch("nami_easyverein_sync.oberflaeche.fenster.AbweichungenBearbeitenDialog", return_value=SimpleNamespace(result=(True, False))), \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showwarning"), \
             patch.object(anwendung, "starten") as starten:
            anwendung.abweichungen_bearbeiten()
        starten.assert_called_once_with(nach_aenderung=True)
        self.assertFalse(anwendung.easy_abgeglichen)
        self.assertEqual(anwendung.datenvergleiche, {})
        self.assertEqual(anwendung.mitglieder, [])

    def test_neuladen_nach_aenderung_meldet_threadfehler(self):
        anwendung = self.anwendung
        with patch("nami_easyverein_sync.oberflaeche.fenster.zugangsdaten_laden", return_value=("1", "pass")), \
             patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread") as thread, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror") as fehler:
            thread.return_value.start.side_effect = RuntimeError("Thread nicht verfügbar")
            anwendung.starten(nach_aenderung=True)
        self.assertFalse(anwendung.laeuft)
        self.assertFalse(anwendung.nach_aenderung_abgleichen)
        self.assertEqual(str(anwendung.laden["state"]), "normal")
        fehler.assert_called_once()

    def test_schreibfehler_setzt_abgleich_zurueck_und_sperrt_erneuten_versuch(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        anwendung.mitglieder = [m]
        anwendung.easy_abgeglichen = True
        anwendung.anzeigen()
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        with patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value="token"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.MitgliedAnlegenDialog", return_value=SimpleNamespace(result=(True, False))):
            anwendung.anlage_oeffnen()
        self.assertFalse(anwendung.easy_abgeglichen)
        self.assertIn("1", anwendung.anlage_gesperrt)
        self.assertFalse(anwendung._anlage_moeglich(m))

    def test_anlagedialog_uebernimmt_vorschlaege_und_validiert_datum(self):
        anwendung = self.anwendung
        m = Mitglied(
            "001", "Anna", "Muster", date(2012, 4, 3), "Normal", "Rover", "Aktiv",
            eintrittsdatum=date(2020, 1, 2), strasse="Weg 1", plz="01234", ort="Ort",
            aktive_stufen=("Wölfling", "Jungpfadfinder", "Pfadfinder", "Rover"),
        )
        beobachtet = []
        groesse_bestaetigt = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            groesse_bestaetigt.append(_dialoggroesse_abwarten(dialog, 680, 480))
            if not groesse_bestaetigt[-1]:
                dialog.cancel()
                return
            beobachtet.append(dialog.canvas.bbox("all")[3] > dialog.canvas.winfo_height())
            beobachtet.append(
                dialog.anlegen_button.winfo_rooty() + dialog.anlegen_button.winfo_height()
                <= dialog.winfo_rooty() + dialog.winfo_height()
            )
            dialog._fokus_sichtbar(SimpleNamespace(widget=dialog.eingaben["ort"]))
            dialog.update_idletasks()
            ort = dialog.eingaben["ort"]
            beobachtet.append(
                ort.winfo_rooty() >= dialog.canvas.winfo_rooty()
                and ort.winfo_rooty() + ort.winfo_height()
                <= dialog.canvas.winfo_rooty() + dialog.canvas.winfo_height()
                and ort.winfo_rootx() + ort.winfo_width()
                <= dialog.canvas.winfo_rootx() + dialog.canvas.winfo_width()
            )
            beobachtet.append((dialog.variablen["vorname"].get(),
                                dialog.variablen["geburtsdatum"].get(),
                                dialog.gruppen[4].get()))
            dialog.variablen["anmeldename"].set("anna-muster")
            dialog.variablen["eintrittsdatum"].set("ungültig")
            beobachtet.append(dialog.validate())
            beobachtet.append(dialog.feldfehler["eintrittsdatum"].get())
            beobachtet.append(dialog.focus_lastfor() == dialog.eingaben["eintrittsdatum"])
            dialog.variablen["eintrittsdatum"].set("03.02.2021")
            dialog.ok()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.mitglied_anlegen"):
            dialog = MitgliedAnlegenDialog(anwendung, m, Einstellungen(gruppen={
                "Wölfling": Gruppe(1, "Wölflinge"), "Jungpfadfinder": Gruppe(2, "Jupfis"),
                "Pfadfinder": Gruppe(3, "Pfadis"), "Rover": Gruppe(4, "Rover"),
            }), "token")
        self.assertEqual(groesse_bestaetigt, [True], "Dialoggröße nicht rechtzeitig bestätigt")
        self.assertEqual(beobachtet, [True, True, True, ("Anna", "03.04.2012", True), False,
                                      "Gültiges Datum als TT.MM.JJJJ eingeben.", True])
        self.assertEqual(dialog.result, (True, True))
        self.assertEqual(dialog.anlage_daten.nummer, "001")
        self.assertEqual(dialog.anlage_daten.eintrittsdatum, date(2021, 2, 3))
        self.assertEqual(dialog.anlage_daten.gruppen_ids, (1, 2, 3, 4))

    def test_vorprueffehler_erhaelt_eingaben_und_erlaubt_korrektur(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog.variablen["anmeldename"].set("test-anmeldung")
            dialog.variablen["ort"].set("Korrigierbar")
            dialog.ok()

            def nach_fehler():
                beobachtet.extend((dialog.winfo_exists(), dialog.variablen["ort"].get(),
                                   dialog.status.get(), str(dialog.anlegen_button["state"])))
                dialog.cancel()
            dialog.after(300, nach_fehler)

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.mitglied_anlegen", side_effect=AnlageFehler("Dublettenprüfung fehlgeschlagen")):
            dialog = MitgliedAnlegenDialog(anwendung, m, Einstellungen(), "token")
        self.assertEqual(beobachtet, [1, "Korrigierbar", "Dublettenprüfung fehlgeschlagen", "normal"])
        self.assertIsNone(dialog.result)

    def test_teilanlage_bleibt_sichtbar_und_ist_nicht_wiederholbar(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog.variablen["anmeldename"].set("test-anmeldung")
            dialog.ok()

            def nach_fehler():
                beobachtet.extend((dialog.status.get(), str(dialog.anlegen_button["state"]),
                                   dialog.abbrechen_button["text"], dialog.result))
                dialog.ok()
                dialog.cancel()
            dialog.after(300, nach_fehler)

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.mitglied_anlegen", side_effect=AnlageFehler(
                "Kontakt angelegt; Mitglied prüfen.", schreibversuch=True)) as anlegen:
            MitgliedAnlegenDialog(anwendung, m, Einstellungen(), "token")
        self.assertEqual(beobachtet, ["Kontakt angelegt; Mitglied prüfen.", "disabled",
                                      "Schließen", (True, False)])
        anlegen.assert_called_once()

    def test_laufende_anlage_zeigt_fortschritt_und_kann_nicht_geschlossen_werden(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        freigabe = threading.Event()
        self.addCleanup(freigabe.set)
        beobachtet = []

        def anlegen(_schluessel, _daten, *, feldname, fortschritt):
            fortschritt("Dublettenprüfung läuft …")
            freigabe.wait(3)
            raise AnlageFehler("Prüfung fehlgeschlagen.")

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog.variablen["anmeldename"].set("test-anmeldung")
            dialog.ok()

            def waehrenddessen():
                dialog.cancel()
                dialog.ok()
                beobachtet.extend((dialog.winfo_exists(), dialog.status.get(),
                                   str(dialog.anlegen_button["state"])))
                freigabe.set()
                dialog.after(300, dialog.cancel)
            dialog.after(200, waehrenddessen)

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.mitglied_anlegen", side_effect=anlegen) as aufruf:
            dialog = MitgliedAnlegenDialog(anwendung, m, Einstellungen(), "token")
        self.assertEqual(beobachtet, [1, "Dublettenprüfung läuft …", "disabled"])
        aufruf.assert_called_once()
        self.assertIsNone(dialog.result)

    def test_zusaetzliche_gruppen_sind_optional_auswaehlbar(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "Rover", "Aktiv")
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog._gruppen_abrufen()

            def nach_abruf():
                beobachtet.extend((dialog.gruppen[4].get(), dialog.gruppen[8].get()))
                dialog.gruppen[8].set(True)
                dialog.variablen["anmeldename"].set("test-anmeldung")
                dialog.ok()
            dialog.after(300, nach_abruf)

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.gruppen_laden", return_value=[Gruppe(4, "Rover"), Gruppe(8, "Weitere")]), \
             patch("nami_easyverein_sync.oberflaeche.dialoge.mitglied_anlegen"):
            dialog = MitgliedAnlegenDialog(anwendung, m, Einstellungen(gruppen={
                "Rover": Gruppe(4, "Rover"),
            }), "token")
        self.assertEqual(beobachtet, [True, False])
        self.assertEqual(dialog.anlage_daten.gruppen_ids, (4, 8))

    def test_fehler_beim_gruppenladen_erhaelt_eingaben_und_erlaubt_erneuten_abruf(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog.variablen["anmeldename"].set("test-anmeldung")
            dialog._gruppen_abrufen()

            def nach_fehler():
                beobachtet.extend((dialog.variablen["anmeldename"].get(),
                                   dialog.status.get(), str(dialog.gruppen_laden_button["state"])))
                dialog.cancel()
            dialog.after(300, nach_fehler)

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.gruppen_laden", side_effect=RuntimeError("nicht anzeigen")):
            MitgliedAnlegenDialog(anwendung, m, Einstellungen(), "token")
        self.assertEqual(beobachtet, [
            "test-anmeldung", "Gruppen konnten nicht geladen werden (RuntimeError).", "normal",
        ])

    def test_fehlender_hintergrundthread_laesst_dialog_bedienbar(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        beobachtet = []

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog.variablen["anmeldename"].set("test-anmeldung")
            dialog.ok()
            beobachtet.extend((dialog.status.get(), str(dialog.anlegen_button["state"]), dialog.laeuft))
            dialog.cancel()

        anwendung.after(50, bedienen)
        with patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread") as thread, patch("nami_easyverein_sync.oberflaeche.dialoge.mitglied_anlegen") as anlegen:
            thread.return_value.start.side_effect = RuntimeError("Thread nicht verfügbar")
            MitgliedAnlegenDialog(anwendung, m, Einstellungen(), "token")
        self.assertIn("konnte nicht gestartet", beobachtet[0])
        self.assertEqual(beobachtet[1:], ["normal", False])
        anlegen.assert_not_called()

    def test_anlagedialog_abbrechen_startet_keine_anlage(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        anwendung.mitglieder = [m]
        anwendung.easy_abgeglichen = True
        anwendung.anzeigen()
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        with patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value="token"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.MitgliedAnlegenDialog", return_value=SimpleNamespace(result=None)), \
             patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread") as thread:
            anwendung.anlage_oeffnen()
        thread.assert_not_called()

    def test_echter_dialog_abbrechen_schreibt_nichts(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")

        def abbrechen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog.cancel()

        anwendung.after(50, abbrechen)
        with patch("nami_easyverein_sync.oberflaeche.dialoge.mitglied_anlegen") as anlegen:
            dialog = MitgliedAnlegenDialog(anwendung, m, Einstellungen(), "token")
        anlegen.assert_not_called()
        self.assertIsNone(dialog.result)

    def test_anlagedialog_bleibt_mit_groesserer_schrift_bedienbar(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "Rover", "Aktiv")
        beobachtet = []
        groesse_bestaetigt = []
        alte_schriften = {
            stil: anwendung.style.lookup(stil, "font")
            for stil in ("Dialog.TLabel", "DialogHint.TLabel", "TButton", "Accent.TButton")
        }
        for stil in alte_schriften:
            anwendung.style.configure(stil, font=("Segoe UI", 13))

        def bedienen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            groesse_bestaetigt.append(_dialoggroesse_abwarten(dialog, 680, 480))
            if not groesse_bestaetigt[-1]:
                dialog.cancel()
                return
            dialog._fokus_sichtbar(SimpleNamespace(widget=dialog.eingaben["ort"]))
            dialog.update_idletasks()
            ort = dialog.eingaben["ort"]
            beobachtet.extend((
                dialog.canvas.bbox("all")[3] > dialog.canvas.winfo_height(),
                ort.winfo_rooty() >= dialog.canvas.winfo_rooty()
                and ort.winfo_rooty() + ort.winfo_height()
                <= dialog.canvas.winfo_rooty() + dialog.canvas.winfo_height(),
                dialog.anlegen_button.winfo_rooty() + dialog.anlegen_button.winfo_height()
                <= dialog.winfo_rooty() + dialog.winfo_height(),
            ))
            dialog.cancel()

        try:
            anwendung.after(50, bedienen)
            MitgliedAnlegenDialog(anwendung, m, Einstellungen(), "token")
        finally:
            for stil, schrift in alte_schriften.items():
                anwendung.style.configure(stil, font=schrift)
            anwendung.update()
        self.assertEqual(groesse_bestaetigt, [True], "Dialoggröße nicht rechtzeitig bestätigt")
        self.assertEqual(beobachtet, [True, True, True])

    def test_anlage_startet_nach_bestaetigung_und_erneuert_den_abgleich(self):
        anwendung = self.anwendung
        m = Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv")
        anwendung.mitglieder = [m]
        anwendung.easy_abgeglichen = True
        anwendung.anzeigen()
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        with patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value="token"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.MitgliedAnlegenDialog", return_value=SimpleNamespace(result=(True, True))), \
             patch.object(anwendung, "abgleichen") as abgleich, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showinfo"):
            anwendung.anlage_oeffnen()
        abgleich.assert_called_once()
        self.assertIn("1", anwendung.anlage_gesperrt)
        self.assertFalse(anwendung.easy_abgeglichen)

    def test_dialog_uebertraegt_bearbeitete_daten_ueber_simulierte_api(self):
        anwendung = self.anwendung
        m = Mitglied("001", "Anna", "Muster", date(2012, 4, 3), "", "", "Aktiv")
        anwendung.mitglieder = [m]
        anwendung.easy_abgeglichen = True
        anwendung.anzeigen()
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        session = MagicMock()

        def seite(eintraege):
            antwort = MagicMock(status_code=200)
            antwort.headers = {}
            antwort.json.return_value = {"results": eintraege, "next": None}
            return antwort

        def erstellt(daten):
            antwort = MagicMock(status_code=201)
            antwort.json.return_value = daten
            antwort.text = json.dumps(daten)
            return antwort

        session.get.side_effect = [
            seite([{"id": 7, "name": "DPSG Mitglieds-Nr.", "kind": "e"}]),
            seite([]), seite([]), seite([]),
        ]
        session.post.side_effect = [
            erstellt({"id": 11}), erstellt({"id": 22}),
            erstellt([{"status": 201, "data": {"success": True}}]),
        ]

        def bestaetigen():
            dialog = next(w for w in anwendung.winfo_children() if isinstance(w, MitgliedAnlegenDialog))
            dialog.variablen["anmeldename"].set("anna-muster")
            dialog.variablen["ort"].set("Musterort")
            dialog.ok()

        anwendung.after(50, bestaetigen)
        with patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value="token"), \
             patch("nami_easyverein_sync.easyverein_service.requests.Session") as factory, \
             patch.object(anwendung, "abgleichen") as abgleich, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showinfo"):
            factory.return_value.__enter__.return_value = session
            anwendung.anlage_oeffnen()
        self.assertEqual(session.post.call_count, 3)
        self.assertEqual(session.post.call_args_list[0].kwargs["json"]["city"], "Musterort")
        self.assertEqual(session.post.call_args_list[0].kwargs["json"]["date_of_birth"], "2012-04-03")
        self.assertEqual(session.post.call_args_list[2].kwargs["json"]["entries"][0]["value"], "001")
        abgleich.assert_called_once()

    def test_datenvergleich_detail_und_abweichungsfilter(self):
        anwendung = self.anwendung
        anwendung.einstellungen = Einstellungen(gruppen={
            "Wölfling": Gruppe(1, "Wölflinge"), "Jungpfadfinder": Gruppe(2, "Jupfis"),
            "Pfadfinder": Gruppe(3, "Pfadis"), "Rover": Gruppe(4, "Rover"),
        })
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "", "Rover", "Aktiv"),
            Mitglied("2", "Ben", "Muster", None, "", "Rover", "Aktiv"),
        ]
        daten = {
            "1": EasyVereinMitglied(vorname="Anna", nachname="Muster", gruppen_ids=frozenset({4})),
            "2": EasyVereinMitglied(vorname="Benjamin", nachname="Muster", gruppen_ids=None),
        }
        anwendung.filter["Status"].set("Alle")
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({
            nummer: EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value for nummer in daten
        }, False, mitglieder=daten), None, None))
        anwendung.easy_ergebnis_pruefen()
        zeilen = anwendung.tabelle.get_children()
        self.assertEqual(anwendung.tabelle.item(zeilen[0], "values")[-2], "Stimmen überein")
        self.assertIn("Abweichungen", anwendung.tabelle.item(zeilen[1], "values")[-2])
        self.assertIn("Nicht vollständig prüfbar", anwendung.tabelle.item(zeilen[1], "values")[-2])
        self.assertEqual(anwendung.tabelle.item(zeilen[0], "tags"), ("datenvergleich_gleich",))
        anwendung.tabelle.selection_set(zeilen[1])
        anwendung.auswahl_aktualisieren()
        vorname = next(feld for feld in anwendung.vergleich_felder if feld.titel == "Vorname")
        self.assertEqual((vorname.nami, vorname.easyverein, vorname.ergebnis),
                         ("Ben", "Benjamin", "Abweichung"))
        self.assertIn("1 mit Abweichungen", anwendung.vergleich_zusammenfassung.get())
        self.assertEqual(anwendung.zusammenfassung_werte[VergleichStatus.ABWEICHUNG].get(), "1")
        anwendung.filter["Datenvergleich"].set(VergleichStatus.ABWEICHUNG.value)
        self.assertEqual(len(anwendung.tabelle.get_children()), 1)
        self.assertEqual(anwendung.tabelle.item(anwendung.tabelle.get_children()[0], "values")[0], "2")

    def test_doppelte_nami_nummer_ist_nicht_vergleichbar(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv"),
            Mitglied("1", "Ben", "Muster", None, "", "", "Aktiv"),
        ]
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
        }, False, mitglieder={"1": EasyVereinMitglied()}), None, None))
        anwendung.easy_ergebnis_pruefen()
        self.assertTrue(anwendung.datenvergleiche["1"].unvollstaendig)
        self.assertIn("mehrfach", anwendung.datenvergleiche["1"].grund)
        self.assertEqual(anwendung._vergleich_status_fuer(anwendung.mitglieder[0]),
                         "Nicht vollständig prüfbar")

    def test_inaktive_dublette_sperrt_vergleichsdaten_des_aktiven_mitglieds(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv", nummer_mehrfach=True),
            Mitglied("2", "Ben", "Muster", None, "", "", "Aktiv"),
        ]
        ergebnis = Abgleichsergebnis({
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
            "2": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
        }, False, mitglieder={"1": EasyVereinMitglied(), "2": EasyVereinMitglied()})
        with patch("nami_easyverein_sync.oberflaeche.fenster.mitgliedsnummern_laden", return_value=ergebnis) as laden:
            anwendung.easy_im_hintergrund("token")
        self.assertEqual(laden.call_args.kwargs["nummern"], {"2"})
        anwendung.easy_ergebnis_pruefen()
        self.assertIn("mehrfach", anwendung.datenvergleiche["1"].grund)
        self.assertFalse(anwendung.datenvergleiche["1"].hat_abweichungen)

    def test_gleiche_vergleichsfelder_ausblenden_und_wieder_einblenden(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied("1", "Anna", "Muster", None, "", "", "Aktiv"),
            Mitglied("2", "Ben", "Muster", None, "", "", "Aktiv"),
        ]
        gleich = Feldvergleich("Vorname", "Anna", "Anna", "Gleich")
        anders = Feldvergleich("Ort", "A", "B", "Abweichung")
        unklar = Feldvergleich("Stufe", "Ja", "Nicht verfügbar", "Nicht prüfbar")
        anwendung.datenvergleiche = {
            "1": Datenvergleich((gleich, anders, unklar)),
            "2": Datenvergleich((gleich,)),
        }
        anwendung.easy_abgeglichen = True
        anwendung.filter["Status"].set("Alle")
        anwendung.anzeigen()
        zeilen = anwendung.tabelle.get_children()
        anwendung.tabelle.selection_set(zeilen[0])
        anwendung.auswahl_aktualisieren()
        self.assertTrue(anwendung.gleiche_daten_ausblenden.get())
        self.assertEqual(anwendung.vergleich_felder, (anders, unklar))
        self.assertEqual(len(anwendung.vergleich_detail_felder.winfo_children()), 2)

        anwendung.gleiche_daten_check.invoke()
        self.assertEqual(anwendung.vergleich_felder, (gleich, anders, unklar))
        self.assertEqual(len(anwendung.vergleich_detail_felder.winfo_children()), 3)
        anwendung.tabelle.selection_set(zeilen[1])
        anwendung.auswahl_aktualisieren()
        self.assertFalse(anwendung.gleiche_daten_ausblenden.get())
        self.assertEqual(anwendung.vergleich_felder, (gleich,))

        anwendung.gleiche_daten_check.invoke()
        self.assertEqual(anwendung.vergleich_felder, ())
        hinweis = anwendung.vergleich_detail_felder.winfo_children()[0]
        self.assertIn("stimmen überein", hinweis["text"])
        self.assertEqual(len(anwendung.datenvergleiche["2"].felder), 1)

    def test_vergleichsdetails_sind_bei_mindestgroesse_umgebrochen_und_scrollbar(self):
        anwendung = self.anwendung
        anwendung.geometry("1040x680")
        mitglied = Mitglied("1", "Anna", "Muster", None, "", "Rover", "Aktiv")
        anwendung.mitglieder = [mitglied]
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({
            "1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value,
        }, False, mitglieder={"1": EasyVereinMitglied(
            vorname="Ein sehr langer Vorname mit mehreren Bestandteilen",
            nachname="Muster", gruppen_ids=frozenset(),
        )}), None, None))
        anwendung.easy_ergebnis_pruefen()
        anwendung.tabelle.selection_set(anwendung.tabelle.get_children()[0])
        anwendung.auswahl_aktualisieren()
        anwendung.update()
        rahmen = anwendung.vergleich_detail_felder
        for feld in rahmen.winfo_children():
            for label in feld.winfo_children():
                self.assertLessEqual(int(label["wraplength"]), rahmen.winfo_width())
        anwendung.detail_canvas.yview_moveto(1)
        anwendung.update()
        self.assertAlmostEqual(anwendung.detail_canvas.yview()[1], 1.0)

    def test_abgleichuebersicht_zaehlt_mitgliedschaftsstatusse(self):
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
                VergleichStatus.ABWEICHUNG: "0",
            },
        )

    def test_datenvergleichsfilter_und_abweichungskpi_beruecksichtigen_ueberschneidungen(self):
        anwendung = self.anwendung
        anwendung.mitglieder = [
            Mitglied(str(nr), name, "Muster", None, "", "", status)
            for nr, name, status in (
                (1, "Anna", "Aktiv"), (2, "Ben", "Aktiv"), (3, "Clara", "Aktiv"),
                (4, "Dana", "Aktiv"), (5, "Eli", "Aktiv"), (6, "Frank", "Inaktiv"),
            )
        ]
        gleich = Feldvergleich("Vorname", "A", "A", "Gleich")
        anders = Feldvergleich("Ort", "A", "B", "Abweichung")
        unklar = Feldvergleich("Stufe", "Ja", "Nicht verfügbar", "Nicht prüfbar")
        anwendung.datenvergleiche = {
            "1": Datenvergleich((gleich,)),
            "2": Datenvergleich((anders,)),
            "3": Datenvergleich((anders, unklar)),
            "4": Datenvergleich((unklar,)),
            "6": Datenvergleich((anders,)),
        }
        anwendung.easy_abgeglichen = True
        anwendung.filter["Status"].set("Alle")
        anwendung.zusammenfassung_aktualisieren()
        self.assertEqual(anwendung.zusammenfassung_werte[VergleichStatus.ABWEICHUNG].get(), "2")
        self.assertIn("2 nicht vollständig prüfbar", anwendung.vergleich_zusammenfassung.get())
        for status, erwartet in (
            (VergleichStatus.GLEICH, ["1"]),
            (VergleichStatus.ABWEICHUNG, ["2", "3"]),
            (VergleichStatus.UNVOLLSTAENDIG, ["3", "4"]),
            (VergleichStatus.NICHT_VERGLICHEN, ["5", "6"]),
        ):
            with self.subTest(status=status):
                anwendung.filter["Datenvergleich"].set(status.value)
                self.assertEqual(
                    [anwendung.tabelle.item(row, "values")[0]
                     for row in anwendung.tabelle.get_children()],
                    erwartet,
                )
                self.assertEqual(
                    anwendung.zusammenfassung_werte[VergleichStatus.ABWEICHUNG].get(), "2"
                )
        anwendung.filter["Datenvergleich"].set(VergleichStatus.ABWEICHUNG.value)
        anwendung.filter["Name"].set("Ben")
        self.assertEqual(
            [anwendung.tabelle.item(row, "values")[0] for row in anwendung.tabelle.get_children()],
            ["2"],
        )
        anwendung.easy_abgeglichen = False
        anwendung.zusammenfassung_aktualisieren()
        self.assertEqual(anwendung.zusammenfassung_werte[VergleichStatus.ABWEICHUNG].get(), "—")
        self.assertEqual(anwendung.filter["Datenvergleich"].get(), "Alle")

    def test_datenvergleichsfilter_und_kennzahlen_sind_bei_mindestgroesse_sichtbar(self):
        anwendung = self.anwendung
        anwendung.geometry("1040x680")
        anwendung.easy_abgeglichen = True
        anwendung.zusammenfassung_aktualisieren()
        for variable in anwendung.zusammenfassung_werte.values():
            variable.set("1234")
        anwendung.update()
        self.assertTrue(anwendung.datenvergleich_filter.winfo_ismapped())
        self.assertFalse(anwendung.erweiterte_filter.winfo_ismapped())
        self.assertLessEqual(
            anwendung.datenvergleich_filter.winfo_rootx() + anwendung.datenvergleich_filter.winfo_width(),
            anwendung.winfo_rootx() + anwendung.winfo_width(),
        )
        self.assertFalse(hasattr(anwendung, "abweichungen_check"))
        def widgets(widget):
            for kind in widget.winfo_children():
                yield kind
                yield from widgets(kind)

        kennzahl_labels = [
            widget for widget in widgets(anwendung)
            if widget.winfo_class() == "TLabel" and widget.cget("style") in (
                "MetricLabel.TLabel", "MetricValue.TLabel", "MetricDescription.TLabel"
            )
        ]
        self.assertEqual(len(kennzahl_labels), 18)
        for label in kennzahl_labels:
            self.assertTrue(label.winfo_ismapped())
            self.assertGreaterEqual(label.winfo_width(), label.winfo_reqwidth())
            self.assertGreaterEqual(label.winfo_height(), label.winfo_reqheight())
            self.assertLessEqual(
                label.winfo_rootx() + label.winfo_width(),
                anwendung.winfo_rootx() + anwendung.winfo_width(),
            )
            self.assertLessEqual(
                label.winfo_rooty() + label.winfo_height(),
                anwendung.winfo_rooty() + anwendung.winfo_height(),
            )
        self.assertTrue(anwendung.tabelle.winfo_ismapped())
        self.assertGreaterEqual(anwendung.tabelle.winfo_height(), 80)
        anwendung.weitere_filter_button.invoke()
        anwendung.update()
        self.assertTrue(anwendung.datenvergleich_filter.winfo_ismapped())
        self.assertGreaterEqual(anwendung.tabelle.winfo_height(), 70)

    def _kennzahlentexte_pruefen(self):
        anwendung = self.anwendung

        def widgets(widget):
            for kind in widget.winfo_children():
                yield kind
                yield from widgets(kind)

        for breite, wert in ((1600, "1"), (1040, "1234"), (1600, "1234")):
            with self.subTest(breite=breite, wert=wert):
                for variable in anwendung.zusammenfassung_werte.values():
                    variable.set(wert)
                anwendung.geometry(f"{breite}x780")
                anwendung.update()
                labels = [
                    widget for widget in widgets(anwendung)
                    if widget.winfo_class() == "TLabel" and widget.cget("style") in (
                        "MetricLabel.TLabel", "MetricDescription.TLabel"
                    )
                ]
                self.assertEqual(len(labels), 12)
                for label in labels:
                    schrift = tkfont.Font(
                        root=anwendung, font=anwendung.style.lookup(label.cget("style"), "font")
                    )
                    text = label.cget("text")
                    wraplength = int(label.cget("wraplength"))
                    self.assertGreaterEqual(
                        wraplength, max(schrift.measure(wort) for wort in text.split()), text
                    )
                    self.assertGreaterEqual(label.winfo_width(), label.winfo_reqwidth(), text)
                    self.assertLessEqual(
                        label.winfo_rootx() + label.winfo_width(),
                        label.master.winfo_rootx() + label.master.winfo_width(),
                        text,
                    )
                    if label.cget("style") == "MetricLabel.TLabel":
                        wert_label = next(
                            kind for kind in label.master.winfo_children()
                            if kind.cget("style") == "MetricValue.TLabel"
                        )
                        self.assertLessEqual(
                            label.winfo_rootx() + label.winfo_width(),
                            wert_label.winfo_rootx(), text,
                        )
                        verfuegbar = wert_label.winfo_rootx() - label.winfo_rootx() - 4
                    else:
                        kopf = next(
                            kind for kind in label.master.winfo_children()
                            if kind.winfo_class() == "TFrame"
                        )
                        verfuegbar = kopf.winfo_width()
                    self.assertGreaterEqual(wraplength, min(schrift.measure(text), verfuegbar), text)

    def test_kennzahlentexte_nutzen_die_verfuegbare_breite_ohne_worttrennung(self):
        self._kennzahlentexte_pruefen()

    def test_kennzahlentexte_bei_begrenzter_fensterbreite(self):
        self.anwendung.maxsize(1040, 780)
        self._kennzahlentexte_pruefen()
        self.assertEqual(self.anwendung.winfo_width(), 1040)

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
        self.assertIn("NaMi hat keine aktiven Mitglieder zurückgegeben", anwendung.liste_meldung.get())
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
        anwendung.filter["Datenvergleich"].set(VergleichStatus.ABWEICHUNG.value)
        anwendung.filter_zuruecksetzen()
        self.assertEqual(anwendung.filter["Name"].get(), "")
        self.assertEqual(anwendung.filter["Stufe"].get(), "Alle")
        self.assertEqual(anwendung.filter["Status"].get(), "Alle")
        self.assertEqual(anwendung.filter["easyVerein-Status"].get(), "Alle")
        self.assertEqual(anwendung.filter["Datenvergleich"].get(), "Alle")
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
            "123\tAnna\tMuster\t\tNormal\tRover\tNicht verglichen\t"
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
        anwendung.api_daten.lesedaten_setzen(
            "easyVerein", {("feldzuordnung", 11): {"id": 11}},
        )
        anwendung.filter["Status"].set("Alle")
        with patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value="test-token"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror") as anzeigen:
            anwendung.abgleichen()
            anwendung.easy_ergebnisse.put((None, "Testfehler", None))
            anwendung.easy_ergebnis_pruefen()
        zeile = anwendung.tabelle.get_children()[0]
        self.assertEqual(
            anwendung.tabelle.item(zeile, "values")[-1],
            EasyVereinStatus.NOCH_NICHT_GEPRUEFT.value,
        )
        anzeigen.assert_called_once_with("easyVerein", "Testfehler")
        self.assertIsNone(anwendung.api_daten.lesedaten("easyVerein", ("feldzuordnung", 11)))

    def test_erneuerungshinweis_wird_angezeigt(self):
        anwendung = self.anwendung
        anwendung.easy_ergebnisse.put((Abgleichsergebnis({}, True), None, None))
        with patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showwarning") as warnung:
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showwarning") as warnung:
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showwarning") as warnung:
            anwendung.easy_ergebnis_pruefen()
        warnung.assert_called_once()
        self.assertIn("Erneuerung", warnung.call_args.args[1])
        self.assertNotIn("Feldzuordnung", warnung.call_args.args[1])
        self.assertIn("(1)", anwendung.notebook.tab(1, "text"))

    def test_abgelehnter_schluessel_wird_verstaendlich_gemeldet(self):
        anwendung = self.anwendung
        fehler = HTTPError(response=SimpleNamespace(status_code=401))
        with patch("nami_easyverein_sync.oberflaeche.fenster.mitgliedsnummern_laden", side_effect=fehler):
            anwendung.easy_im_hintergrund("test-token")
        with patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror") as anzeigen:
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.simpledialog.askstring", return_value="neuer-test-token"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_speichern") as speichern, \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showinfo"):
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.einstellungen_speichern") as speichern:
            anwendung.einstellungen_anwenden()
        speichern.assert_called_once_with(Einstellungen("Neue Nummer", {"Rover": Gruppe(42, "Rovergruppe")}))
        self.assertFalse(anwendung.easy_abgeglichen)
        self.assertEqual(anwendung.easy_status, {})
        with patch("nami_easyverein_sync.oberflaeche.fenster.mitgliedsnummern_laden", return_value=Abgleichsergebnis({}, False)) as laden:
            anwendung.easy_im_hintergrund("test-token")
        laden.assert_called_once_with(
            "test-token", feldname="Neue Nummer", nummern=set(), gruppen_ids={42}, rohdaten={},
            unzugeordnete_rohdaten={},
        )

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
        with patch("nami_easyverein_sync.oberflaeche.fenster.UngespeicherteEinstellungenDialog") as dialog, \
             patch("nami_easyverein_sync.oberflaeche.fenster.einstellungen_speichern") as speichern:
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.UngespeicherteEinstellungenDialog") as dialog, \
             patch("nami_easyverein_sync.oberflaeche.fenster.einstellungen_speichern") as speichern:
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.UngespeicherteEinstellungenDialog") as dialog:
            self.assertTrue(anwendung.einstellungen_schliessen())
        dialog.assert_not_called()

    def test_speicherfehler_beim_schliessen_laesst_fenster_offen(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.feldname_eingabe.set("Neu")
        with patch("nami_easyverein_sync.oberflaeche.fenster.UngespeicherteEinstellungenDialog") as dialog, \
             patch("nami_easyverein_sync.oberflaeche.fenster.einstellungen_speichern", side_effect=OSError), \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror"):
            dialog.return_value.result = True
            self.assertFalse(anwendung.einstellungen_schliessen())
        self.assertEqual(anwendung.einstellungen_fenster.state(), "normal")
        self.assertEqual(anwendung.feldname_eingabe.get(), "Neu")

    def test_hauptfenster_schuetzt_ungespeicherte_gruppenaenderung(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung._gruppen_anzeigen([Gruppe(42, "Rover")], {}, geladen=True)
        anwendung.gruppen_auswahl["Rover"].set("Rover (ID 42)")
        with patch("nami_easyverein_sync.oberflaeche.fenster.UngespeicherteEinstellungenDialog") as dialog, \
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
            anwendung.tabelle.xview_moveto(1)
            anwendung.update()
            self.assertAlmostEqual(anwendung.tabelle.xview()[1], 1.0)
            anwendung.tabelle.xview_moveto(0)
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
        with patch("nami_easyverein_sync.oberflaeche.fenster.schluessel_laden", return_value="test-token"), \
             patch("nami_easyverein_sync.oberflaeche.fenster.threading.Thread") as thread:
            anwendung.gruppen_abrufen()
        thread.assert_called_once()
        self.assertTrue(anwendung.laeuft)
        self.assertEqual(str(anwendung.einstellungen_speichern_button["state"]), "disabled")
        anwendung.gruppen_ergebnisse.put((None, "Gruppenabruf fehlgeschlagen"))
        with patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror") as fehler:
            anwendung.gruppen_ergebnis_pruefen()
        fehler.assert_called_once()
        self.assertFalse(anwendung.laeuft)
        self.assertEqual(anwendung._ausgewaehlte_gruppen(), {"Rover": Gruppe(42, "Rover")})

    def test_gruppenaenderung_setzt_abgleich_zurueck(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.easy_abgeglichen = True
        anwendung.easy_status = {"1": EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value}
        anwendung._gruppen_anzeigen([Gruppe(42, "Rover")], {}, geladen=True)
        anwendung.gruppen_auswahl["Rover"].set("Rover (ID 42)")
        with patch("nami_easyverein_sync.oberflaeche.fenster.einstellungen_speichern"):
            anwendung.einstellungen_anwenden()
        self.assertFalse(anwendung.easy_abgeglichen)
        self.assertEqual(anwendung.easy_status, {})
        self.assertIn("erneut", anwendung.meldung.get())

    def test_speicherfehler_aendert_weder_einstellungen_noch_abgleich(self):
        anwendung = self.anwendung
        anwendung.einstellungen_oeffnen()
        anwendung.feldname_eingabe.set("Anderes Feld")
        anwendung.easy_abgeglichen = True
        with patch("nami_easyverein_sync.oberflaeche.fenster.einstellungen_speichern", side_effect=OSError), \
             patch("nami_easyverein_sync.oberflaeche.fenster.messagebox.showerror") as fehler:
            anwendung.einstellungen_anwenden()
        fehler.assert_called_once()
        self.assertEqual(anwendung.einstellungen, Einstellungen())
        self.assertTrue(anwendung.easy_abgeglichen)


if __name__ == "__main__":
    unittest.main()
