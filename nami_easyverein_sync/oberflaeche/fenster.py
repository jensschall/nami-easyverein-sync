import queue
import threading
import tkinter as tk
from collections import Counter
from datetime import date
from functools import partial
from tkinter import messagebox, simpledialog, ttk
from tkinter import font as tkfont

from marshmallow import ValidationError
from requests import HTTPError

from ..api_daten import ApiDaten
from ..easyverein_service import (
    EasyVereinStatus, EasyVereinFehler, gruppen_laden, mitgliedsnummern_laden,
    schluessel_laden, schluessel_speichern,
)
from ..einstellungen import (
    GRUPPEN_ZUORDNUNGEN, Einstellungen, Gruppe, laden as einstellungen_laden,
    speichern as einstellungen_speichern,
)
from ..nami_service import (
    NaMiFortschritt, filtern, mitglieder_laden, stufen,
    zugangsdaten_laden, zugangsdaten_speichern,
)
from ..vergleich import Datenvergleich, VergleichStatus, daten_vergleichen
from .dialoge import (
    AbweichungenBearbeitenDialog, ApiDatenDialog, MitgliedAnlegenDialog,
    UngespeicherteEinstellungenDialog,
)
from .hilfen import fenstergroesse_an_bildschirm_anpassen, widget_im_canvas_sichtbar

EASY_STATUS_KENNZAHLEN = (
    EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN,
    EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN,
    EasyVereinStatus.MEHRERE_TREFFER,
    EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR,
    EasyVereinStatus.MITGLIEDSNUMMER_FEHLT,
)
EASY_STATUS_ABWEICHUNGEN = frozenset((
    EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN,
    EasyVereinStatus.MEHRERE_TREFFER,
    EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR,
    EasyVereinStatus.MITGLIEDSNUMMER_FEHLT,
))


def validierungsdetails(meldungen, pfad=""):
    if not isinstance(meldungen, dict):
        return [pfad or "(allgemein)"]
    felder = []
    for feld, details in meldungen.items():
        name = str(feld) if isinstance(feld, str) and feld.isidentifier() else "[Eintrag]"
        neuer_pfad = f"{pfad}.{name}" if pfad else name
        felder.extend(validierungsdetails(details, neuer_pfad))
    return felder


class Anwendung(tk.Tk):
    def __init__(self, einstellungen=None):
        super().__init__()
        self.title("NaMi-easyVerein-Sync")
        self.geometry("1320x780")
        self.minsize(1040, 680)
        self._design_einrichten()
        self.mitglieder = []
        self.api_daten = ApiDaten()
        self.nami_geladen = False
        self.ergebnisse = queue.Queue()
        self.nami_ereignisse: queue.Queue[NaMiFortschritt] = queue.Queue()
        self.easy_ergebnisse = queue.Queue()
        self.gruppen_ergebnisse = queue.Queue()
        self.anlage_gesperrt = set()
        self.einstellungen = einstellungen if einstellungen is not None else einstellungen_laden()
        self.easy_status = {}
        self.datenvergleiche = {}
        self.easy_unzugeordnet = ()
        self.tabellen_mitglieder = {}
        self.laeuft = False
        self.easy_abgeglichen = False
        self.nach_aenderung_abgleichen = False
        self.sortierungen = {}
        self.unzugeordnet_sortierung = None
        self.detail_werte = {}

        hauptbereich = ttk.Frame(self, style="App.TFrame", padding=(20, 10))
        hauptbereich.pack(fill="both", expand=True)

        kopf = ttk.Frame(hauptbereich, style="App.TFrame")
        kopf.pack(fill="x", pady=(0, 8))
        self.einstellungen_button = ttk.Button(
            kopf, text="Einstellungen", command=self.einstellungen_oeffnen
        )
        self.einstellungen_button.pack(side="right", anchor="n")
        ttk.Button(
            kopf, text="API-Sitzungsverlauf", command=self.api_verlauf_oeffnen,
        ).pack(side="right", anchor="n", padx=(0, 8))
        ttk.Label(kopf, text="Mitgliederabgleich", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            kopf,
            text="Schritt 1: Aktive NaMi-Mitglieder laden. Schritt 2: mit easyVerein abgleichen.",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(2, 0))

        aktionen = ttk.LabelFrame(
            hauptbereich, text="NaMi und easyVerein",
            style="Card.TLabelframe", padding=(12, 8)
        )
        aktionen.pack(fill="x", pady=(0, 6))
        self.laden = ttk.Button(
            aktionen, text="Mitglieder laden", command=self.starten, style="Accent.TButton"
        )
        self.laden.grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.einstellungen_fenster = tk.Toplevel(self)
        self.einstellungen_fenster.title("Einstellungen")
        fenstergroesse_an_bildschirm_anpassen(self.einstellungen_fenster, 700, 600, 480, 360)
        self.einstellungen_fenster.withdraw()
        self.einstellungen_fenster.transient(self)
        self.einstellungen_fenster.protocol("WM_DELETE_WINDOW", self.einstellungen_schliessen)
        self.einstellungen_fenster.bind("<Escape>", lambda _event: self.einstellungen_schliessen())
        einstellungen_fuss = ttk.Frame(self.einstellungen_fenster, padding=(12, 4, 12, 10))
        einstellungen_fuss.pack(side="bottom", fill="x")
        einstellungen_ansicht = ttk.Frame(self.einstellungen_fenster)
        einstellungen_ansicht.pack(fill="both", expand=True)
        einstellungen_ansicht.rowconfigure(0, weight=1)
        einstellungen_ansicht.columnconfigure(0, weight=1)
        self.einstellungen_canvas = tk.Canvas(
            einstellungen_ansicht, background="#F3F6FA", highlightthickness=0
        )
        einstellungen_scroll_y = ttk.Scrollbar(
            einstellungen_ansicht, orient="vertical", command=self.einstellungen_canvas.yview
        )
        einstellungen_scroll_x = ttk.Scrollbar(
            einstellungen_ansicht, orient="horizontal", command=self.einstellungen_canvas.xview
        )
        self.einstellungen_canvas.configure(
            yscrollcommand=einstellungen_scroll_y.set, xscrollcommand=einstellungen_scroll_x.set
        )
        self.einstellungen_canvas.grid(row=0, column=0, sticky="nsew")
        einstellungen_scroll_y.grid(row=0, column=1, sticky="ns")
        einstellungen_scroll_x.grid(row=1, column=0, sticky="ew")
        einstellungen_rahmen = ttk.Frame(self.einstellungen_canvas, padding=16)
        einstellungen_inhalt = self.einstellungen_canvas.create_window(
            (0, 0), window=einstellungen_rahmen, anchor="nw"
        )
        einstellungen_rahmen.bind("<Configure>", lambda _event: self.einstellungen_canvas.configure(
            scrollregion=self.einstellungen_canvas.bbox("all")
        ))
        self.einstellungen_canvas.bind("<Configure>", lambda event: self.einstellungen_canvas.itemconfigure(
            einstellungen_inhalt, width=max(event.width, einstellungen_rahmen.winfo_reqwidth())
        ))
        einstellungen_rahmen.columnconfigure(1, weight=1)
        ttk.Label(einstellungen_rahmen, text="NaMi-Zugang").grid(row=0, column=0, sticky="w")
        self.zugangsdaten_button = ttk.Button(
            einstellungen_rahmen, text="Zugangsdaten speichern / ersetzen",
            command=self.zugangsdaten_eingeben,
        )
        self.zugangsdaten_button.grid(row=0, column=1, sticky="ew", padx=(12, 0))
        self.zugangsdaten_status = tk.StringVar()
        self.zugangsdaten_status_label = ttk.Label(
            einstellungen_rahmen, textvariable=self.zugangsdaten_status, style="Status.Neutral.TLabel"
        )
        self.zugangsdaten_status_label.grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(4, 12)
        )
        try:
            nami_gespeichert = bool(zugangsdaten_laden())
        except Exception as fehler:
            nami_gespeichert = False
            self.zugangsdaten_status.set(f"Zugangsdatenstatus nicht verfügbar ({type(fehler).__name__}).")
            self.zugangsdaten_status_label.configure(style="Status.Error.TLabel")
        else:
            self.zugangsdaten_status.set(
                "Zugangsdaten gespeichert; Gültigkeit nicht geprüft." if nami_gespeichert
                else "Keine NaMi-Zugangsdaten gespeichert."
            )

        ttk.Label(einstellungen_rahmen, text="easyVerein-Zugang").grid(row=2, column=0, sticky="w")
        self.schluessel_button = ttk.Button(einstellungen_rahmen, text="API-Schlüssel speichern / ersetzen",
                                            command=self.schluessel_eingeben)
        self.schluessel_button.grid(row=2, column=1, sticky="ew", padx=(12, 0))
        self.abgleich_button = ttk.Button(aktionen, text="Mit easyVerein abgleichen",
                                          command=self.abgleichen, state="disabled",
                                          style="Accent.TButton")
        self.abgleich_button.grid(row=0, column=1, sticky="w")
        self.anlage_hinweis = tk.StringVar(value="Für die Anlage ein Mitglied auswählen.")
        aktionen.columnconfigure(1, weight=1)
        self.schluessel_status = tk.StringVar()
        self.schluessel_status_label = ttk.Label(
            einstellungen_rahmen, textvariable=self.schluessel_status, style="Status.Neutral.TLabel"
        )
        self.schluessel_status_label.grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(4, 12)
        )
        try:
            gespeichert = bool(schluessel_laden())
        except Exception as fehler:
            self.schluessel_status.set(f"Schlüsselstatus nicht verfügbar ({type(fehler).__name__}).")
            self.schluessel_status_label.configure(style="Status.Error.TLabel")
        else:
            self.schluessel_status.set("Schlüssel gespeichert; Gültigkeit nicht geprüft." if gespeichert
                                       else "Kein API-Schlüssel gespeichert.")

        ttk.Label(
            einstellungen_rahmen, text="Zugangsdaten werden jeweils sofort sicher gespeichert.",
            wraplength=480,
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(0, 12))
        ttk.Label(einstellungen_rahmen, text="Mitgliedsnummernfeld").grid(row=5, column=0, sticky="w")
        self.feldname_eingabe = tk.StringVar()
        self.feldname_feld = ttk.Entry(einstellungen_rahmen, textvariable=self.feldname_eingabe)
        self.feldname_feld.grid(row=5, column=1, sticky="ew", padx=(12, 0))
        ttk.Label(
            einstellungen_rahmen, text="NaMi-Stufen und Leiter → easyVerein-Gruppen (optional)"
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(16, 4))
        self.gruppen_button = ttk.Button(
            einstellungen_rahmen, text="Gruppen aus easyVerein laden", command=self.gruppen_abrufen
        )
        self.gruppen_button.grid(row=7, column=0, columnspan=2, sticky="w")
        self.gruppen_status = tk.StringVar()
        ttk.Label(einstellungen_rahmen, textvariable=self.gruppen_status, wraplength=480).grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(4, 8)
        )
        self.gruppen_auswahl = {}
        self.gruppen_optionen = {}
        for zeile, stufe in enumerate(GRUPPEN_ZUORDNUNGEN, start=9):
            ttk.Label(einstellungen_rahmen, text=stufe).grid(row=zeile, column=0, sticky="w")
            auswahl = ttk.Combobox(einstellungen_rahmen, state="readonly", width=36)
            auswahl.grid(row=zeile, column=1, sticky="ew", padx=(12, 0), pady=2)
            self.gruppen_auswahl[stufe] = auswahl
        ttk.Label(
            einstellungen_rahmen,
            text="Feldname und Zuordnungen werden erst mit dem Button unten gespeichert. "
                 "Die Zuordnungen dienen dem Vergleich; Altersstufen auch als Vorschlag bei der Anlage.",
            wraplength=480,
        ).grid(row=9 + len(GRUPPEN_ZUORDNUNGEN), column=0, columnspan=2, sticky="w", pady=(8, 8))
        self.einstellungen_speichern_button = ttk.Button(
            einstellungen_fuss, text="Feldname und Zuordnungen speichern",
            command=self.einstellungen_anwenden, style="Accent.TButton",
        )
        self.einstellungen_speichern_button.pack(side="right")
        ttk.Button(
            einstellungen_fuss, text="Schließen", command=self.einstellungen_schliessen,
        ).pack(side="right", padx=(0, 8))
        self._einstellungen_navigation_binden(einstellungen_rahmen)

        filterrahmen = ttk.LabelFrame(
            hauptbereich, text="Mitglieder filtern", style="Card.TLabelframe", padding=(12, 8)
        )
        filterrahmen.pack(fill="x", pady=(0, 6))
        self.filter = {}
        self._erweiterte_filter_sichtbar = False
        self.namensfilter = self._filterfeld_erstellen(filterrahmen, "Name", 0)
        self.bind("<Control-f>", self._namensfilter_fokussieren)
        self.bind("<Control-F>", self._namensfilter_fokussieren)
        self._filterfeld_erstellen(filterrahmen, "easyVerein-Status", 1)
        self.datenvergleich_filter = self._filterfeld_erstellen(filterrahmen, "Datenvergleich", 2)
        filterrahmen.columnconfigure(0, weight=2)
        filterrahmen.columnconfigure(1, weight=2)
        filterrahmen.columnconfigure(2, weight=2)
        self.weitere_filter_button = ttk.Button(
            filterrahmen, text="Weitere Filter anzeigen ▸",
            command=self._weitere_filter_umschalten,
        )
        self.weitere_filter_button.grid(row=1, column=3, padx=(4, 8), pady=(4, 0))
        ttk.Button(
            filterrahmen, text="Filter zurücksetzen", command=self.filter_zuruecksetzen
        ).grid(row=1, column=4, sticky="e", pady=(4, 0))
        self.erweiterte_filter = ttk.Frame(filterrahmen, style="CardBody.TFrame")
        for spalte, bezeichnung in enumerate(("Stufe", "Status", "Beitragsart")):
            self._filterfeld_erstellen(self.erweiterte_filter, bezeichnung, spalte)
            self.erweiterte_filter.columnconfigure(spalte, weight=1)
        self.erweiterte_filter.grid(
            row=2, column=0, columnspan=5, sticky="ew", pady=(8, 0)
        )
        self.erweiterte_filter.grid_remove()

        zusammenfassung = ttk.LabelFrame(
            hauptbereich, text="Abgleichübersicht", style="Card.TLabelframe", padding=(12, 8)
        )
        zusammenfassung.pack(fill="x", pady=(0, 6))
        self.vergleich_zusammenfassung = tk.StringVar(
            value="Aktive NaMi-Mitglieder, ohne Filter: noch kein erfolgreicher Abgleich."
        )
        ttk.Label(
            zusammenfassung, textvariable=self.vergleich_zusammenfassung,
            style="CardSubtitle.TLabel", wraplength=900,
        ).pack(anchor="w", pady=(0, 6))
        kennzahlen = ttk.Frame(zusammenfassung, style="CardBody.TFrame")
        kennzahlen.pack(fill="x")
        self.zusammenfassung_werte = {}
        kacheltexte = {
            EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN: (
                "Aktive Mitgliedschaft", "Ein aktiver Treffer zur Nummer."
            ),
            EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN: (
                "Keine aktive Mitgliedschaft", "Kein aktiver Treffer zur Nummer."
            ),
            EasyVereinStatus.MEHRERE_TREFFER: (
                "Mehrere Treffer", "Mehrere Treffer zur Nummer."
            ),
            EasyVereinStatus.STATUS_NICHT_FESTSTELLBAR: (
                "Status unklar", "Zuordnung oder Mitgliedschaft unklar."
            ),
            EasyVereinStatus.MITGLIEDSNUMMER_FEHLT: (
                "Nummer fehlt", "Keine NaMi-Nummer zum Abgleich."
            ),
            VergleichStatus.ABWEICHUNG: (
                "Datenvergleich: Abweichungen", "Mindestens ein Feld weicht ab."
            ),
        }
        for spalte, status in enumerate((*EASY_STATUS_KENNZAHLEN, VergleichStatus.ABWEICHUNG)):
            kennzahlen.columnconfigure(spalte, weight=1, uniform="kennzahlen")
            kachel = ttk.Frame(kennzahlen, style="Metric.TFrame", padding=(10, 5))
            kachel.grid(row=0, column=spalte, sticky="nsew", padx=(0, 6))
            kachel_kopf = ttk.Frame(kachel, style="Metric.TFrame")
            kachel_kopf.pack(fill="x")
            variable = tk.StringVar(value="—")
            wert_label = ttk.Label(
                kachel_kopf, textvariable=variable, style="MetricValue.TLabel"
            )
            wert_label.pack(side="right", anchor="n")
            titel_label = ttk.Label(
                kachel_kopf, text=kacheltexte[status][0],
                style="MetricLabel.TLabel", wraplength=90, justify="left",
            )
            titel_label.pack(side="left", anchor="w")
            beschreibung_label = ttk.Label(
                kachel, text=kacheltexte[status][1], style="MetricDescription.TLabel",
                wraplength=125, justify="left",
            )
            beschreibung_label.pack(anchor="w")

            def breite_anpassen(
                _, kopf=kachel_kopf, wert=wert_label, titel=titel_label,
                beschreibung=beschreibung_label,
            ):
                if kopf.winfo_width() <= 1 or wert.winfo_width() <= 1:
                    return
                titel_breite = max(1, kopf.winfo_width() - wert.winfo_width() - 4)
                text_breite = kopf.winfo_width()
                if int(titel["wraplength"]) != titel_breite:
                    titel.configure(wraplength=titel_breite)
                if int(beschreibung["wraplength"]) != text_breite:
                    beschreibung.configure(wraplength=text_breite)

            kachel_kopf.bind("<Configure>", breite_anpassen)
            wert_label.bind("<Configure>", breite_anpassen)
            self.zusammenfassung_werte[status] = variable
        inhalt = ttk.Panedwindow(hauptbereich, orient="horizontal")
        inhalt.pack(fill="both", expand=True, pady=(0, 10))
        listenbereich = ttk.Frame(inhalt, style="App.TFrame", padding=(0, 0, 8, 0))
        details_mindestbreite = 280
        details = ttk.LabelFrame(
            inhalt, text="Mitgliederdetails", style="Card.TLabelframe", padding=(12, 8), width=330
        )
        inhalt.add(listenbereich, weight=3)
        inhalt.add(details, weight=2)

        self.liste_meldung = tk.StringVar(value="Noch keine Mitglieder geladen.")
        listenkopf = ttk.Frame(listenbereich, style="App.TFrame")
        listenkopf.pack(fill="x", pady=(0, 2))
        ttk.Label(
            listenkopf, textvariable=self.liste_meldung, style="Subtitle.TLabel"
        ).pack(side="left", anchor="w", padx=(0, 8))
        self.listen_hinweis = ttk.Label(
            listenkopf, text="NaMi-Daten · Mitgliedschaft · Datenvergleich",
            style="Subtitle.TLabel", wraplength=900,
        )
        self.listen_hinweis.pack(side="left", anchor="w", fill="x", expand=True)
        listenkopf.bind(
            "<Configure>",
            lambda _event: self.listen_hinweis.configure(
                wraplength=max(1, self.listen_hinweis.winfo_width())
            ),
        )
        self.notebook = ttk.Notebook(listenbereich)
        self.notebook.pack(fill="both", expand=True)
        mitglieder_tab = ttk.Frame(self.notebook)
        nicht_zugeordnet_tab = ttk.Frame(self.notebook)
        self.notebook.add(mitglieder_tab, text="Mitglieder")
        self.notebook.add(nicht_zugeordnet_tab, text="Feldzuordnungen ohne Mitglied (0)")

        mitgliedsaktionen = ttk.Frame(mitglieder_tab, style="App.TFrame")
        mitgliedsaktionen.pack(fill="x")
        self.anlage_button = ttk.Button(
            mitgliedsaktionen, text="In easyVerein anlegen",
            command=self.anlage_oeffnen, state="disabled",
        )
        self.anlage_button.pack(side="left", padx=(0, 8))
        self.bearbeiten_button = ttk.Button(
            mitgliedsaktionen, text="Abweichungen bearbeiten",
            command=self.abweichungen_bearbeiten, state="disabled",
        )
        self.bearbeiten_button.pack(side="left")
        ttk.Button(
            mitgliedsaktionen, text="API-Daten", command=self.api_daten_oeffnen,
        ).pack(side="left", padx=(8, 0))

        tabellenrahmen = ttk.Frame(mitglieder_tab, style="App.TFrame")
        tabellenrahmen.pack(fill="both", expand=True)
        tabellenrahmen.rowconfigure(0, weight=1)
        tabellenrahmen.columnconfigure(0, weight=1)
        spalten = ("nummer", "vorname", "nachname", "geburt", "beitrag", "stufe",
                   "datenvergleich", "easyverein")
        self.spalten_titel = dict(zip(
            spalten,
            ("NaMi-Nr.", "NaMi-Vorname", "NaMi-Nachname", "NaMi-Geburtsdatum",
             "NaMi-Beitragsart", "NaMi-Stufe(n)", "Datenvergleich", "easyVerein-Status"),
        ))
        self.tabelle = ttk.Treeview(
            tabellenrahmen, columns=spalten, show="headings", selectmode="browse"
        )
        self.tabelle.bind("<Control-c>", self.zelle_kopieren)
        self.tabelle.bind("<Control-C>", self.zelle_kopieren)
        self.tabelle.bind("<<TreeviewSelect>>", self.auswahl_aktualisieren)
        self.tabelle.bind("<Button-3>", self.kontextmenue_zeigen)
        self.tabelle.bind("<Shift-F10>", self.kontextmenue_tastatur)
        self.tabelle.bind("<Menu>", self.kontextmenue_tastatur)
        schrift = tkfont.Font(root=self, font=self.style.lookup("Treeview.Heading", "font"))
        self._tabellen_mindestbreiten = {}
        self._tabellen_standardbreiten = {}
        for spalte, titel in self.spalten_titel.items():
            self.tabelle.heading(
                spalte, text=titel, command=lambda key=spalte: self.tabelle_sortieren(key)
            )
            mindestbreite = max(60, schrift.measure(titel) + 14)
            breite = max(mindestbreite, 200) if spalte == "easyverein" else mindestbreite
            self._tabellen_mindestbreiten[spalte] = mindestbreite
            self._tabellen_standardbreiten[spalte] = breite
            self.tabelle.column(spalte, width=breite, minwidth=mindestbreite, stretch=True)
        self.tabelle.grid(row=0, column=0, sticky="nsew")
        self.tabelle.bind("<Configure>", lambda _event: self._tabellenbreiten_einpassen())

        def tabellenlayout_initialisieren(_event):
            self.tabelle.unbind("<Map>")

            def listenbereich_einpassen():
                fehlende_breite = (
                    sum(self._tabellen_mindestbreiten.values()) + 16 - self.tabelle.winfo_width()
                )
                aktuelle_position = inhalt.sashpos(0)
                zielposition = min(
                    aktuelle_position + fehlende_breite,
                    inhalt.winfo_width() - details_mindestbreite,
                )
                if zielposition > aktuelle_position:
                    inhalt.sashpos(0, zielposition)

            self.after_idle(listenbereich_einpassen)

        self.tabelle.bind("<Map>", tabellenlayout_initialisieren)
        tabelle_y = ttk.Scrollbar(tabellenrahmen, orient="vertical", command=self.tabelle.yview)
        tabelle_x = ttk.Scrollbar(tabellenrahmen, orient="horizontal", command=self.tabelle.xview)
        self.tabelle.configure(yscrollcommand=tabelle_y.set, xscrollcommand=tabelle_x.set)
        tabelle_y.grid(row=0, column=1, sticky="ns")
        tabelle_x.grid(row=1, column=0, sticky="ew")
        self._tabellenfarben_setzen(self.tabelle)

        nicht_zugeordnet_tab.columnconfigure(0, weight=1)
        nicht_zugeordnet_tab.rowconfigure(2, weight=1)
        ttk.Label(
            nicht_zugeordnet_tab,
            text="Diese Feldwerte haben keine lesbare Mitgliedsreferenz und sind keine bestätigten Mitgliedschaften.",
            style="Subtitle.TLabel", wraplength=700,
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=8, pady=8)
        suchbereich = ttk.Frame(nicht_zugeordnet_tab)
        suchbereich.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 8))
        ttk.Label(suchbereich, text="ID oder DPSG-Nummer:").pack(side="left", padx=(0, 6))
        self.unzugeordnet_filter = tk.StringVar()
        self.unzugeordnet_suche = ttk.Entry(suchbereich, textvariable=self.unzugeordnet_filter)
        self.unzugeordnet_suche.pack(side="left", fill="x", expand=True)
        ttk.Button(
            suchbereich, text="Filter zurücksetzen", command=lambda: self.unzugeordnet_filter.set("")
        ).pack(side="left", padx=(6, 0))
        ttk.Button(
            suchbereich, text="API-Daten", command=self.api_feldzuordnung_oeffnen,
        ).pack(side="left", padx=(6, 0))
        self.unzugeordnet_tabelle = ttk.Treeview(
            nicht_zugeordnet_tab, columns=("id", "nummer"), show="headings", selectmode="browse"
        )
        self.unzugeordnet_tabelle.bind("<Control-c>", self.zelle_kopieren)
        self.unzugeordnet_tabelle.bind("<Control-C>", self.zelle_kopieren)
        self.unzugeordnet_tabelle.bind("<Button-3>", self.kontextmenue_zeigen)
        self.unzugeordnet_tabelle.bind("<Shift-F10>", self.kontextmenue_tastatur)
        self.unzugeordnet_tabelle.bind("<Menu>", self.kontextmenue_tastatur)
        self.unzugeordnet_spalten_titel = {
            "id": "Feldzuordnungs-ID", "nummer": "DPSG-Mitgliedsnummer"
        }
        for spalte, titel in self.unzugeordnet_spalten_titel.items():
            self.unzugeordnet_tabelle.heading(
                spalte, text=titel, command=lambda key=spalte: self.unzugeordnete_sortieren(key)
            )
        self.unzugeordnet_tabelle.column("id", width=170, minwidth=100)
        self.unzugeordnet_tabelle.column("nummer", width=220, minwidth=140)
        self.unzugeordnet_tabelle.grid(row=2, column=0, sticky="nsew", padx=(8, 0), pady=(0, 8))
        unzugeordnet_y = ttk.Scrollbar(
            nicht_zugeordnet_tab, orient="vertical", command=self.unzugeordnet_tabelle.yview
        )
        self.unzugeordnet_tabelle.configure(yscrollcommand=unzugeordnet_y.set)
        unzugeordnet_y.grid(row=2, column=1, sticky="ns", padx=(0, 8), pady=(0, 8))
        self._tabellenfarben_setzen(self.unzugeordnet_tabelle)
        self.unzugeordnet_filter.trace_add("write", self._unzugeordnete_anzeigen)
        self._unzugeordnete_anzeigen()

        detail_canvas = self.detail_canvas = tk.Canvas(
            details, background="#FFFFFF", highlightthickness=0
        )
        detail_scrollbar = ttk.Scrollbar(details, orient="vertical", command=detail_canvas.yview)
        detail_canvas.configure(yscrollcommand=detail_scrollbar.set)
        detail_canvas.pack(side="left", fill="both", expand=True)
        detail_scrollbar.pack(side="right", fill="y")
        detail_inhalt = ttk.Frame(detail_canvas, style="CardBody.TFrame", padding=(1, 1, 8, 1))
        detail_fenster = detail_canvas.create_window((0, 0), window=detail_inhalt, anchor="nw")
        detail_inhalt.bind(
            "<Configure>",
            lambda _event: detail_canvas.configure(scrollregion=detail_canvas.bbox("all")),
        )
        detail_canvas.bind(
            "<Configure>",
            lambda event: detail_canvas.itemconfigure(detail_fenster, width=event.width),
        )
        self.detail_werte = {}
        self.detail_leer = ttk.Label(
            detail_inhalt,
            text="Wählen Sie ein Mitglied aus der Liste aus, um NaMi-Daten und den "
                 "easyVerein-Abgleich zu sehen.",
            style="CardSubtitle.TLabel", wraplength=details_mindestbreite, justify="left",
        )
        self.detail_leer.pack(anchor="w", fill="x", pady=(8, 0))
        self.detail_nami = ttk.LabelFrame(
            detail_inhalt, text="NaMi-Daten (abgerufen)", style="Card.TLabelframe", padding=(10, 8)
        )
        nami_details = self.detail_nami
        nami_felder = (
            ("DPSG-Mitgliedsnummer", "nummer"),
            ("Vorname", "vorname"),
            ("Nachname", "nachname"),
            ("Geburtsdatum", "geburtsdatum"),
            ("Beitragsart", "beitragsart"),
            ("NaMi-Stufe", "stufe"),
            ("Aktive Stufen", "aktive_stufen"),
            ("Aktive Leitungstätigkeit", "leiter"),
            ("Mitgliedsstatus", "status"),
            ("Eintrittsdatum", "eintrittsdatum"),
            ("Straße und Hausnummer", "strasse"),
            ("Postleitzahl", "plz"),
            ("Ort", "ort"),
        )
        for zeile, (titel, key) in enumerate(nami_felder):
            self._detailfeld_hinzufuegen(nami_details, zeile, titel, key)
        self.detail_easy = ttk.LabelFrame(
            detail_inhalt, text="easyVerein (Mitgliedschaft)", style="Card.TLabelframe",
            padding=(10, 8),
        )
        easy_details = self.detail_easy
        easy_details.pack(fill="x", pady=(0, 8))
        ttk.Label(
            easy_details,
            text="Zuordnung anhand der DPSG-Mitgliedsnummer; der Vergleich ist nur lesend.",
            style="CardSubtitle.TLabel", wraplength=290, justify="left",
        ).pack(anchor="w", pady=(0, 6))
        easy_status_detail = ttk.Frame(easy_details, style="CardBody.TFrame")
        easy_status_detail.pack(fill="x")
        self._detailfeld_hinzufuegen(easy_status_detail, 0, "Abgleichstatus", "easyverein")
        ttk.Label(
            easy_details, textvariable=self.anlage_hinweis, style="CardSubtitle.TLabel",
            wraplength=260, justify="left",
        ).pack(anchor="w", fill="x", pady=(4, 0))
        self.detail_vergleich = ttk.LabelFrame(
            detail_inhalt, text="Datenvergleich (nur lesend)", style="Card.TLabelframe",
            padding=(10, 8),
        )
        self.vergleich_detail_status = tk.StringVar()
        self.vergleich_status_label = ttk.Label(
            self.detail_vergleich, textvariable=self.vergleich_detail_status,
            style="FieldLabel.TLabel", wraplength=260, justify="left",
        )
        self.vergleich_status_label.pack(anchor="w", fill="x")
        self.gleiche_daten_ausblenden = tk.BooleanVar(value=True)
        self.gleiche_daten_check = ttk.Checkbutton(
            self.detail_vergleich, text="Gleiche Daten ausblenden",
            variable=self.gleiche_daten_ausblenden, command=self.auswahl_aktualisieren,
            style="Card.TCheckbutton",
        )
        self.gleiche_daten_check.pack(anchor="w", pady=(4, 0))
        self.vergleich_detail_felder = ttk.Frame(self.detail_vergleich, style="CardBody.TFrame")
        self.vergleich_detail_felder.pack(fill="x")
        self.vergleich_detail_felder.bind("<Configure>", self._vergleich_breite_anpassen)
        self.vergleich_felder = ()
        self._details_leeren()

        fuss = ttk.Frame(hauptbereich, style="App.TFrame")
        fuss.pack(side="bottom", fill="x", before=inhalt)
        self.meldung = tk.StringVar(value=(
            "NaMi-Zugangsdaten gespeichert. Laden Sie die Mitglieder."
            if nami_gespeichert
            else "Bitte NaMi-Zugangsdaten in den Einstellungen speichern und Mitglieder laden."
        ))
        self.meldung_label = ttk.Label(fuss, textvariable=self.meldung, style="Status.Neutral.TLabel")
        self.meldung_label.pack(side="left", anchor="w", fill="x", expand=True)
        self.progressbar = ttk.Progressbar(fuss, mode="indeterminate", length=180)
        self.progressbar.pack(side="right", padx=(12, 0))
        self.progressbar.stop()
        self.protocol("WM_DELETE_WINDOW", self.schliessen)
        (self.laden if nami_gespeichert else self.einstellungen_button).focus_set()
        self.after(100, self.ergebnis_pruefen)
        self.after(100, self.easy_ergebnis_pruefen)

    def einstellungen_oeffnen(self):
        if self.einstellungen_fenster.state() != "withdrawn":
            self.einstellungen_fenster.lift()
            return
        self.feldname_eingabe.set(self.einstellungen.feldname)
        self._gruppen_anzeigen([], self.einstellungen.gruppen, geladen=False)
        self.gruppen_status.set(
            "Zum Zuordnen zuerst die verfügbaren Gruppen aus easyVerein laden."
        )
        self.einstellungen_fenster.deiconify()
        self.einstellungen_fenster.lift()
        self.feldname_feld.focus_set()

    def _einstellungen_navigation_binden(self, widget):
        widget.bind("<MouseWheel>", self._einstellungen_scrollen, add="+")
        if widget.winfo_class() in ("TButton", "TEntry", "TCombobox"):
            widget.bind("<FocusIn>", self._einstellungen_fokus_sichtbar, add="+")
        for kind in widget.winfo_children():
            self._einstellungen_navigation_binden(kind)

    def _einstellungen_scrollen(self, event):
        self.einstellungen_canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def _einstellungen_fokus_sichtbar(self, event):
        widget_im_canvas_sichtbar(self.einstellungen_canvas, event.widget)

    def _gruppen_anzeigen(self, gruppen, zuordnungen, *, geladen):
        verfuegbar = {gruppe.id: gruppe for gruppe in gruppen}
        alle = dict(verfuegbar)
        alle.update({gruppe.id: gruppe for gruppe in zuordnungen.values()
                     if gruppe.id not in alle})
        optionen = {"Keine Zuordnung": None}
        for gruppe in sorted(alle.values(), key=lambda g: (g.name.casefold(), g.id)):
            suffix = " – nicht verfügbar" if geladen and gruppe.id not in verfuegbar else ""
            optionen[f"{gruppe.name} (ID {gruppe.id}){suffix}"] = gruppe
        self.gruppen_optionen = optionen
        for stufe, auswahl in self.gruppen_auswahl.items():
            auswahl["values"] = list(optionen)
            id_ = zuordnungen[stufe].id if stufe in zuordnungen else None
            auswahl.set(next(
                name for name, gruppe in optionen.items()
                if (gruppe.id if gruppe else None) == id_
            ))

    def _ausgewaehlte_gruppen(self) -> dict[str, Gruppe]:
        ausgewaehlt = {}
        for stufe, auswahl in self.gruppen_auswahl.items():
            gruppe = self.gruppen_optionen[auswahl.get()]
            if gruppe is not None:
                ausgewaehlt[stufe] = gruppe
        return ausgewaehlt

    def einstellungen_schliessen(self):
        if self.laeuft:
            messagebox.showinfo(
                "Bitte warten", "Der laufende Abruf wird noch abgeschlossen.",
                parent=self.einstellungen_fenster,
            )
            return False
        geaendert = (
            self.feldname_eingabe.get() != self.einstellungen.feldname
            or self._ausgewaehlte_gruppen() != self.einstellungen.gruppen
        )
        if geaendert:
            entscheidung = UngespeicherteEinstellungenDialog(
                self.einstellungen_fenster, title="Ungespeicherte Einstellungen"
            ).result
            if entscheidung is None:
                return False
            if entscheidung:
                return self.einstellungen_anwenden()
        self.einstellungen_fenster.withdraw()
        return True

    def einstellungen_anwenden(self):
        feldname = self.feldname_eingabe.get().strip()
        if not feldname:
            messagebox.showwarning(
                "Einstellungen", "Der Name des Mitgliedsnummernfelds darf nicht leer sein.",
                parent=self.einstellungen_fenster,
            )
            return False
        neue = Einstellungen(feldname, self._ausgewaehlte_gruppen())
        try:
            einstellungen_speichern(neue)
        except (OSError, ValueError) as fehler:
            messagebox.showerror(
                "Einstellungen", f"Die Einstellungen konnten nicht gespeichert werden ({type(fehler).__name__}).",
                parent=self.einstellungen_fenster,
            )
            return False
        feld_geaendert = neue.feldname != self.einstellungen.feldname
        gruppen_geaendert = neue.gruppen != self.einstellungen.gruppen
        self.einstellungen = neue
        if feld_geaendert or gruppen_geaendert:
            self.api_daten.lesedaten_leeren("easyVerein")
            self.easy_status = {}
            self.datenvergleiche = {}
            self.easy_unzugeordnet = ()
            self.easy_abgeglichen = False
            self._unzugeordnete_anzeigen()
            self.zusammenfassung_aktualisieren()
            self.anzeigen()
        self.meldung.set("Einstellungen gespeichert." + (
            " Bitte den easyVerein-Abgleich erneut ausführen."
            if feld_geaendert or gruppen_geaendert else ""
        ))
        self.meldung_label.configure(style="Status.Neutral.TLabel")
        self.einstellungen_fenster.withdraw()
        return True

    def _einstellungen_bedienbar(self, bedienbar):
        zustand = "normal" if bedienbar else "disabled"
        for button in (self.einstellungen_button, self.zugangsdaten_button, self.schluessel_button,
                       self.gruppen_button, self.einstellungen_speichern_button):
            button.configure(state=zustand)

    def gruppen_abrufen(self):
        try:
            schluessel = schluessel_laden()
        except Exception as fehler:
            messagebox.showerror(
                "easyVerein", f"Der gespeicherte Schlüssel konnte nicht gelesen werden ({type(fehler).__name__}).",
                parent=self.einstellungen_fenster,
            )
            return
        if not schluessel:
            messagebox.showwarning(
                "easyVerein", "Bitte zuerst einen API-Schlüssel speichern.",
                parent=self.einstellungen_fenster,
            )
            return
        self.laeuft = True
        self.laden.configure(state="disabled")
        self.abgleich_button.configure(state="disabled")
        self._einstellungen_bedienbar(False)
        self.gruppen_status.set("easyVerein-Gruppen werden geladen …")
        threading.Thread(target=self.gruppen_im_hintergrund, args=(schluessel,), daemon=True).start()
        self.after(100, self.gruppen_ergebnis_pruefen)

    def gruppen_im_hintergrund(self, schluessel):
        try:
            self.gruppen_ergebnisse.put((gruppen_laden(schluessel), None))
        except EasyVereinFehler as fehler:
            self.gruppen_ergebnisse.put((None, str(fehler)))
        except HTTPError as fehler:
            status = fehler.response.status_code if fehler.response is not None else "unbekannt"
            self.gruppen_ergebnisse.put((None, f"easyVerein-HTTP-Fehler: {status}."))
        except Exception as fehler:
            self.gruppen_ergebnisse.put((None, f"Gruppenabruf fehlgeschlagen ({type(fehler).__name__})."))

    def gruppen_ergebnis_pruefen(self):
        try:
            gruppen, fehler = self.gruppen_ergebnisse.get_nowait()
        except queue.Empty:
            self.after(100, self.gruppen_ergebnis_pruefen)
            return
        self.laeuft = False
        self.laden.configure(state="normal")
        self.abgleich_button.configure(state="normal" if self.mitglieder else "disabled")
        self._einstellungen_bedienbar(True)
        if fehler:
            self.gruppen_status.set("Gruppen konnten nicht geladen werden; bisherige Zuordnungen bleiben erhalten.")
            messagebox.showerror("easyVerein", fehler, parent=self.einstellungen_fenster)
            return
        self._gruppen_anzeigen(gruppen, self._ausgewaehlte_gruppen(), geladen=True)
        self.gruppen_status.set(
            f"{len(gruppen)} Gruppen geladen. Nicht verfügbare Zuordnungen bitte prüfen."
        )

    def _filterfeld_erstellen(self, rahmen, bezeichnung, spalte):
        sichtbare_namen = {
            "Name": "NaMi-Name",
            "Stufe": "NaMi-Stufe(n)",
            "Status": "NaMi-Status",
            "Beitragsart": "NaMi-Beitragsart",
        }
        ttk.Label(
            rahmen, text=sichtbare_namen.get(bezeichnung, bezeichnung),
            style="FieldLabel.TLabel",
        ).grid(
            row=0, column=spalte, padx=(0, 10), sticky="w"
        )
        variable = tk.StringVar()
        self.filter[bezeichnung] = variable
        if bezeichnung == "Name":
            feld = ttk.Entry(rahmen, textvariable=variable, width=18)
        else:
            feld = ttk.Combobox(rahmen, textvariable=variable, state="readonly")
            if bezeichnung in ("Stufe", "Status", "Beitragsart"):
                setattr(self, f"auswahl_{bezeichnung}", feld)
            if bezeichnung == "easyVerein-Status":
                feld.configure(width=30)
                feld["values"] = ("Alle", *(status.value for status in EasyVereinStatus
                                            if status != EasyVereinStatus.NICHT_ABGEGLICHEN_INAKTIV))
            elif bezeichnung == "Datenvergleich":
                feld.configure(width=25)
                feld["values"] = ("Alle", *(status.value for status in VergleichStatus))
            else:
                feld["values"] = ("Alle",)
            variable.set("Alle")
        feld.grid(row=1, column=spalte, padx=(0, 10), pady=(4, 0), sticky="ew")
        variable.trace_add("write", self.anzeigen)
        if bezeichnung in ("Stufe", "Status", "Beitragsart"):
            variable.trace_add("write", self._filterstatus_aktualisieren)
        return feld

    def _namensfilter_fokussieren(self, _event=None):
        if self.notebook.index(self.notebook.select()) == 1:
            self.unzugeordnet_suche.focus_set()
        else:
            self.namensfilter.focus_set()
        return "break"

    def _filterstatus_aktualisieren(self, *_):
        aktive_filter = sum(
            bool(self.filter[name].get()) and self.filter[name].get() != "Alle"
            for name in ("Stufe", "Status", "Beitragsart")
        )
        text = "Weitere Filter"
        if aktive_filter:
            text += f" ({aktive_filter} aktiv)"
        text += " ausblenden ▾" if self._erweiterte_filter_sichtbar else " anzeigen ▸"
        self.weitere_filter_button.configure(text=text)

    def _weitere_filter_umschalten(self):
        self._erweiterte_filter_sichtbar = not self._erweiterte_filter_sichtbar
        if self._erweiterte_filter_sichtbar:
            self.erweiterte_filter.grid()
        else:
            self.erweiterte_filter.grid_remove()
        self._filterstatus_aktualisieren()

    def _design_einrichten(self):
        self.configure(background="#F3F6FA")
        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self.style.configure("App.TFrame", background="#F3F6FA")
        self.style.configure("TFrame", background="#F3F6FA")
        self.style.configure("TLabel", background="#F3F6FA", foreground="#1F2937",
                             font=("Segoe UI", 9))
        self.style.configure("Title.TLabel", background="#F3F6FA", foreground="#172B4D",
                             font=("Segoe UI", 20, "bold"))
        self.style.configure("Subtitle.TLabel", background="#F3F6FA", foreground="#596579",
                             font=("Segoe UI", 9))
        self.style.configure("CardSubtitle.TLabel", background="#FFFFFF", foreground="#596579",
                             font=("Segoe UI", 9))
        self.style.configure("Dialog.TLabel", background="#FFFFFF", foreground="#172B4D",
                             font=("Segoe UI", 9))
        self.style.configure("DialogHint.TLabel", background="#FFFFFF", foreground="#596579",
                             font=("Segoe UI", 9))
        self.style.configure("DialogError.TLabel", background="#FFFFFF", foreground="#B42318",
                             font=("Segoe UI", 9))
        self.style.configure("FieldLabel.TLabel", background="#FFFFFF", foreground="#596579",
                             font=("Segoe UI", 8, "bold"))
        self.style.configure("DetailValue.TLabel", background="#FFFFFF", foreground="#172B4D",
                             font=("Segoe UI", 10))
        self.style.configure("Card.TLabelframe", background="#FFFFFF", bordercolor="#D8E0EA",
                             relief="solid", borderwidth=1)
        self.style.configure("Card.TLabelframe.Label", background="#FFFFFF", foreground="#172B4D",
                             font=("Segoe UI", 10, "bold"))
        self.style.configure("CardBody.TFrame", background="#FFFFFF")
        self.style.configure(
            "TButton", padding=(10, 6), font=("Segoe UI", 9),
            focuscolor="#1769AA", focusthickness=2,
        )
        self.style.configure("Accent.TButton", background="#1769AA", foreground="#FFFFFF",
                             padding=(11, 6), font=("Segoe UI", 9, "bold"))
        self.style.map("Accent.TButton",
                       background=[("disabled", "#D5DCE5"), ("active", "#0F5288")],
                       foreground=[("disabled", "#7B8794"), ("!disabled", "#FFFFFF")])
        self.style.configure(
            "TEntry", padding=5, bordercolor="#98A2B3",
            lightcolor="#98A2B3", darkcolor="#98A2B3",
        )
        self.style.map(
            "TEntry",
            bordercolor=[("focus", "#1769AA")],
            lightcolor=[("focus", "#1769AA")],
            darkcolor=[("focus", "#1769AA")],
        )
        self.style.configure("Error.TEntry", padding=5, bordercolor="#B42318",
                             lightcolor="#B42318", darkcolor="#B42318")
        self.style.configure("Card.TCheckbutton", background="#FFFFFF", foreground="#172B4D")
        self.style.map("Card.TCheckbutton", background=[("active", "#FFFFFF")])
        self.style.configure(
            "TCombobox", padding=4, bordercolor="#98A2B3",
            lightcolor="#98A2B3", darkcolor="#98A2B3",
        )
        self.style.map(
            "TCombobox",
            bordercolor=[("focus", "#1769AA")],
            lightcolor=[("focus", "#1769AA")],
            darkcolor=[("focus", "#1769AA")],
        )
        self.style.configure("TNotebook", background="#F3F6FA", borderwidth=0)
        self.style.configure("TNotebook.Tab", padding=(12, 7), font=("Segoe UI", 9, "bold"))
        self.style.map(
            "TNotebook.Tab",
            padding=[("selected", (14, 9)), ("!selected", (12, 7))],
            font=[("selected", ("Segoe UI", 10, "bold"))],
            background=[("selected", "#FFFFFF"), ("!selected", "#E7EDF5")],
            foreground=[("selected", "#172B4D"), ("!selected", "#596579")],
        )
        self.style.configure("Metric.TFrame", background="#EEF3F8")
        self.style.configure("MetricLabel.TLabel", background="#EEF3F8", foreground="#596579",
                             font=("Segoe UI", 8, "bold"))
        self.style.configure("MetricValue.TLabel", background="#EEF3F8", foreground="#172B4D",
                             font=("Segoe UI", 13, "bold"))
        self.style.configure("MetricDescription.TLabel", background="#EEF3F8", foreground="#596579",
                             font=("Segoe UI", 8))
        self.style.configure("Status.Neutral.TLabel", background="#F3F6FA", foreground="#596579")
        self.style.configure("Status.Pending.TLabel", background="#F3F6FA", foreground="#8A4B0F")
        self.style.configure("Status.Success.TLabel", background="#F3F6FA", foreground="#067647")
        self.style.configure("Status.Error.TLabel", background="#F3F6FA", foreground="#B42318")
        self.style.configure("Stufe.Abweichung.TLabel", background="#FFFFFF", foreground="#B42318")
        self.style.configure("Stufe.Gleich.TLabel", background="#FFFFFF", foreground="#067647")
        self.style.configure("Stufe.Unklar.TLabel", background="#FFFFFF", foreground="#8A4B0F")
        self.style.configure("Treeview", rowheight=28, background="#FFFFFF",
                             fieldbackground="#FFFFFF", foreground="#1F2937",
                             font=("Segoe UI", 9))
        self.style.configure("Treeview.Heading", background="#E7EDF5", foreground="#344054",
                             font=("Segoe UI", 9, "bold"), padding=(7, 7))
        self.style.map("Treeview", background=[("selected", "#1769AA")],
                       foreground=[("selected", "#FFFFFF")])
        self.style.map("Treeview.Heading", background=[("active", "#D6E5F3")])
        self.style.configure("Horizontal.TProgressbar", troughcolor="#E7EDF5",
                             background="#1769AA")

    @staticmethod
    def _tabellenfarben_setzen(tabelle):
        tabelle.tag_configure(
            "datenvergleich_gleich", foreground="#067647"
        )
        tabelle.tag_configure("datenvergleich_abweichung", foreground="#B42318")
        tabelle.tag_configure("datenvergleich_unvollstaendig", foreground="#8A4B0F")
        for status in EASY_STATUS_ABWEICHUNGEN:
            farbe = ("#B42318" if status in (
                EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN,
                EasyVereinStatus.MITGLIEDSNUMMER_FEHLT,
            ) else "#8A4B0F")
            tabelle.tag_configure(status.value, foreground=farbe)
        tabelle.tag_configure(EasyVereinStatus.NOCH_NICHT_GEPRUEFT.value, foreground="#667085")
        tabelle.tag_configure(EasyVereinStatus.NICHT_ABGEGLICHEN_INAKTIV.value, foreground="#667085")

    def _tabellenbreiten_einpassen(self):
        verfuegbar = max(1, self.tabelle.winfo_width() - 16)
        if verfuegbar <= 1:
            return
        mindestgesamt = sum(self._tabellen_mindestbreiten.values())
        standardgesamt = sum(self._tabellen_standardbreiten.values())
        if verfuegbar >= standardgesamt:
            breite = dict(self._tabellen_standardbreiten)
        elif verfuegbar >= mindestgesamt:
            breite = dict(self._tabellen_mindestbreiten)
            rest = verfuegbar - mindestgesamt
            zusaetzlich = {
                spalte: self._tabellen_standardbreiten[spalte]
                - self._tabellen_mindestbreiten[spalte]
                for spalte in self.spalten_titel
            }
            insgesamt_zusaetzlich = sum(zusaetzlich.values())
            for spalte, zuwachs in zusaetzlich.items():
                anteil = rest * zuwachs / insgesamt_zusaetzlich if insgesamt_zusaetzlich else 0
                breite[spalte] += round(anteil)
        else:
            breite = dict(self._tabellen_mindestbreiten)

        for spalte, spaltenbreite in breite.items():
            self.tabelle.column(spalte, width=spaltenbreite)

    def _details_leeren(self):
        self.anlage_button.configure(state="disabled")
        self.bearbeiten_button.configure(state="disabled")
        self.anlage_hinweis.set("Für die Anlage ein Mitglied auswählen.")
        for variable in self.detail_werte.values():
            variable.set("—")
        if hasattr(self, "detail_nami"):
            self.detail_nami.pack_forget()
            self.detail_easy.pack_forget()
            self.detail_vergleich.pack_forget()
            self.vergleich_felder = ()
            self.vergleich_detail_status.set("")
            for widget in self.vergleich_detail_felder.winfo_children():
                widget.destroy()
            self.detail_leer.pack(anchor="w", fill="x", pady=(8, 0))

    def _detailfeld_hinzufuegen(self, rahmen, zeile, titel, key):
        ttk.Label(rahmen, text=titel, style="FieldLabel.TLabel").grid(
            row=zeile * 2, column=0, sticky="w", pady=(5 if zeile else 0, 0)
        )
        variable = tk.StringVar(value="—")
        ttk.Label(
            rahmen, textvariable=variable, style="DetailValue.TLabel",
            wraplength=260, justify="left",
        ).grid(row=zeile * 2 + 1, column=0, sticky="w", pady=(0, 3))
        self.detail_werte[key] = variable

    def _easy_status_fuer(self, mitglied):
        if mitglied.status.casefold() != "aktiv":
            return EasyVereinStatus.NICHT_ABGEGLICHEN_INAKTIV.value
        if not mitglied.nummer:
            return EasyVereinStatus.MITGLIEDSNUMMER_FEHLT.value
        if not self.easy_abgeglichen:
            return EasyVereinStatus.NOCH_NICHT_GEPRUEFT.value
        return self.easy_status.get(
            mitglied.nummer, EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
        )

    def _details_aktualisieren(self, mitglied):
        self.detail_leer.pack_forget()
        self.detail_easy.pack(fill="x", pady=(0, 8))
        self.detail_vergleich.pack(fill="x", pady=(0, 8))
        self.detail_nami.pack(fill="x", pady=(0, 8))
        datum = lambda wert: wert.strftime("%d.%m.%Y") if wert else "—"
        werte = {
            "nummer": mitglied.nummer,
            "vorname": mitglied.vorname,
            "nachname": mitglied.nachname,
            "geburtsdatum": datum(mitglied.geburtsdatum),
            "beitragsart": mitglied.beitragsart,
            "stufe": mitglied.stufe,
            "aktive_stufen": ", ".join(mitglied.aktive_stufen),
            "leiter": "Ja" if mitglied.leiter else "Nein",
            "status": mitglied.status,
            "eintrittsdatum": datum(mitglied.eintrittsdatum),
            "strasse": mitglied.strasse,
            "plz": mitglied.plz,
            "ort": mitglied.ort,
            "easyverein": self._easy_status_fuer(mitglied),
        }
        for key, variable in self.detail_werte.items():
            variable.set(werte[key] or "—")
        self._vergleich_details_anzeigen(mitglied)
        hinweis = self._anlage_hinderungsgrund(mitglied)
        self.anlage_button.configure(state="disabled" if hinweis else "normal")
        self.anlage_hinweis.set(hinweis or "Eine erneute Dublettenprüfung erfolgt vor der Anlage.")
        vergleich = self.datenvergleiche.get(mitglied.nummer)
        self.bearbeiten_button.configure(
            state="normal" if not self.laeuft and self.easy_abgeglichen
            and self._easy_status_fuer(mitglied) == EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN
            and vergleich is not None and vergleich.hat_abweichungen else "disabled"
        )

    def _vergleich_breite_anpassen(self, event=None):
        breite = max(60, (event.width if event else self.vergleich_detail_felder.winfo_width()) - 4)
        self.vergleich_status_label.configure(wraplength=breite)
        for widget in self.vergleich_detail_felder.winfo_children():
            labels = widget.winfo_children() if isinstance(widget, ttk.Frame) else (widget,)
            for label in labels:
                label.configure(wraplength=breite)

    def _vergleich_status_fuer(self, mitglied):
        vergleich = self.datenvergleiche.get(mitglied.nummer)
        if not self.easy_abgeglichen or mitglied.status.casefold() != "aktiv" or vergleich is None:
            return VergleichStatus.NICHT_VERGLICHEN.value
        return vergleich.status

    def _vergleich_details_anzeigen(self, mitglied):
        for widget in self.vergleich_detail_felder.winfo_children():
            widget.destroy()
        status = self._vergleich_status_fuer(mitglied)
        self.vergleich_detail_status.set(status)
        vergleich = self.datenvergleiche.get(mitglied.nummer)
        if status == VergleichStatus.NICHT_VERGLICHEN or vergleich is None:
            self.vergleich_felder = ()
            if mitglied.status.casefold() != "aktiv":
                hinweis = "Inaktive NaMi-Mitglieder werden nicht verglichen."
            elif not mitglied.nummer:
                hinweis = "Die NaMi-Mitgliedsnummer fehlt; eine Zuordnung ist nicht möglich."
            elif not self.easy_abgeglichen:
                hinweis = "Bitte den easyVerein-Abgleich starten."
            else:
                hinweis = (
                    "Ein Datenvergleich ist nur bei einer eindeutigen aktiven "
                    "easyVerein-Mitgliedschaft möglich."
                )
            ttk.Label(
                self.vergleich_detail_felder, text=hinweis,
                style="CardSubtitle.TLabel", wraplength=260, justify="left",
            ).pack(anchor="w", pady=(4, 0))
            self._vergleich_breite_anpassen()
            return
        self.vergleich_felder = tuple(
            feld for feld in vergleich.felder
            if not self.gleiche_daten_ausblenden.get() or feld.ergebnis != "Gleich"
        )
        if vergleich.grund:
            ttk.Label(
                self.vergleich_detail_felder, text=vergleich.grund,
                style="CardSubtitle.TLabel", wraplength=260, justify="left",
            ).pack(anchor="w", pady=(4, 0))
        if not self.vergleich_felder and vergleich.felder and not vergleich.grund:
            ttk.Label(
                self.vergleich_detail_felder, text="Alle verglichenen Felder stimmen überein.",
                style="CardSubtitle.TLabel", wraplength=260, justify="left",
            ).pack(anchor="w", pady=(4, 0))
        for feld in self.vergleich_felder:
            rahmen = ttk.Frame(self.vergleich_detail_felder, style="CardBody.TFrame", padding=(0, 8, 0, 0))
            rahmen.pack(fill="x")
            ttk.Label(rahmen, text=f"{feld.titel}: {feld.ergebnis}",
                      style="FieldLabel.TLabel", wraplength=260, justify="left").pack(anchor="w")
            for text in (f"NaMi: {feld.nami}", f"easyVerein: {feld.easyverein}", feld.grund):
                if text:
                    ttk.Label(rahmen, text=text, style="DetailValue.TLabel",
                              wraplength=260, justify="left").pack(anchor="w", fill="x")
        self._vergleich_breite_anpassen()

    def _anlage_hinderungsgrund(self, mitglied):
        if self.laeuft:
            return "Bitte den laufenden Vorgang abwarten."
        if mitglied.status.casefold() != "aktiv":
            return "Nur aktive NaMi-Mitglieder können angelegt werden."
        if not all(wert.strip() for wert in (mitglied.nummer, mitglied.vorname, mitglied.nachname)):
            return "Für die Dublettenprüfung müssen NaMi-Nummer, Vor- und Nachname vorliegen."
        if mitglied.nummer_mehrfach or sum(m.nummer == mitglied.nummer for m in self.mitglieder) != 1:
            return "Die NaMi-Mitgliedsnummer ist mehrfach vorhanden."
        if mitglied.nummer in self.anlage_gesperrt:
            return "Ein Schreibversuch wurde bereits ausgeführt; bitte easyVerein prüfen."
        if not self.easy_abgeglichen:
            return "Vor der Anlage bitte mit easyVerein abgleichen."
        if self._easy_status_fuer(mitglied) != EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN:
            return "Der Abgleich zeigt einen vorhandenen oder ungeklärten Eintrag."
        return ""

    def _anlage_moeglich(self, mitglied):
        return not self._anlage_hinderungsgrund(mitglied)

    def api_verlauf_oeffnen(self):
        ApiDatenDialog(self, self.api_daten)

    def api_daten_oeffnen(self):
        auswahl = self.tabelle.selection()
        mitglied = self.tabellen_mitglieder.get(auswahl[0]) if auswahl else None
        if mitglied is None or type(mitglied.id) is not int:
            messagebox.showwarning("API-Daten", "Bitte zuerst ein Mitglied auswählen.")
            return
        ApiDatenDialog(
            self, self.api_daten, mitglied.id,
            f"API-Daten: {mitglied.vorname} {mitglied.nachname} ({mitglied.nummer})",
        )

    def api_feldzuordnung_oeffnen(self):
        auswahl = self.unzugeordnet_tabelle.selection()
        id_ = self.unzugeordnet_tabelle.set(auswahl[0], "id") if auswahl else None
        feld = next((feld for feld in self.easy_unzugeordnet if str(feld.id) == id_), None)
        if feld is None:
            messagebox.showwarning("API-Daten", "Bitte zuerst eine Feldzuordnung auswählen.")
            return
        ApiDatenDialog(
            self, self.api_daten, titel=f"API-Daten: Feldzuordnung {feld.id}",
            feldzuordnung_id=feld.id,
        )

    def _api_beobachter(self, mitglied, *schutzwerte):
        return partial(
            self.api_daten.schreiben, mitglied.id,
            f"{mitglied.vorname} {mitglied.nachname} ({mitglied.nummer})",
            schutzwerte=schutzwerte,
        )

    def abweichungen_bearbeiten(self):
        auswahl = self.tabelle.selection()
        mitglied = self.tabellen_mitglieder.get(auswahl[0]) if auswahl else None
        vergleich = self.datenvergleiche.get(mitglied.nummer) if mitglied else None
        if (self.laeuft or mitglied is None or not self.easy_abgeglichen
                or self._easy_status_fuer(mitglied) != EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN
                or vergleich is None or not vergleich.hat_abweichungen):
            messagebox.showwarning(
                "Abweichungen bearbeiten",
                "Bitte ein eindeutig zugeordnetes aktives Mitglied mit Abweichungen auswählen.",
            )
            return
        try:
            zugang = zugangsdaten_laden()
            schluessel = schluessel_laden()
        except Exception as fehler:
            messagebox.showerror(
                "Zugangsdaten", f"Die Zugangsdaten konnten nicht gelesen werden ({type(fehler).__name__}).",
            )
            return
        if not zugang or not schluessel:
            messagebox.showwarning("Zugangsdaten", "Bitte beide Zugangsdaten in den Einstellungen speichern.")
            return
        self.laeuft = True
        self.laden.configure(state="disabled")
        self.abgleich_button.configure(state="disabled")
        self.anlage_button.configure(state="disabled")
        self.bearbeiten_button.configure(state="disabled")
        self._einstellungen_bedienbar(False)
        try:
            dialog = AbweichungenBearbeitenDialog(
                self, mitglied.nummer, zugang, schluessel, self.einstellungen,
                beobachter=self._api_beobachter(mitglied, zugang[1], schluessel),
            )
        finally:
            self.laeuft = False
            self.laden.configure(state="normal")
            self.abgleich_button.configure(state="normal" if self.mitglieder else "disabled")
            self._einstellungen_bedienbar(True)
        if dialog.result is None:
            self.auswahl_aktualisieren()
            return
        _schreibversuch, erfolgreich = dialog.result
        self.api_daten.lesedaten_leeren("NaMi")
        self.api_daten.lesedaten_leeren("easyVerein")
        if erfolgreich:
            messagebox.showinfo(
                "Abweichungen bearbeiten",
                "Die ausgewählten Änderungen wurden nach erneutem Lesen bestätigt. "
                "Mitglieder und Vergleich werden neu geladen.",
            )
        else:
            messagebox.showwarning(
                "Änderung unvollständig",
                "Der Schreibvorgang war unvollständig oder sein Ergebnis ist unklar. "
                "Mitglieder und Vergleich werden neu geladen; bitte das Ergebnis prüfen.",
            )
        self.mitglieder = []
        self.nami_geladen = False
        self.easy_abgeglichen = False
        self.easy_status = {}
        self.datenvergleiche = {}
        self.easy_unzugeordnet = ()
        self._unzugeordnete_anzeigen()
        self._details_leeren()
        self.zusammenfassung_aktualisieren()
        self.anzeigen()
        self.starten(nach_aenderung=True)

    def anlage_oeffnen(self):
        auswahl = self.tabelle.selection()
        mitglied = self.tabellen_mitglieder.get(auswahl[0]) if auswahl else None
        if mitglied is None or not self._anlage_moeglich(mitglied):
            messagebox.showwarning(
                "Mitglied anlegen",
                "Die Anlage erfordert ein aktives NaMi-Mitglied mit eindeutiger Nummer und "
                "einen erfolgreichen Abgleich ohne aktive easyVerein-Mitgliedschaft.",
            )
            return
        try:
            schluessel = schluessel_laden()
        except Exception as fehler:
            messagebox.showerror("easyVerein", f"Der API-Schlüssel konnte nicht gelesen werden "
                                 f"({type(fehler).__name__}).")
            return
        if not schluessel:
            messagebox.showwarning("easyVerein", "Bitte zuerst einen API-Schlüssel speichern.")
            return
        self.laeuft = True
        self.laden.configure(state="disabled")
        self.abgleich_button.configure(state="disabled")
        self.bearbeiten_button.configure(state="disabled")
        self._einstellungen_bedienbar(False)
        try:
            dialog = MitgliedAnlegenDialog(
                self, mitglied, self.einstellungen, schluessel,
                beobachter=self._api_beobachter(mitglied, schluessel),
            )
        finally:
            self.laeuft = False
            self.laden.configure(state="normal")
            self._einstellungen_bedienbar(True)
            self.abgleich_button.configure(state="normal" if self.mitglieder else "disabled")
        if dialog.result is None:
            self.auswahl_aktualisieren()
            return
        schreibversuch, erfolgreich = dialog.result
        if schreibversuch:
            self.api_daten.lesedaten_leeren("easyVerein")
            self.anlage_gesperrt.add(mitglied.nummer)
            self.easy_abgeglichen = False
            self.easy_status = {}
            self.datenvergleiche = {}
            self.easy_unzugeordnet = ()
            self._unzugeordnete_anzeigen()
            self.zusammenfassung_aktualisieren()
        self.anzeigen()
        if not erfolgreich:
            self.meldung.set("Anlage unvollständig: Bitte den Zustand in easyVerein prüfen.")
            self.meldung_label.configure(style="Status.Error.TLabel")
        else:
            messagebox.showinfo(
                "Mitglied anlegen",
                "Die Anlage wurde von easyVerein bestätigt. Der Abgleich wird erneut gestartet.",
            )
            self.abgleichen()

    def auswahl_aktualisieren(self, _event=None):
        auswahl = self.tabelle.selection()
        if not auswahl or auswahl[0] not in self.tabellen_mitglieder:
            self._details_leeren()
            return
        self._details_aktualisieren(self.tabellen_mitglieder[auswahl[0]])

    def tabelle_sortieren(self, spalte):
        absteigend = self.sortierungen.get(spalte, False)

        def sortierwert(element):
            mitglied = self.tabellen_mitglieder[element]
            if spalte == "nummer":
                wert = mitglied.nummer
            elif spalte == "vorname":
                wert = mitglied.vorname
            elif spalte == "nachname":
                wert = mitglied.nachname
            elif spalte == "geburt":
                wert = mitglied.geburtsdatum
                return wert is None, wert or date.min
            elif spalte == "beitrag":
                wert = mitglied.beitragsart
            elif spalte == "stufe":
                wert = ", ".join(stufen(mitglied))
            elif spalte == "datenvergleich":
                wert = self._vergleich_status_fuer(mitglied)
            else:
                wert = self._easy_status_fuer(mitglied)
            return str(wert).casefold()

        zeilen = sorted(self.tabelle.get_children(""), key=sortierwert, reverse=absteigend)
        for index, zeile in enumerate(zeilen):
            self.tabelle.move(zeile, "", index)
        self.sortierungen[spalte] = not absteigend
        for key, titel in self.spalten_titel.items():
            pfeil = (" ↓" if absteigend else " ↑") if key == spalte else ""
            self.tabelle.heading(key, text=titel + pfeil)

    def filter_zuruecksetzen(self):
        self.filter["Name"].set("")
        for name in ("Stufe", "Status", "Beitragsart", "easyVerein-Status", "Datenvergleich"):
            self.filter[name].set("Alle")
        self.anzeigen()

    def zusammenfassung_aktualisieren(self):
        if not self.easy_abgeglichen:
            self.vergleich_zusammenfassung.set(
                "Aktive NaMi-Mitglieder, ohne Filter: noch kein erfolgreicher Abgleich."
            )
            for variable in self.zusammenfassung_werte.values():
                variable.set("—")
            self.filter["easyVerein-Status"].set("Alle")
            self.filter["Datenvergleich"].set("Alle")
            return
        zaehler = Counter(
            self._easy_status_fuer(mitglied)
            for mitglied in self.mitglieder
            if mitglied.status.casefold() == "aktiv"
        )
        for status in EASY_STATUS_KENNZAHLEN:
            self.zusammenfassung_werte[status].set(str(zaehler.get(status, 0)))
        aktive_vergleiche = [
            self.datenvergleiche.get(m.nummer)
            for m in self.mitglieder if m.status.casefold() == "aktiv"
        ]
        gleich = sum(v is not None and not v.hat_abweichungen and not v.unvollstaendig
                     for v in aktive_vergleiche)
        abweichend = sum(v is not None and v.hat_abweichungen for v in aktive_vergleiche)
        unvollstaendig = sum(v is not None and v.unvollstaendig for v in aktive_vergleiche)
        self.zusammenfassung_werte[VergleichStatus.ABWEICHUNG].set(str(abweichend))
        self.vergleich_zusammenfassung.set(
            f"Aktive NaMi-Mitglieder nach letztem Abgleich, ohne Filter: "
            f"{gleich} gleich · {abweichend} mit Abweichungen · "
            f"{unvollstaendig} nicht vollständig prüfbar (Überschneidungen möglich)."
        )

    def unzugeordnete_sortieren(self, spalte):
        absteigend = (
            self.unzugeordnet_sortierung is not None
            and self.unzugeordnet_sortierung == (spalte, False)
        )
        self.unzugeordnet_sortierung = (spalte, absteigend)
        self._unzugeordnete_sortierung_anwenden()

    def _unzugeordnete_sortierung_anwenden(self):
        if self.unzugeordnet_sortierung is None:
            return
        spalte, absteigend = self.unzugeordnet_sortierung
        zeilen = sorted(
            self.unzugeordnet_tabelle.get_children(),
            key=lambda zeile: self.unzugeordnet_tabelle.set(zeile, spalte).casefold(),
            reverse=absteigend,
        )
        for index, zeile in enumerate(zeilen):
            self.unzugeordnet_tabelle.move(zeile, "", index)
        for key, titel in self.unzugeordnet_spalten_titel.items():
            pfeil = (" ↓" if absteigend else " ↑") if key == spalte else ""
            self.unzugeordnet_tabelle.heading(key, text=titel + pfeil)

    def _unzugeordnete_anzeigen(self, *_):
        auswahl = self.unzugeordnet_tabelle.selection()
        ausgewaehlte_id = (
            self.unzugeordnet_tabelle.set(auswahl[0], "id") if auswahl else None
        )
        self.unzugeordnet_tabelle.delete(*self.unzugeordnet_tabelle.get_children())
        suchtext = self.unzugeordnet_filter.get().strip().casefold()
        for feld in self.easy_unzugeordnet:
            if suchtext and not any(
                suchtext in wert.casefold() for wert in (str(feld.id), feld.nummer or "")
            ):
                continue
            zeile = self.unzugeordnet_tabelle.insert(
                "", "end",
                values=(feld.id, feld.nummer or "(keine Nummer)"),
            )
            if str(feld.id) == ausgewaehlte_id:
                self.unzugeordnet_tabelle.selection_set(zeile)
                self.unzugeordnet_tabelle.focus(zeile)
        self._unzugeordnete_sortierung_anwenden()
        anzahl = len(self.easy_unzugeordnet)
        self.notebook.tab(
            1, text=f"Feldzuordnungen ohne Mitglied ({anzahl})"
        )

    def _ladevorgang_starten(self, meldung):
        self.laeuft = True
        self.anlage_button.configure(state="disabled")
        self.bearbeiten_button.configure(state="disabled")
        self.anlage_hinweis.set("Bitte den laufenden Vorgang abwarten.")
        self.meldung.set(meldung)
        self.meldung_label.configure(style="Status.Pending.TLabel")
        if meldung.startswith("NaMi"):
            self.liste_meldung.set("NaMi-Mitglieder werden geladen …")
        elif meldung.startswith("easyVerein"):
            self.liste_meldung.set(
                "easyVerein-Abgleich läuft … Die NaMi-Mitgliedsdaten bleiben unverändert."
            )
        self.progressbar.configure(mode="indeterminate", maximum=100, value=0)
        self.progressbar.start(12)

    def _ladevorgang_beenden(self):
        self.progressbar.stop()
        self.progressbar.configure(mode="indeterminate", maximum=100, value=0)
        self.laeuft = False

    def kontextmenue_zeigen(self, event):
        tabelle = event.widget
        zeile = tabelle.identify_row(event.y)
        spalte = tabelle.identify_column(event.x)
        if not zeile or not spalte:
            return "break"
        tabelle.selection_set(zeile)
        tabelle.focus(zeile)
        self._kopiertabelle = tabelle
        self._kopierposition = (event.x, event.y)
        self._kontextmenue_oeffnen(event.x_root, event.y_root)
        return "break"

    def kontextmenue_tastatur(self, _event=None):
        tabelle = _event.widget if _event is not None else self.tabelle
        auswahl = tabelle.selection()
        if not auswahl:
            self.meldung.set("Zum Kopieren zuerst eine Zeile markieren.")
            return "break"
        tabelle.see(auswahl[0])
        tabelle.update_idletasks()
        position = tabelle.bbox(auswahl[0])
        if not position:
            self.meldung.set("Die markierte Zeile ist nicht sichtbar.")
            return "break"
        x, y = 5, position[1] + position[3] // 2
        self._kopiertabelle = tabelle
        self._kopierposition = (x, y)
        self._kontextmenue_oeffnen(tabelle.winfo_rootx() + x, tabelle.winfo_rooty() + y)
        return "break"

    def _kontextmenue_oeffnen(self, x, y):
        tabelle = self._kopiertabelle
        menue = tk.Menu(self, tearoff=False)
        menue.add_command(label="Zelle kopieren", command=self.zelle_kopieren)
        menue.add_command(label="Markierte Zeile kopieren", command=lambda: self.zeile_kopieren(tabelle))
        menue.tk_popup(x, y)

    def zeile_kopieren(self, tabelle=None):
        tabelle = tabelle if tabelle is not None else self.tabelle
        auswahl = tabelle.selection()
        if not auswahl or (tabelle is self.tabelle and auswahl[0] not in self.tabellen_mitglieder):
            self.meldung.set("Zum Kopieren zuerst eine Zeile markieren.")
            return
        werte = tabelle.item(auswahl[0], "values")
        self._zwischenablage_befuellen("\t".join(werte), "Zeile in die Zwischenablage kopiert.")

    def zugangsdaten_eingeben(self):
        nummer = simpledialog.askstring(
            "NaMi-Anmeldung", "Mitgliedsnummer eingeben:", parent=self.einstellungen_fenster
        )
        if nummer is None:
            return
        if not nummer.strip():
            messagebox.showwarning("NaMi-Anmeldung", "Die Mitgliedsnummer darf nicht leer sein.")
            return
        passwort = simpledialog.askstring(
            "NaMi-Anmeldung", "Passwort eingeben:", show="*", parent=self.einstellungen_fenster
        )
        if passwort is None:
            return
        if not passwort:
            messagebox.showwarning("NaMi-Anmeldung", "Das Passwort darf nicht leer sein.")
            return
        try:
            zugangsdaten_speichern(nummer, passwort)
        except Exception as fehler:
            messagebox.showerror("NaMi-Anmeldung", "Die Zugangsdaten konnten nicht sicher gespeichert "
                                 f"werden ({type(fehler).__name__}).")
            return
        self.api_daten.lesedaten_leeren("NaMi")
        self.api_daten.lesedaten_leeren("easyVerein")
        self.mitglieder = []
        self.nami_geladen = False
        self.easy_status = {}
        self.datenvergleiche = {}
        self.easy_unzugeordnet = ()
        self.easy_abgeglichen = False
        self._unzugeordnete_anzeigen()
        self.zusammenfassung_aktualisieren()
        self._details_leeren()
        self.abgleich_button.configure(state="disabled")
        self.anzeigen()
        self.zugangsdaten_status.set("Zugangsdaten gespeichert; Gültigkeit nicht geprüft.")
        self.zugangsdaten_status_label.configure(style="Status.Pending.TLabel")
        self.meldung.set("NaMi-Zugangsdaten gespeichert; Gültigkeit nicht geprüft.")
        self.meldung_label.configure(style="Status.Neutral.TLabel")

    def starten(self, nach_aenderung=False):
        try:
            zugangsdaten = zugangsdaten_laden()
        except Exception as fehler:
            messagebox.showerror("NaMi-Anmeldung", "Die gespeicherten Zugangsdaten konnten nicht "
                                 f"gelesen werden ({type(fehler).__name__}).")
            return
        if zugangsdaten is None:
            messagebox.showwarning("NaMi-Anmeldung", "Bitte zuerst die NaMi-Zugangsdaten speichern.")
            return
        self.nach_aenderung_abgleichen = nach_aenderung
        self.api_daten.lesedaten_leeren("NaMi")
        self.api_daten.lesedaten_leeren("easyVerein")
        nummer, passwort = zugangsdaten
        self.mitglieder = []
        self.nami_geladen = False
        self.easy_status = {}
        self.datenvergleiche = {}
        self.easy_unzugeordnet = ()
        self.easy_abgeglichen = False
        self._unzugeordnete_anzeigen()
        self.zusammenfassung_aktualisieren()
        self._details_leeren()
        self.anzeigen()
        self.laden.configure(state="disabled")
        self._einstellungen_bedienbar(False)
        self.abgleich_button.configure(state="disabled")
        self.zugangsdaten_status.set("NaMi lädt Mitglieder …")
        self.zugangsdaten_status_label.configure(style="Status.Pending.TLabel")
        self._ladevorgang_starten("NaMi lädt Mitglieder …")
        try:
            threading.Thread(target=self.laden_im_hintergrund, args=(nummer, passwort),
                             daemon=True).start()
        except RuntimeError:
            self.nach_aenderung_abgleichen = False
            self._ladevorgang_beenden()
            self.laden.configure(state="normal")
            self._einstellungen_bedienbar(True)
            self.zugangsdaten_status.set("NaMi-Abruf konnte nicht gestartet werden.")
            self.zugangsdaten_status_label.configure(style="Status.Error.TLabel")
            self.meldung.set("Mitglieder konnten nicht geladen werden.")
            self.meldung_label.configure(style="Status.Error.TLabel")
            messagebox.showerror(
                "NaMi", "Der Abruf konnte nicht gestartet werden. Bitte erneut laden.",
            )

    def laden_im_hintergrund(self, nummer, passwort):
        try:
            rohdaten = {}
            mitglieder = mitglieder_laden(
                nummer, passwort, fortschritt=self.nami_ereignisse.put, rohdaten=rohdaten,
            )
            self.api_daten.lesedaten_setzen("NaMi", rohdaten, schutzwerte=(passwort,))
            self.ergebnisse.put((mitglieder, None))
        except ValidationError as fehler:
            felder = ", ".join(validierungsdetails(fehler.messages)) or "(nicht angegeben)"
            self.ergebnisse.put((None, f"ValidationError\nBetroffene Felder: {felder}"))
        except Exception as fehler:
            self.ergebnisse.put((None, type(fehler).__name__))

    def _nami_ereignisse_anzeigen(self):
        while True:
            try:
                ereignis = self.nami_ereignisse.get_nowait()
            except queue.Empty:
                break
            self.progressbar.stop()
            self.progressbar.configure(
                mode="determinate", maximum=max(1, ereignis.gesamt), value=ereignis.verarbeitet,
            )
            text = (
                f"NaMi-Mitglieder werden geladen: {ereignis.verarbeitet} "
                f"von {ereignis.gesamt} verarbeitet."
            )
            self.liste_meldung.set(text)
            self.meldung.set(text)

    def ergebnis_pruefen(self):
        self._nami_ereignisse_anzeigen()
        try:
            mitglieder, fehler = self.ergebnisse.get_nowait()
        except queue.Empty:
            self.after(100, self.ergebnis_pruefen)
            return
        self._nami_ereignisse_anzeigen()
        self._ladevorgang_beenden()
        self.laden.configure(state="normal")
        self._einstellungen_bedienbar(True)
        if fehler:
            self.nach_aenderung_abgleichen = False
            self.nami_geladen = False
            self.liste_meldung.set("NaMi-Abruf fehlgeschlagen; es wurden keine Mitglieder geladen.")
            self.zugangsdaten_status.set("NaMi-Abruf fehlgeschlagen.")
            self.zugangsdaten_status_label.configure(style="Status.Error.TLabel")
            self.meldung.set("Mitglieder konnten nicht geladen werden.")
            self.meldung_label.configure(style="Status.Error.TLabel")
            self.easy_abgeglichen = False
            self.zusammenfassung_aktualisieren()
            if fehler.startswith("ValidationError\n"):
                messagebox.showerror("NaMi-Validierungsfehler",
                                     f"{fehler}\n\nDie Antwort von NaMi konnte nicht verarbeitet werden.")
            else:
                messagebox.showerror("NaMi-Fehler", f"Anmeldung oder Abruf fehlgeschlagen ({fehler}). "
                                     "Bitte Zugangsdaten, Verbindung und Berechtigungen prüfen.")
        else:
            self.mitglieder = mitglieder
            self.nami_geladen = True
            self.zugangsdaten_status.set(f"Mitglieder geladen: {len(mitglieder)}")
            self.zugangsdaten_status_label.configure(style="Status.Success.TLabel")
            self.meldung.set(f"NaMi-Abruf abgeschlossen · {len(mitglieder)} Mitglieder geladen.")
            self.meldung_label.configure(style="Status.Success.TLabel")
            self.abgleich_button.configure(state="normal" if mitglieder else "disabled")
            for name, attribut in (("Stufe", "stufe"), ("Status", "status"),
                                   ("Beitragsart", "beitragsart")):
                werte = sorted({getattr(m, attribut) for m in mitglieder if getattr(m, attribut)})
                if name == "Stufe":
                    werte = sorted({stufe for m in mitglieder for stufe in stufen(m)})
                getattr(self, f"auswahl_{name}")["values"] = ["Alle", *werte]
                aktiv = next((w for w in werte if w.casefold() == "aktiv"), None)
                self.filter[name].set((aktiv or "Aktiv") if name == "Status" else "Alle")
            self.anzeigen()
            self._unzugeordnete_anzeigen()
            self.zusammenfassung_aktualisieren()
            if self.nach_aenderung_abgleichen:
                self.nach_aenderung_abgleichen = False
                self.after_idle(self.abgleichen)
        self.after(100, self.ergebnis_pruefen)

    def schluessel_eingeben(self):
        schluessel = simpledialog.askstring("easyVerein", "API-Schlüssel eingeben:",
                                             show="*", parent=self.einstellungen_fenster)
        if schluessel is None:
            return
        if not schluessel.strip():
            messagebox.showwarning("easyVerein", "Der API-Schlüssel darf nicht leer sein.")
            return
        try:
            schluessel_speichern(schluessel)
        except Exception as fehler:
            messagebox.showerror("easyVerein", f"Der Schlüssel konnte nicht sicher gespeichert werden "
                                 f"({type(fehler).__name__}).")
            return
        self.api_daten.lesedaten_leeren("easyVerein")
        self.easy_status = {}
        self.datenvergleiche = {}
        self.easy_unzugeordnet = ()
        self.easy_abgeglichen = False
        self._unzugeordnete_anzeigen()
        self.zusammenfassung_aktualisieren()
        self.anzeigen()
        self.schluessel_status.set("Schlüssel gespeichert; Gültigkeit nicht geprüft.")
        self.schluessel_status_label.configure(style="Status.Pending.TLabel")
        self.meldung.set("easyVerein-API-Schlüssel gespeichert; Gültigkeit nicht geprüft.")
        self.meldung_label.configure(style="Status.Neutral.TLabel")

    def abgleichen(self):
        try:
            schluessel = schluessel_laden()
        except Exception as fehler:
            messagebox.showerror("easyVerein", f"Der gespeicherte Schlüssel konnte nicht gelesen werden "
                                 f"({type(fehler).__name__}).")
            return
        if not schluessel:
            messagebox.showwarning("easyVerein", "Bitte zuerst einen API-Schlüssel speichern.")
            return
        self.api_daten.lesedaten_leeren("easyVerein")
        self.easy_status = {}
        self.datenvergleiche = {}
        self.easy_unzugeordnet = ()
        self.easy_abgeglichen = False
        self._unzugeordnete_anzeigen()
        self.zusammenfassung_aktualisieren()
        self.anzeigen()
        self.laden.configure(state="disabled")
        self._einstellungen_bedienbar(False)
        self.abgleich_button.configure(state="disabled")
        self.schluessel_status.set("easyVerein-Abgleich läuft …")
        self.schluessel_status_label.configure(style="Status.Pending.TLabel")
        self._ladevorgang_starten("easyVerein-Abgleich läuft …")
        threading.Thread(target=self.easy_im_hintergrund, args=(schluessel,), daemon=True).start()

    def easy_im_hintergrund(self, schluessel):
        try:
            nummern = Counter(
                m.nummer for m in self.mitglieder if m.status.casefold() == "aktiv" and m.nummer
            )
            mehrfach = {m.nummer for m in self.mitglieder if m.nummer_mehrfach}
            rohdaten = {}
            unzugeordnete_rohdaten = {}
            ergebnis = mitgliedsnummern_laden(
                schluessel, feldname=self.einstellungen.feldname,
                nummern={nummer for nummer, anzahl in nummern.items()
                         if anzahl == 1 and nummer not in mehrfach},
                gruppen_ids={gruppe.id for gruppe in self.einstellungen.gruppen.values()},
                rohdaten=rohdaten,
                unzugeordnete_rohdaten=unzugeordnete_rohdaten,
            )
            self.api_daten.lesedaten_setzen(
                "easyVerein", {
                    **{
                        m.id: rohdaten[m.nummer]
                        for m in self.mitglieder
                        if type(m.id) is int and m.nummer in rohdaten
                        and nummern[m.nummer] == 1 and m.nummer not in mehrfach
                    },
                    **{
                        ("feldzuordnung", id_): daten
                        for id_, daten in unzugeordnete_rohdaten.items()
                    },
                }, schutzwerte=(schluessel,),
            )
            self.easy_ergebnisse.put((ergebnis, None, None))
        except EasyVereinFehler as fehler:
            self.easy_ergebnisse.put((None, str(fehler), None))
        except HTTPError as fehler:
            status = fehler.response.status_code if fehler.response is not None else "unbekannt"
            meldung = (f"easyVerein hat den API-Schlüssel abgelehnt (HTTP 401). "
                       "Bitte einen neuen Schlüssel in easyVerein erstellen und hier ersetzen."
                       if status == 401 else f"easyVerein-HTTP-Fehler: {status}.")
            self.easy_ergebnisse.put((None, meldung, status))
        except Exception as fehler:
            self.easy_ergebnisse.put((None, f"Abgleich fehlgeschlagen ({type(fehler).__name__}).", None))

    def easy_ergebnis_pruefen(self):
        try:
            ergebnis, fehler, http_status = self.easy_ergebnisse.get_nowait()
        except queue.Empty:
            self.after(100, self.easy_ergebnis_pruefen)
            return
        self._ladevorgang_beenden()
        self.laden.configure(state="normal")
        self._einstellungen_bedienbar(True)
        self.abgleich_button.configure(state="normal" if self.mitglieder else "disabled")
        if fehler:
            self.easy_abgeglichen = False
            self.datenvergleiche = {}
            self.zusammenfassung_aktualisieren()
            self.easy_unzugeordnet = ()
            self._unzugeordnete_anzeigen()
            self.anzeigen()
            if http_status == 401:
                self.schluessel_status.set("Schlüssel abgelehnt; bitte ersetzen.")
            else:
                self.schluessel_status.set("easyVerein-Abgleich fehlgeschlagen.")
            self.schluessel_status_label.configure(style="Status.Error.TLabel")
            self.meldung.set("easyVerein-Abgleich fehlgeschlagen; Ergebnisse nicht verfügbar.")
            self.meldung_label.configure(style="Status.Error.TLabel")
            messagebox.showerror("easyVerein", fehler)
        else:
            self.easy_abgeglichen = True
            self.easy_status = {
                m.nummer: ergebnis.status.get(
                    m.nummer, EasyVereinStatus.KEINE_AKTIVE_MITGLIEDSCHAFT_GEFUNDEN.value
                )
                for m in self.mitglieder if m.status.casefold() == "aktiv" and m.nummer
            }
            nummern = Counter(
                m.nummer for m in self.mitglieder if m.status.casefold() == "aktiv" and m.nummer
            )
            self.datenvergleiche = {}
            for mitglied in self.mitglieder:
                if mitglied.status.casefold() != "aktiv" or not mitglied.nummer:
                    continue
                if nummern[mitglied.nummer] > 1 or mitglied.nummer_mehrfach:
                    self.datenvergleiche[mitglied.nummer] = Datenvergleich(
                        grund="Die NaMi-Mitgliedsnummer ist mehrfach vorhanden; "
                              "ein eindeutiger Vergleich ist nicht möglich."
                    )
                elif self.easy_status[mitglied.nummer] == EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN:
                    easy_mitglied = ergebnis.mitglieder.get(mitglied.nummer)
                    self.datenvergleiche[mitglied.nummer] = (
                        daten_vergleichen(
                            mitglied, easy_mitglied, self.einstellungen.gruppen,
                            ergebnis.nicht_lesbare_gruppen,
                        )
                        if easy_mitglied is not None else Datenvergleich(
                            grund="Die Vergleichsdaten von easyVerein sind nicht verfügbar."
                        )
                    )
            self.easy_unzugeordnet = ergebnis.unzugeordnete_felder
            self._unzugeordnete_anzeigen()
            self.zusammenfassung_aktualisieren()
            if ergebnis.erneuerung_empfohlen:
                self.schluessel_status.set("easyVerein empfiehlt, den Schlüssel zu erneuern.")
                self.schluessel_status_label.configure(style="Status.Pending.TLabel")
            else:
                self.schluessel_status.set("Schlüssel beim letzten Abgleich akzeptiert.")
                self.schluessel_status_label.configure(style="Status.Success.TLabel")
            aktive = sum(m.status.casefold() == "aktiv" for m in self.mitglieder)
            self.meldung.set(f"easyVerein-Abgleich abgeschlossen · {aktive} aktive Mitglieder ausgewertet.")
            self.meldung_label.configure(style="Status.Success.TLabel")
            self.anzeigen()
            self.auswahl_aktualisieren()
            if ergebnis.erneuerung_empfohlen:
                messagebox.showwarning(
                    "easyVerein",
                    "easyVerein empfiehlt die Erneuerung des API-Schlüssels. "
                    "Bitte den Schlüssel bei Bedarf manuell ersetzen."
                )
        self.after(100, self.easy_ergebnis_pruefen)

    def anzeigen(self, *_):
        auswahl = self.tabelle.selection()
        ausgewaehlt = self.tabellen_mitglieder.get(auswahl[0]) if auswahl else None
        werte = {name: "" if variable.get() == "Alle" else variable.get()
                 for name, variable in self.filter.items()}
        sichtbar = filtern(self.mitglieder, werte["Name"], werte["Stufe"],
                           werte["Status"], werte["Beitragsart"])
        easy_status_filter = self.filter["easyVerein-Status"].get()
        if easy_status_filter != "Alle":
            sichtbar = [
                m for m in sichtbar if self._easy_status_fuer(m) == easy_status_filter
            ]
        vergleich_filter = self.filter["Datenvergleich"].get()
        if vergleich_filter != "Alle":
            sichtbar = [
                m for m in sichtbar
                if vergleich_filter in self._vergleich_status_fuer(m).split("; ")
            ]
        self.tabelle.delete(*self.tabelle.get_children())
        self.tabellen_mitglieder.clear()
        self._details_leeren()
        for m in sichtbar:
            datum = m.geburtsdatum.strftime("%d.%m.%Y") if m.geburtsdatum else ""
            status = self._easy_status_fuer(m)
            datenstatus = self._vergleich_status_fuer(m)
            tag = status
            if status == EasyVereinStatus.AKTIVE_MITGLIEDSCHAFT_GEFUNDEN:
                vergleich = self.datenvergleiche.get(m.nummer)
                if vergleich is not None:
                    tag = ("datenvergleich_abweichung" if vergleich.hat_abweichungen
                           else "datenvergleich_unvollstaendig" if vergleich.unvollstaendig
                           else "datenvergleich_gleich")
                else:
                    tag = ""
            zeile = self.tabelle.insert("", "end", values=(m.nummer, m.vorname, m.nachname,
                                                            datum, m.beitragsart, ", ".join(stufen(m)),
                                                            datenstatus, status),
                                         tags=(tag,))
            self.tabellen_mitglieder[zeile] = m
            if m is ausgewaehlt:
                self.tabelle.selection_set(zeile)
                self.tabelle.focus(zeile)
                self._details_aktualisieren(m)
        if not self.mitglieder:
            self.liste_meldung.set(
                "NaMi hat keine aktiven Mitglieder zurückgegeben."
                if self.nami_geladen
                else "Noch keine Mitglieder geladen. Laden Sie zuerst die Daten aus NaMi."
            )
        elif not sichtbar:
            self.liste_meldung.set("Keine Mitglieder entsprechen den gesetzten Filtern.")
        else:
            self.liste_meldung.set(
                f"{len(sichtbar)} von {len(self.mitglieder)} Mitgliedern angezeigt."
            )

    def _zwischenablage_befuellen(self, text, bestaetigung):
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            self.meldung.set("Der Inhalt konnte nicht in die Zwischenablage kopiert werden.")
            self.meldung_label.configure(style="Status.Error.TLabel")
            messagebox.showerror("Kopieren", "Der Inhalt konnte nicht in die Zwischenablage kopiert werden.")
            return
        self.meldung.set(bestaetigung)
        self.meldung_label.configure(style="Status.Success.TLabel")

    def zelle_kopieren(self, _event=None):
        position = getattr(self, "_kopierposition", None) if _event is None else None
        tabelle = (_event.widget if _event is not None
                   else getattr(self, "_kopiertabelle", self.tabelle) if position is not None
                   else self.tabelle)
        self._kopierposition = None
        if position is None:
            x, y = tabelle.winfo_pointerxy()
            x -= tabelle.winfo_rootx()
            y -= tabelle.winfo_rooty()
        else:
            x, y = position
        zeile = tabelle.identify_row(y)
        spalte = tabelle.identify_column(x)
        if (tabelle.identify_region(x, y) != "cell"
                or zeile not in tabelle.selection() or not spalte):
            self.meldung.set("Zum Kopieren die Maus über eine Zelle der markierten Zeile halten.")
            return "break"
        wert = tabelle.set(zeile, spalte)
        self._zwischenablage_befuellen(wert, "Zellinhalt in die Zwischenablage kopiert.")
        return "break"

    def schliessen(self):
        if self.laeuft:
            messagebox.showinfo("Bitte warten", "Der laufende Abruf wird noch abgeschlossen.")
            return
        if (self.einstellungen_fenster.state() != "withdrawn"
                and not self.einstellungen_schliessen()):
            return
        self.progressbar.stop()
        self.destroy()


def main():
    try:
        einstellungen = einstellungen_laden()
    except (OSError, ValueError) as fehler:
        messagebox.showerror(
            "Einstellungen", f"Die Einstellungen konnten nicht geladen werden ({type(fehler).__name__}). "
            "Bitte die lokale Einstellungsdatei prüfen."
        )
    else:
        Anwendung(einstellungen).mainloop()
