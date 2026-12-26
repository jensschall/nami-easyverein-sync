import json
import queue
import threading
import tkinter as tk
from collections import Counter
from datetime import date, datetime
from tkinter import font as tkfont
from tkinter import messagebox, simpledialog, ttk

from requests import HTTPError

from ..aenderungen import (
    FELDER, Auswahl, Feldaenderung, Schreibfehler, aenderungen_ausfuehren,
    auswahl_pruefen, momentaufnahme_laden, vorgeschlagene_gruppen,
)
from ..easyverein_service import (
    AnlageDaten, AnlageFehler, EasyVereinFehler, gruppen_laden, mitglied_anlegen,
)
from ..einstellungen import STUFEN
from ..nami_service import stufen
from ..vergleich import daten_vergleichen
from .hilfen import fenstergroesse_an_bildschirm_anpassen, widget_im_canvas_sichtbar


class ApiDatenDialog(simpledialog.Dialog):
    def __init__(
        self, parent, speicher, mitglied_id=None, titel="API-Sitzungsverlauf", *,
        feldzuordnung_id=None,
    ):
        self.speicher = speicher
        self.mitglied_id = mitglied_id
        self.feldzuordnung_id = feldzuordnung_id
        super().__init__(parent, title=titel)

    def body(self, master):
        fenstergroesse_an_bildschirm_anpassen(self, 900, 650, 500, 350)
        self.after_idle(lambda: master.pack_configure(fill="both", expand=True))
        ttk.Label(
            master, text="Personenbezogene Daten – nur während dieser Programmsitzung verfügbar.",
        ).pack(anchor="w", padx=8, pady=4)
        tabs = ttk.Notebook(master)
        tabs.pack(fill="both", expand=True, padx=8, pady=4)
        tabs.enable_traversal()
        if self.feldzuordnung_id is not None:
            self._lesedaten_tab(
                tabs, "easyVerein", ("feldzuordnung", self.feldzuordnung_id),
                "Feldzuordnung ohne lesbare Mitgliedsreferenz; Listen können Ausschnitte sein.",
                "Keine aktuellen Daten verfügbar. Bitte den easyVerein-Abgleich erneut durchführen.",
            )
            return
        if self.mitglied_id is not None:
            for system in ("NaMi", "easyVerein"):
                self._lesedaten_tab(
                    tabs, system, self.mitglied_id,
                    "Mitgliedsbezogene Originaldaten; Listen können Ausschnitte sein.",
                    "Keine aktuellen, eindeutig zuordenbaren Daten verfügbar. "
                    "Bitte Mitglieder laden und gegebenenfalls den easyVerein-Abgleich durchführen.",
                )
        vorgaenge = {}
        for index, eintrag in enumerate(self.speicher.vorgaenge(self.mitglied_id), start=1):
            if eintrag.antwort is None:
                antwort = "Keine Antwort erhalten"
                antwort_titel = "Antwort"
            elif eintrag.antwort == "":
                antwort = "Leerer Antwort-Body"
                antwort_titel = "Antwort"
            else:
                try:
                    antwort = json.loads(eintrag.antwort)
                    antwort_titel = "Antwort"
                except json.JSONDecodeError:
                    antwort = eintrag.antwort
                    antwort_titel = "Antwort (kein JSON)"
            titel = (f"{index}. {eintrag.zeit.strftime('%d.%m.%Y %H:%M:%S %z')} · "
                     f"{eintrag.mitglied} · {eintrag.system} {eintrag.methode}")
            vorgaenge[titel] = {
                "Endpunkt": eintrag.endpunkt,
                "HTTP-Status": eintrag.status if eintrag.status is not None else "Keine Antwort",
                **({"Fehler": eintrag.fehler} if eintrag.fehler else {}),
                "Payload": eintrag.payload if eintrag.payload is not None else "Kein Request-Body",
                antwort_titel: antwort,
            }
        self._tab(tabs, "Schreibvorgänge", vorgaenge or {
            "Hinweis": "In dieser Sitzung wurden keine Schreibanfragen erfasst."
        })

    def _lesedaten_tab(self, tabs, system, schluessel, hinweis, fehlt):
        eintrag = self.speicher.lesedaten(system, schluessel)
        if eintrag is None:
            inhalt = {"Hinweis": fehlt}
        else:
            inhalt = {
                "Abruf": eintrag[0].strftime("%d.%m.%Y %H:%M:%S %z"),
                "Hinweis": hinweis,
                "Daten": eintrag[1],
            }
        self._tab(tabs, system, inhalt)

    @staticmethod
    def _tab(notebook, titel, inhalt):
        rahmen = ttk.Frame(notebook)
        notebook.add(rahmen, text=titel)
        teilung = ttk.Panedwindow(rahmen, orient="horizontal")
        teilung.pack(fill="both", expand=True)
        baum_rahmen = ttk.LabelFrame(teilung, text="Baum")
        roh_rahmen = ttk.LabelFrame(teilung, text="Rohtext (formatiert)")
        teilung.add(baum_rahmen, weight=1)
        teilung.add(roh_rahmen, weight=1)
        for bereich in (baum_rahmen, roh_rahmen):
            bereich.columnconfigure(0, weight=1)
            bereich.rowconfigure(0, weight=1)

        def teilung_einrichten(_event):
            teilung.unbind("<Map>")
            teilung.after_idle(lambda: teilung.sashpos(0, teilung.winfo_width() // 2))

        teilung.bind("<Map>", teilung_einrichten)
        baum = ttk.Treeview(
            baum_rahmen, columns=("wert",), show="tree headings", selectmode="browse",
        )
        baum.heading("#0", text="Schlüssel")
        baum.heading("wert", text="Wert")
        baum.column("#0", width=300, minwidth=150, stretch=False)
        baum.column("wert", width=500, minwidth=150, stretch=False)
        y = ttk.Scrollbar(baum_rahmen, orient="vertical", command=baum.yview)
        x = ttk.Scrollbar(baum_rahmen, orient="horizontal", command=baum.xview)
        baum.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        baum.grid(row=0, column=0, sticky="nsew")
        y.grid(row=0, column=1, sticky="ns")
        x.grid(row=1, column=0, sticky="ew")
        werte = {}
        schrift = tkfont.nametofont("TkDefaultFont", root=baum)
        schluesselbreite, wertbreite = 300, 500
        stapel = [("", iter(inhalt.items()))]
        while stapel:
            eltern, eintraege = stapel[-1]
            try:
                schluessel, wert = next(eintraege)
            except StopIteration:
                stapel.pop()
                continue
            sammlung = isinstance(wert, (dict, list))
            anzeige = ("" if wert else json.dumps(wert, ensure_ascii=False)) if sammlung else (
                json.dumps(wert, ensure_ascii=False)
            )
            schluesselbreite = max(schluesselbreite, min(
                2000, schrift.measure(str(schluessel)[:256]) + 24 * len(stapel) + 10,
            ))
            wertbreite = max(wertbreite, min(30000, schrift.measure(anzeige[:4096]) + 20))
            id_ = baum.insert(eltern, "end", text=str(schluessel), values=(anzeige,),
                              open=sammlung)
            werte[id_] = wert
            if isinstance(wert, dict):
                stapel.append((id_, iter(wert.items())))
            elif isinstance(wert, list):
                stapel.append((id_, ((f"[{i}]", v) for i, v in enumerate(wert))))

        baum.column("#0", width=schluesselbreite)
        baum.column("wert", width=wertbreite)
        baum.bind("<Control-c>", lambda _event: ApiDatenDialog._knoten_kopieren(baum, werte))
        baum.bind("<Control-C>", lambda _event: ApiDatenDialog._knoten_kopieren(baum, werte))

        rohtext = tk.Text(roh_rahmen, wrap="none", font="TkFixedFont", width=20, height=1)
        roh_y = ttk.Scrollbar(roh_rahmen, orient="vertical", command=rohtext.yview)
        roh_x = ttk.Scrollbar(roh_rahmen, orient="horizontal", command=rohtext.xview)
        rohtext.configure(yscrollcommand=roh_y.set, xscrollcommand=roh_x.set)
        rohtext.grid(row=0, column=0, sticky="nsew")
        roh_y.grid(row=0, column=1, sticky="ns")
        roh_x.grid(row=1, column=0, sticky="ew")
        rohtext.insert("1.0", json.dumps(inhalt, ensure_ascii=False, indent=2))
        rohtext.configure(state="disabled")

    @staticmethod
    def _knoten_kopieren(baum, werte):
        auswahl = baum.selection()
        if auswahl:
            wert = werte[auswahl[0]]
            text = wert if isinstance(wert, str) else json.dumps(wert, ensure_ascii=False, indent=2)
            baum.clipboard_clear()
            baum.clipboard_append(text)
        return "break"

    def buttonbox(self):
        ttk.Button(self, text="Schließen", command=self.cancel).pack(pady=8)
        self.bind("<Escape>", self.cancel)


class UngespeicherteEinstellungenDialog(simpledialog.Dialog):
    def body(self, master):
        self.configure(background="#F3F6FA")
        master.configure(background="#F3F6FA")
        ttk.Label(
            master,
            text="Feldname oder Gruppenzuordnungen wurden geändert.\n"
                 "Sollen diese Änderungen gespeichert werden?",
            justify="left",
        ).pack(anchor="w", padx=8, pady=8)

    def buttonbox(self):
        rahmen = ttk.Frame(self)
        rahmen.pack(padx=8, pady=(0, 8), anchor="e")
        ttk.Button(rahmen, text="Speichern", command=self.ok).pack(side="left", padx=4)
        ttk.Button(rahmen, text="Verwerfen", command=self.verwerfen).pack(side="left", padx=4)
        ttk.Button(rahmen, text="Abbrechen", command=self.cancel).pack(side="left", padx=4)
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def apply(self):
        self.result = True

    def verwerfen(self):
        self.result = False
        self.cancel()


class MitgliedAnlegenDialog(simpledialog.Dialog):
    def __init__(self, parent, mitglied, einstellungen, schluessel, beobachter=None):
        self.mitglied = mitglied
        self.einstellungen = einstellungen
        self.schluessel = schluessel
        self.beobachter = beobachter
        self.ereignisse = queue.Queue()
        self.laeuft = False
        self.schreibversuch = False
        self.weitere_gruppen_geladen = False
        super().__init__(parent, title="Mitglied in easyVerein anlegen")

    def body(self, master):
        self.configure(background="#F3F6FA")
        fenstergroesse_an_bildschirm_anpassen(self, 940, 700, 680, 480)
        master.configure(background="#F3F6FA")
        self.after_idle(lambda: master.pack_configure(fill="both", expand=True))
        master.columnconfigure(0, weight=1)
        master.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(master, background="#FFFFFF", highlightthickness=0)
        scroll_y = ttk.Scrollbar(master, orient="vertical", command=self.canvas.yview)
        scroll_x = ttk.Scrollbar(master, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        inhalt = ttk.Frame(self.canvas, style="CardBody.TFrame", padding=(16, 12))
        fenster = self.canvas.create_window((0, 0), window=inhalt, anchor="nw")
        inhalt.bind("<Configure>", lambda _event: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")
        ))
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(
            fenster, width=max(event.width, inhalt.winfo_reqwidth())
        ))
        inhalt.columnconfigure(1, weight=1, minsize=160)
        inhalt.columnconfigure(2, weight=2, minsize=220)
        m = self.mitglied

        def anzeigen(wert, feld=None):
            if feld and feld in m.unbekannte_felder:
                return "(nicht lesbar)"
            if isinstance(wert, date):
                return wert.strftime("%d.%m.%Y")
            return str(wert) if wert not in (None, "") else "(leer)"

        ttk.Label(inhalt, text="Feld", style="FieldLabel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(inhalt, text="NaMi · nur lesen", style="FieldLabel.TLabel").grid(
            row=0, column=1, sticky="w", padx=12
        )
        ttk.Label(inhalt, text="easyVerein · Vorschlag bearbeiten", style="FieldLabel.TLabel").grid(
            row=0, column=2, sticky="w"
        )
        self.variablen = {}
        self.eingaben = {}
        self.feldfehler = {}
        self.fehler_labels = {}
        self.gruppen_widgets = []
        eingaben = (
            ("nummer", "DPSG-Nummer", m.nummer, False, None),
            ("vorname", "Vorname *", m.vorname, True, None),
            ("nachname", "Nachname *", m.nachname, True, None),
            ("anmeldename", "Anmeldename *", None, True, None),
            ("geburtsdatum", "Geburtsdatum", m.geburtsdatum, True, None),
            ("eintrittsdatum", "Vereinsbeitritt", m.eintrittsdatum, True, "eintrittsdatum"),
            ("strasse", "Straße und Hausnummer", m.strasse, True, "strasse"),
            ("plz", "Postleitzahl", m.plz, True, "plz"),
            ("ort", "Ort", m.ort, True, "ort"),
        )
        zeile = 1
        for key, titel, wert, bearbeitbar, quellfeld in eingaben:
            ttk.Label(inhalt, text=titel, style="Dialog.TLabel").grid(
                row=zeile, column=0, sticky="nw", pady=4
            )
            quelle = "—" if key == "anmeldename" else anzeigen(wert, quellfeld)
            ttk.Label(inhalt, text=quelle, style="Dialog.TLabel", wraplength=180).grid(
                row=zeile, column=1, sticky="nw", padx=12, pady=4
            )
            if not bearbeitbar:
                ttk.Label(inhalt, text=quelle, style="Dialog.TLabel").grid(
                    row=zeile, column=2, sticky="w", pady=4
                )
                zeile += 1
                continue
            initial = "" if wert is None else (
                wert.strftime("%d.%m.%Y") if isinstance(wert, date) else wert
            )
            variable = tk.StringVar(value=initial)
            self.variablen[key] = variable
            eingabe = ttk.Entry(inhalt, textvariable=variable)
            self.eingaben[key] = eingabe
            eingabe.grid(row=zeile, column=2, sticky="ew", pady=2)
            eingabe.bind("<FocusIn>", self._fokus_sichtbar)
            eingabe.bind("<Return>", self.ok)
            zeile += 1
            fehler = tk.StringVar()
            self.feldfehler[key] = fehler
            label = ttk.Label(inhalt, textvariable=fehler, style="DialogError.TLabel", wraplength=370)
            label.grid(row=zeile, column=2, sticky="w")
            label.grid_remove()
            self.fehler_labels[key] = label
            variable.trace_add("write", lambda *_args, name=key: self._feldfehler_loeschen(name))
            zeile += 1
            hinweis = {
                "anmeldename": "Eindeutiger Anmeldename für den easyVerein-Mitgliederbereich.",
                "geburtsdatum": "Format: TT.MM.JJJJ",
                "eintrittsdatum": "Format: TT.MM.JJJJ. NaMi- und Vereinsbeitritt können abweichen.",
            }.get(key)
            if hinweis:
                ttk.Label(inhalt, text=hinweis, style="DialogHint.TLabel", wraplength=370).grid(
                    row=zeile, column=2, sticky="w", pady=(0, 4)
                )
                zeile += 1

        ttk.Separator(inhalt).grid(row=zeile, column=0, columnspan=3, sticky="ew", pady=10)
        zeile += 1
        ttk.Label(inhalt, text="Weitere NaMi-Daten", style="FieldLabel.TLabel").grid(
            row=zeile, column=0, columnspan=3, sticky="w"
        )
        zeile += 1
        for titel, wert, feld in (
            ("Beitragsart", m.beitragsart, None), ("NaMi-Stufe", m.stufe, None),
            ("Aktive Stufen", ", ".join(m.aktive_stufen), "aktive_stufen"),
            ("Leitungstätigkeit", "Ja" if m.leiter else "Nein", None),
            ("Status", m.status, None),
        ):
            ttk.Label(inhalt, text=titel, style="Dialog.TLabel").grid(row=zeile, column=0, sticky="nw")
            ttk.Label(inhalt, text=anzeigen(wert, feld), style="Dialog.TLabel", wraplength=180).grid(
                row=zeile, column=1, sticky="nw", padx=12
            )
            zeile += 1
        ttk.Separator(inhalt).grid(row=zeile, column=0, columnspan=3, sticky="ew", pady=10)
        zeile += 1
        ttk.Label(inhalt, text="Vorgeschlagene Gruppen", style="FieldLabel.TLabel").grid(
            row=zeile, column=0, columnspan=3, sticky="w"
        )
        zeile += 1
        ttk.Label(
            inhalt, text="Ausgewählte Gruppen werden ohne Beginndatum zugeordnet.",
            style="DialogHint.TLabel", wraplength=600,
        ).grid(row=zeile, column=0, columnspan=3, sticky="w", pady=(2, 4))
        zeile += 1
        stufen_namen = {wert.casefold() for wert in (m.stufe, *m.aktive_stufen)}
        if "wölflinge" in stufen_namen:
            stufen_namen.add("wölfling")
        self.gruppen = {}
        gruppen_anzahl = Counter(gruppe.id for gruppe in self.einstellungen.gruppen.values())
        fehlend = sorted(stufen_namen - {stufe.casefold() for stufe in STUFEN}
                         - {"", "leiter", "wölflinge"})
        for stufe in STUFEN:
            if stufe.casefold() not in stufen_namen:
                continue
            gruppe = self.einstellungen.gruppen.get(stufe)
            if gruppe is None or gruppen_anzahl[gruppe.id] != 1:
                fehlend.append(stufe)
                continue
            variable = tk.BooleanVar(value=True)
            self.gruppen[gruppe.id] = variable
            auswahl = ttk.Checkbutton(
                inhalt, text=f"{stufe}: {gruppe.name}", variable=variable,
                style="Card.TCheckbutton",
            )
            auswahl.grid(row=zeile, column=0, columnspan=3, sticky="w")
            auswahl.bind("<FocusIn>", self._fokus_sichtbar)
            self.gruppen_widgets.append(auswahl)
            zeile += 1
        if "aktive_stufen" in m.unbekannte_felder:
            fehlend.append("aktive Stufen nicht vollständig lesbar")
        if not self.gruppen and not fehlend:
            fehlend.append("keine Altersstufe zugeordnet")
        if fehlend:
            ttk.Label(
                inhalt, text="Nicht vorgeschlagen: " + ", ".join(fehlend)
                + ". Gruppenzuordnungen können in den Einstellungen angepasst werden.",
                style="DialogHint.TLabel", wraplength=600, justify="left",
            ).grid(row=zeile, column=0, columnspan=3, sticky="w")
            zeile += 1
        self.gruppen_laden_button = ttk.Button(
            inhalt, text="Weitere Gruppen aus easyVerein laden", command=self._gruppen_abrufen,
        )
        self.gruppen_laden_button.grid(row=zeile, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.gruppen_laden_button.bind("<FocusIn>", self._fokus_sichtbar)
        self.gruppen_laden_button.bind("<Return>", self._button_ausloesen)
        zeile += 1
        self.weitere_gruppen_rahmen = ttk.Frame(inhalt, style="CardBody.TFrame")
        self.weitere_gruppen_rahmen.grid(row=zeile, column=0, columnspan=3, sticky="ew")
        zeile += 1
        ttk.Label(
            inhalt, text="* Pflichtfeld. Vollständige Leserechte sind nötig; "
            "parallele Anlagen können Dubletten erzeugen.",
            style="DialogHint.TLabel", wraplength=600, justify="left",
        ).grid(row=zeile, column=0, columnspan=3, sticky="w", pady=(12, 0))
        self._mausrad_binden(inhalt)
        return self.eingaben["anmeldename"]

    def _mausrad_binden(self, widget):
        widget.bind("<MouseWheel>", self._scrollen, add="+")
        for kind in widget.winfo_children():
            self._mausrad_binden(kind)

    def _scrollen(self, event):
        self.canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def _fokus_sichtbar(self, event):
        widget_im_canvas_sichtbar(self.canvas, event.widget)

    def _feldfehler_loeschen(self, name):
        self.feldfehler[name].set("")
        self.fehler_labels[name].grid_remove()
        self.eingaben[name].configure(style="TEntry")

    def buttonbox(self):
        box = ttk.Frame(self, padding=(12, 6, 12, 10))
        box.pack(side="bottom", fill="x")
        self.status = tk.StringVar(value="Vorschläge prüfen. Für die Dublettenprüfung "
                                         "sind vollständige Leserechte erforderlich.")
        self.status_label = ttk.Label(box, textvariable=self.status, wraplength=850, justify="left")
        self.status_label.pack(fill="x", pady=(0, 4))
        box.bind("<Configure>", lambda event: self.status_label.configure(
            wraplength=max(200, event.width - 24)
        ))
        self.fortschrittsbalken = ttk.Progressbar(box, mode="indeterminate")
        self.fortschrittsbalken.pack(fill="x", pady=(0, 6))
        aktionen = ttk.Frame(box)
        aktionen.pack(anchor="e")
        self.abbrechen_button = ttk.Button(aktionen, text="Abbrechen", command=self.cancel)
        self.abbrechen_button.pack(side="left", padx=(0, 8))
        self.anlegen_button = ttk.Button(
            aktionen, text="In easyVerein anlegen", command=self.ok, style="Accent.TButton",
        )
        self.anlegen_button.pack(side="left")
        self.abbrechen_button.bind("<Return>", self._button_ausloesen)
        self.anlegen_button.bind("<Return>", self._button_ausloesen)
        self.bind("<Escape>", self.cancel)

    @staticmethod
    def _button_ausloesen(event):
        event.widget.invoke()
        return "break"

    def validate(self):
        werte = {name: variable.get().strip() for name, variable in self.variablen.items()}
        fehler = {}
        for key in ("vorname", "nachname", "anmeldename"):
            if not werte[key]:
                fehler[key] = "Dieses Feld ist erforderlich."
        for key, maximum in (("vorname", 128), ("nachname", 128), ("strasse", 128),
                             ("plz", 20), ("ort", 100)):
            if len(werte[key]) > maximum:
                fehler[key] = f"Höchstens {maximum} Zeichen eingeben."
        daten = {}
        for key in ("geburtsdatum", "eintrittsdatum"):
            text = werte[key]
            if not text:
                daten[key] = None
                continue
            try:
                datum = (datetime.strptime(text, "%d.%m.%Y").date()
                         if "." in text else date.fromisoformat(text))
                if text not in (datum.strftime("%d.%m.%Y"), datum.isoformat()):
                    raise ValueError("Ungültiges Datumsformat")
                daten[key] = datum
            except ValueError:
                fehler[key] = "Gültiges Datum als TT.MM.JJJJ eingeben."
        if fehler:
            for name in self.eingaben:
                self._feldfehler_loeschen(name)
            for name, meldung in fehler.items():
                self.feldfehler[name].set(meldung)
                self.fehler_labels[name].grid()
                self.eingaben[name].configure(style="Error.TEntry")
            self.status.set("Bitte die gekennzeichneten Angaben korrigieren.")
            self.status_label.configure(style="Status.Error.TLabel")
            self.eingaben[next(iter(fehler))].focus_set()
            return False
        self.anlage_daten = AnlageDaten(
            nummer=self.mitglied.nummer, nami_vorname=self.mitglied.vorname,
            nami_nachname=self.mitglied.nachname, vorname=werte["vorname"],
            nachname=werte["nachname"], anmeldename=werte["anmeldename"],
            geburtsdatum=daten["geburtsdatum"], eintrittsdatum=daten["eintrittsdatum"],
            strasse=werte["strasse"], plz=werte["plz"], ort=werte["ort"],
            gruppen_ids=tuple(id_ for id_, variable in self.gruppen.items() if variable.get()),
        )
        return True

    def ok(self, event=None):
        if self.laeuft or self.schreibversuch or not self.validate():
            return "break" if event is not None else None
        self._hintergrund_starten(
            self._anlage_im_hintergrund, (self.anlage_daten,), "Dublettenprüfung wird vorbereitet …",
        )
        return "break" if event is not None else None

    def _hintergrund_starten(self, ziel, argumente, meldung):
        self.laeuft = True
        self._bedienbar(False)
        self.status.set(meldung)
        self.status_label.configure(style="Status.Pending.TLabel")
        self.fortschrittsbalken.start(12)
        try:
            threading.Thread(target=ziel, args=argumente, daemon=True).start()
        except RuntimeError:
            self.laeuft = False
            self.fortschrittsbalken.stop()
            self._bedienbar(True)
            self.status.set("Der Hintergrundvorgang konnte nicht gestartet werden. "
                            "Es wurden keine Daten übertragen.")
            self.status_label.configure(style="Status.Error.TLabel")
            return
        self.after(100, self._anlage_ergebnis_pruefen)

    def _bedienbar(self, bedienbar):
        zustand = "normal" if bedienbar else "disabled"
        for widget in (*self.eingaben.values(), *self.gruppen_widgets):
            widget.configure(state=zustand)
        self.anlegen_button.configure(state=zustand)
        self.abbrechen_button.configure(state=zustand)
        self.gruppen_laden_button.configure(
            state="normal" if bedienbar and not self.weitere_gruppen_geladen else "disabled"
        )

    def _gruppen_abrufen(self):
        if self.laeuft or self.schreibversuch or self.weitere_gruppen_geladen:
            return
        self._hintergrund_starten(self._gruppen_im_hintergrund, (), "Mitgliedergruppen werden geladen …")

    def _gruppen_im_hintergrund(self):
        try:
            gruppen = gruppen_laden(self.schluessel)
        except EasyVereinFehler as fehler:
            self.ereignisse.put(("gruppen_fehler", str(fehler)))
        except HTTPError as fehler:
            status = fehler.response.status_code if fehler.response is not None else "unbekannt"
            self.ereignisse.put(("gruppen_fehler", f"Gruppen konnten nicht geladen werden (HTTP {status})."))
        except Exception as fehler:
            self.ereignisse.put(("gruppen_fehler", f"Gruppen konnten nicht geladen werden "
                                 f"({type(fehler).__name__})."))
        else:
            self.ereignisse.put(("gruppen", gruppen))

    def _anlage_im_hintergrund(self, daten):
        try:
            optionen = {"beobachter": self.beobachter} if self.beobachter is not None else {}
            mitglied_anlegen(
                self.schluessel, daten, feldname=self.einstellungen.feldname,
                fortschritt=lambda text: self.ereignisse.put(("fortschritt", text)),
                **optionen,
            )
        except AnlageFehler as fehler:
            self.ereignisse.put(("fehler", str(fehler), fehler.schreibversuch))
        except Exception as fehler:
            self.ereignisse.put((
                "fehler", f"Die Anlage wurde unerwartet unterbrochen ({type(fehler).__name__}). "
                "Bitte den Zustand in easyVerein vor einem erneuten Versuch prüfen.", True,
            ))
        else:
            self.ereignisse.put(("erfolg",))

    def _anlage_ergebnis_pruefen(self):
        while True:
            try:
                ereignis = self.ereignisse.get_nowait()
            except queue.Empty:
                if self.laeuft:
                    self.after(100, self._anlage_ergebnis_pruefen)
                return
            if ereignis[0] == "fortschritt":
                self.status.set(ereignis[1])
                continue
            self.laeuft = False
            self.fortschrittsbalken.stop()
            if ereignis[0] in ("gruppen", "gruppen_fehler"):
                if ereignis[0] == "gruppen":
                    self.weitere_gruppen_geladen = True
                    anzahl = 0
                    for gruppe in ereignis[1]:
                        if gruppe.id in self.gruppen:
                            continue
                        variable = tk.BooleanVar(value=False)
                        self.gruppen[gruppe.id] = variable
                        auswahl = ttk.Checkbutton(
                            self.weitere_gruppen_rahmen, text=f"{gruppe.name} (ID {gruppe.id})",
                            variable=variable, style="Card.TCheckbutton",
                        )
                        auswahl.pack(anchor="w")
                        auswahl.bind("<FocusIn>", self._fokus_sichtbar)
                        auswahl.bind("<MouseWheel>", self._scrollen, add="+")
                        self.gruppen_widgets.append(auswahl)
                        anzahl += 1
                    self.status.set(f"{anzahl} weitere Gruppen verfügbar; bitte bei Bedarf auswählen.")
                    self.status_label.configure(style="Status.Neutral.TLabel")
                else:
                    self.status.set(ereignis[1])
                    self.status_label.configure(style="Status.Error.TLabel")
                self._bedienbar(True)
                return
            if ereignis[0] == "erfolg":
                self.result = (True, True)
                super().cancel()
                return
            self.schreibversuch = ereignis[2]
            self.status.set(ereignis[1])
            self.status_label.configure(style="Status.Error.TLabel")
            if self.schreibversuch:
                self.result = (True, False)
                self.abbrechen_button.configure(state="normal", text="Schließen")
                self.abbrechen_button.focus_set()
            else:
                self._bedienbar(True)

    def cancel(self, event=None):
        if self.laeuft:
            return
        super().cancel(event)


class AenderungsVorschauDialog(simpledialog.Dialog):
    def __init__(self, parent, text):
        self.text = text
        super().__init__(parent, title="Änderungsvorschau")

    def body(self, master):
        fenstergroesse_an_bildschirm_anpassen(self, 800, 600, 480, 340)
        self.after_idle(lambda: master.pack_configure(fill="both", expand=True))
        master.columnconfigure(0, weight=1)
        master.rowconfigure(1, weight=1)
        ttk.Label(master, text="Die folgenden Änderungen werden ausgeführt:").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(8, 8),
        )
        self.ansicht = tk.Text(master, wrap="word", height=12, width=60)
        scroll = ttk.Scrollbar(master, orient="vertical", command=self.ansicht.yview)
        self.ansicht.configure(yscrollcommand=scroll.set)
        self.ansicht.grid(row=1, column=0, sticky="nsew")
        scroll.grid(row=1, column=1, sticky="ns")
        self.ansicht.insert("1.0", self.text)
        self.ansicht.configure(state="disabled")
        return self.ansicht

    def buttonbox(self):
        fuss = ttk.Frame(self, padding=10)
        fuss.pack(side="bottom", fill="x")
        ttk.Button(fuss, text="Änderungen bestätigen", command=self.ok,
                   style="Accent.TButton").pack(side="right")
        ttk.Button(fuss, text="Zurück", command=self.cancel).pack(side="right", padx=(0, 8))
        self.bind("<Escape>", self.cancel)

    def apply(self):
        self.result = True


class AbweichungenBearbeitenDialog(simpledialog.Dialog):
    def __init__(self, parent, nummer, zugang, schluessel, einstellungen, beobachter=None):
        self.nummer = nummer
        self.zugang = zugang
        self.schluessel = schluessel
        self.einstellungen = einstellungen
        self.beobachter = beobachter
        self.ereignisse = queue.Queue()
        self.laeuft = False
        self.schreibversuch = False
        self.momentaufnahme = None
        self.felder = {}
        self.entfernen = {}
        self.hinzufuegen = {}
        self.gruppen_zeilen = []
        self.widgets = []
        super().__init__(parent, title="Abweichungen bearbeiten")

    def body(self, master):
        self.configure(background="#F3F6FA")
        fenstergroesse_an_bildschirm_anpassen(self, 1100, 720, 680, 480)
        self._dialog_inhalt = master
        master.configure(background="#F3F6FA")
        self.after_idle(lambda: master.pack_configure(fill="both", expand=True))
        master.columnconfigure(0, weight=1)
        master.rowconfigure(1, weight=1)
        ttk.Label(master, text=f"Mitgliedsnummer: {self.nummer}", padding=(8, 4)).grid(
            row=0, column=0, sticky="w"
        )
        self.tabs = ttk.Notebook(master)
        self.tabs.grid(row=1, column=0, sticky="nsew")
        self.tabs.enable_traversal()
        self.canvas, self.inhalt = self._scrollbereich("Mitgliedsdaten")
        self.gruppen_canvas, self.gruppen_inhalt = self._scrollbereich("Gruppenzuordnungen")
        self.after_idle(self._daten_laden)
        return self.canvas

    def _scrollbereich(self, titel):
        bereich = ttk.Frame(self.tabs)
        self.tabs.add(bereich, text=titel)
        bereich.columnconfigure(0, weight=1)
        bereich.rowconfigure(0, weight=1)
        canvas = tk.Canvas(bereich, background="#FFFFFF", highlightthickness=0)
        scroll_y = ttk.Scrollbar(bereich, orient="vertical", command=canvas.yview)
        scroll_x = ttk.Scrollbar(bereich, orient="horizontal", command=canvas.xview)
        canvas.configure(yscrollcommand=scroll_y.set, xscrollcommand=scroll_x.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scroll_y.grid(row=0, column=1, sticky="ns")
        scroll_x.grid(row=1, column=0, sticky="ew")
        inhalt = ttk.Frame(canvas, style="CardBody.TFrame", padding=(16, 12))
        fenster = canvas.create_window((0, 0), window=inhalt, anchor="nw")
        inhalt.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(
            fenster, width=max(event.width, inhalt.winfo_reqwidth())
        ))
        for widget in (canvas, inhalt):
            widget.bind("<MouseWheel>", lambda event: self._mausrad(event, canvas), add="+")
        return canvas, inhalt

    def buttonbox(self):
        fuss = ttk.Frame(self, padding=(12, 4, 12, 10))
        fuss.pack(side="bottom", fill="x", before=self._dialog_inhalt)
        self.status = tk.StringVar(value="Daten werden geladen …")
        self.auswahl_text = tk.StringVar(value="Noch keine Änderungen ausgewählt")
        info = ttk.Frame(fuss)
        info.pack(side="left", fill="x", expand=True)
        ttk.Label(info, textvariable=self.auswahl_text).pack(anchor="w")
        self.status_label = ttk.Label(info, textvariable=self.status, wraplength=550)
        self.status_label.pack(anchor="w", fill="x")
        self.schliessen_button = ttk.Button(fuss, text="Abbrechen", command=self.cancel)
        self.schliessen_button.pack(side="right", padx=(8, 0))
        self.speichern_button = ttk.Button(
            fuss, text="Änderungen prüfen", command=self.speichern, state="disabled",
            style="Accent.TButton",
        )
        self.speichern_button.pack(side="right", padx=(8, 0))
        self.bind("<Escape>", self.cancel)

    @staticmethod
    def _anzeige(wert):
        if wert is None or wert == "":
            return "(leer)"
        return wert.strftime("%d.%m.%Y") if isinstance(wert, date) else str(wert)

    def _mausrad(self, event, canvas):
        canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def _widget_registrieren(self, widget, zustand="normal", *, canvas=None):
        canvas = canvas if canvas is not None else self.canvas
        self.widgets.append((widget, zustand))
        widget.bind("<FocusIn>", lambda event: widget_im_canvas_sichtbar(canvas, event.widget), add="+")
        widget.bind("<MouseWheel>", lambda event: self._mausrad(event, canvas), add="+")

    def _auswahl_aktualisieren(self, *_args):
        felder = sum(nami.get() or easy.get() for _, _, nami, easy, _ in self.felder.values())
        entfernen = sum(variable.get() for variable in self.entfernen.values())
        hinzufuegen = sum(variable.get() for variable in self.hinzufuegen.values())
        self.auswahl_text.set(
            f"Ausgewählt: Felder {felder} · Gruppen hinzufügen {hinzufuegen} · "
            f"Zuordnungen entfernen {entfernen}"
        )

    def _mausrad_fuer_inhalt(self, inhalt, canvas):
        for widget in inhalt.winfo_children():
            if isinstance(widget, (ttk.Label, ttk.Frame)):
                widget.bind("<MouseWheel>", lambda event: self._mausrad(event, canvas), add="+")
                self._mausrad_fuer_inhalt(widget, canvas)

    def _bedienbar(self, bedienbar):
        for widget, zustand in self.widgets:
            widget.configure(state=zustand if bedienbar else "disabled")
        if bedienbar:
            for name in self.felder:
                self._quelle_geaendert(name, aktualisieren=False)
        self.speichern_button.configure(
            state="normal" if bedienbar and self.momentaufnahme is not None else "disabled"
        )
        self.schliessen_button.configure(state="normal" if bedienbar else "disabled")

    def _starten(self, ziel, argumente):
        self.laeuft = True
        self._bedienbar(False)
        try:
            threading.Thread(target=ziel, args=argumente, daemon=True).start()
        except RuntimeError:
            self.laeuft = False
            self.status.set("Der Hintergrundvorgang konnte nicht gestartet werden.")
            self._bedienbar(True)
            return
        self.after(100, self._ereignisse_pruefen)

    def _daten_laden(self):
        self._starten(self._daten_im_hintergrund, (
            self.ereignisse, self.zugang, self.schluessel, self.einstellungen, self.nummer,
        ))

    @staticmethod
    def _daten_im_hintergrund(ereignisse, zugang, schluessel, einstellungen, nummer):
        try:
            daten = momentaufnahme_laden(
                zugang, schluessel, einstellungen, nummer,
                fortschritt=lambda text: ereignisse.put(("fortschritt", text)),
            )
        except (ValueError, EasyVereinFehler) as fehler:
            ereignisse.put(("ladefehler", str(fehler)))
        except Exception as fehler:
            ereignisse.put(("ladefehler", f"Daten konnten nicht geladen werden "
                            f"({type(fehler).__name__})."))
        else:
            ereignisse.put(("daten", daten))

    def _felder_anzeigen(self):
        snapshot = self.momentaufnahme
        ttk.Label(
            self.inhalt, text="Zielwert und Zielsystem auswählen. Nicht benötigte Felder "
                              "auf „Nicht ändern“ lassen.",
            style="Dialog.TLabel", wraplength=950,
        ).grid(row=0, column=0, columnspan=6, sticky="w", pady=(0, 8))
        for spalte, text in enumerate(("Feld", "NaMi", "easyVerein", "Zielwert", "NaMi ändern", "easyVerein ändern")):
            ttk.Label(self.inhalt, text=text, style="FieldLabel.TLabel").grid(
                row=1, column=spalte, sticky="w", padx=(0, 8)
            )
        zeile = 2
        for name, titel in FELDER:
            unbekannt = (name in snapshot.nami.unbekannte_felder
                         or name in snapshot.easy.unbekannte_felder)
            nami_wert = getattr(snapshot.nami, name)
            easy_wert = getattr(snapshot.easy, name)
            if not unbekannt and nami_wert == easy_wert:
                continue
            ttk.Label(self.inhalt, text=titel, style="Dialog.TLabel", wraplength=150).grid(
                row=zeile, column=0, sticky="nw", pady=6,
            )
            for spalte, wert, fehlt in (
                (1, nami_wert, name in snapshot.nami.unbekannte_felder),
                (2, easy_wert, name in snapshot.easy.unbekannte_felder),
            ):
                ttk.Label(
                    self.inhalt, text="Nicht verfügbar" if fehlt else self._anzeige(wert),
                    style="Dialog.TLabel", wraplength=150,
                ).grid(row=zeile, column=spalte, sticky="nw", padx=(0, 8), pady=6)
            if unbekannt:
                ttk.Label(self.inhalt, text="Nicht vollständig prüfbar; keine Änderung möglich.",
                          wraplength=220).grid(row=zeile, column=3, columnspan=3, sticky="w")
                zeile += 1
                continue
            rahmen = ttk.Frame(self.inhalt, style="CardBody.TFrame")
            rahmen.grid(row=zeile, column=3, sticky="ew", padx=(0, 8), pady=2)
            quelle = tk.StringVar(value="Nicht ändern")
            wert = tk.StringVar(value="")
            nami_ziel, easy_ziel = tk.BooleanVar(value=False), tk.BooleanVar(value=False)
            for variable in (nami_ziel, easy_ziel):
                variable.trace_add("write", self._auswahl_aktualisieren)
            kombi = ttk.Combobox(
                rahmen, textvariable=quelle, values=("Nicht ändern", "NaMi", "easyVerein", "Neuer Wert"),
                state="readonly", width=16,
            )
            kombi.pack(fill="x")
            kombi.bind("<<ComboboxSelected>>", lambda _event, key=name: self._quelle_geaendert(key))
            eingabe = ttk.Entry(rahmen, textvariable=wert, state="disabled", width=25)
            eingabe.pack(fill="x", pady=(2, 0))
            self.felder[name] = (quelle, wert, nami_ziel, easy_ziel, eingabe)
            self._widget_registrieren(kombi, "readonly")
            self._widget_registrieren(eingabe)
            for spalte, variable, text in (
                (4, nami_ziel, "NaMi"), (5, easy_ziel, "easyVerein"),
            ):
                auswahl = ttk.Checkbutton(self.inhalt, variable=variable, text=text)
                auswahl.grid(row=zeile, column=spalte, sticky="nw", pady=6)
                self._widget_registrieren(auswahl)
            zeile += 1
        if zeile == 2:
            ttk.Label(self.inhalt, text="Keine abweichenden Mitgliedsdaten.").grid(
                row=zeile, column=0, columnspan=6, sticky="w", pady=6
            )
            zeile += 1
        self.inhalt.columnconfigure(3, weight=1)
        ttk.Label(
            self.inhalt,
            text="NaMi-Eintritt und easyVerein-Vereinsbeitritt können unterschiedliche "
                 "Ereignisse bezeichnen. Datum: TT.MM.JJJJ oder JJJJ-MM-TT.",
            wraplength=900, justify="left",
        ).grid(row=zeile, column=0, columnspan=6, sticky="w", pady=(12, 8))
        self._gruppen_anzeigen()
        self._mausrad_fuer_inhalt(self.inhalt, self.canvas)
        self._mausrad_fuer_inhalt(self.gruppen_inhalt, self.gruppen_canvas)
        self._auswahl_aktualisieren()

    def _gruppen_anzeigen(self):
        snapshot = self.momentaufnahme
        inhalt = self.gruppen_inhalt
        inhalt.columnconfigure(0, weight=1)
        stufen_text = ", ".join(stufen(snapshot.nami)) or "Keine"
        ttk.Label(inhalt, text=f"Aktuelle NaMi-Stufen: {stufen_text}", wraplength=850).grid(
            row=0, column=0, sticky="w", pady=(0, 8)
        )
        ttk.Label(
            inhalt, text="Änderungen betreffen nur easyVerein. Ohne Auswahl bleiben alle "
                         "Zuordnungen erhalten.", wraplength=850,
        ).grid(row=1, column=0, sticky="w", pady=(0, 12))
        ttk.Label(inhalt, text="Stufen und Leitung vergleichen", style="FieldLabel.TLabel").grid(
            row=2, column=0, sticky="w", pady=(0, 4)
        )
        self.stufen_tabelle = ttk.Frame(inhalt, style="CardBody.TFrame")
        self.stufen_tabelle.grid(row=3, column=0, sticky="ew")
        leiter_vergleich = self._stufenvergleich_anzeigen()
        zeile = 4
        if leiter_vergleich:
            ttk.Label(
                inhalt, text="Bei Leitung wird nur die Leitergruppe verglichen; "
                             "Altersstufen sind für den Vergleich nicht relevant.",
                wraplength=580,
            ).grid(row=zeile, column=0, sticky="w", pady=(6, 0))
            zeile += 1
        ttk.Label(inhalt, text=f"Aktuelle easyVerein-Zuordnungen ({len(snapshot.gruppen)})",
                  style="FieldLabel.TLabel").grid(row=zeile, column=0, sticky="w", pady=(16, 2))
        zeile += 1
        ttk.Label(inhalt, text="Auch passende oder andere Gruppen können entfernt werden. "
                               "Nur markierte Zuordnungen werden gelöscht.",
                  wraplength=580).grid(row=zeile, column=0, sticky="w")
        zeile += 1
        suchzeile = ttk.Frame(inhalt, style="CardBody.TFrame")
        suchzeile.grid(row=zeile, column=0, sticky="ew", pady=(8, 2))
        ttk.Label(suchzeile, text="Gruppen suchen:").pack(side="left", padx=(0, 8))
        self.gruppen_suche = tk.StringVar()
        suche = ttk.Entry(suchzeile, textvariable=self.gruppen_suche, width=35)
        suche.pack(side="left", fill="x", expand=True)
        self._widget_registrieren(suche, canvas=self.gruppen_canvas)
        zeile += 1
        self.gruppen_treffer = tk.StringVar()
        ttk.Label(inhalt, textvariable=self.gruppen_treffer, wraplength=850).grid(
            row=zeile, column=0, sticky="w", pady=(0, 6)
        )
        zeile += 1
        for gruppe in snapshot.gruppen:
            variable = tk.BooleanVar(value=False)
            self.entfernen[gruppe.id] = variable
            variable.trace_add("write", self._auswahl_aktualisieren)
            zeitraum = []
            if gruppe.beginn:
                zeitraum.append(f"ab {self._anzeige(gruppe.beginn)}")
            if gruppe.ende:
                zeitraum.append(f"bis vor {self._anzeige(gruppe.ende)}")
            stufen_gruppe = [
                stufe for stufe, zuordnung in self.einstellungen.gruppen.items()
                if zuordnung.id == gruppe.gruppe.id
            ]
            beschreibung = (f"Zuordnung: {', '.join(stufen_gruppe)}" if stufen_gruppe
                            else "Weitere Gruppe")
            details = f" · {', '.join(zeitraum)}" if zeitraum else ""
            widget = ttk.Checkbutton(
                inhalt, variable=variable,
                text=f"Entfernen: {gruppe.gruppe.name} · {beschreibung}"
                     f"{details} (Zuordnung {gruppe.id})",
            )
            widget.grid(row=zeile, column=0, sticky="w")
            self._widget_registrieren(widget, canvas=self.gruppen_canvas)
            self.gruppen_zeilen.append((gruppe.gruppe.name, widget))
            zeile += 1
        self.gruppen_suche.trace_add("write", self._gruppen_filtern)
        self._gruppen_filtern()

    def _stufenvergleich_anzeigen(self):
        snapshot = self.momentaufnahme
        tabelle = self.stufen_tabelle
        vergleich = daten_vergleichen(
            snapshot.nami, snapshot.easy, self.einstellungen.gruppen, snapshot.nicht_lesbare_gruppen,
        )
        vorschlaege = set(vorgeschlagene_gruppen(snapshot, self.einstellungen))
        for spalte, titel in enumerate(("NaMi-Zuordnung", "NaMi", "easyVerein-Gruppe", "Vergleich", "Aktion")):
            ttk.Label(tabelle, text=titel, style="FieldLabel.TLabel").grid(
                row=0, column=spalte, sticky="w", padx=(0, 12), pady=(0, 4)
            )
        gruende = {
            f"{feld.nami}: {feld.grund}"
            for feld in vergleich.felder if feld.titel == "Unbekannte NaMi-Stufe"
        }
        stufen_felder = [feld for feld in vergleich.felder if feld.titel.startswith("Stufe: ")]
        for zeile, feld in enumerate(stufen_felder, start=1):
            stufe = feld.titel.removeprefix("Stufe: ")
            gruppe = self.einstellungen.gruppen.get(stufe)
            gruppentext = gruppe.name if gruppe else "Nicht zugeordnet"
            easy_text = {"Ja": "zugeordnet", "Nein": "nicht zugeordnet"}.get(
                feld.easyverein, "nicht prüfbar"
            )
            for spalte, text in enumerate((stufe, feld.nami, f"{gruppentext}\n{easy_text}")):
                ttk.Label(tabelle, text=text, style="Dialog.TLabel", wraplength=160,
                          justify="left").grid(
                    row=zeile, column=spalte, sticky="nw", padx=(0, 12), pady=4
                )
            stil = {
                "Abweichung": "Stufe.Abweichung.TLabel",
                "Gleich": "Stufe.Gleich.TLabel",
                "Nicht prüfbar": "Stufe.Unklar.TLabel",
            }[feld.ergebnis]
            ttk.Label(tabelle, text=feld.ergebnis, style=stil, wraplength=100).grid(
                row=zeile, column=3, sticky="nw", padx=(0, 12), pady=4
            )
            if gruppe is not None and gruppe.id in vorschlaege:
                variable = tk.BooleanVar(value=False)
                self.hinzufuegen[gruppe.id] = variable
                variable.trace_add("write", self._auswahl_aktualisieren)
                widget = ttk.Checkbutton(
                    tabelle, variable=variable, text="Hinzufügen", style="Card.TCheckbutton"
                )
                widget.grid(row=zeile, column=4, sticky="nw", pady=4)
                self._widget_registrieren(widget, canvas=self.gruppen_canvas)
            else:
                if feld.ergebnis == "Nicht prüfbar":
                    aktion = "Hinzufügen gesperrt"
                    if feld.grund:
                        gruende.add(feld.grund)
                elif feld.easyverein == "Ja":
                    aktion = "Entfernen: siehe unten"
                else:
                    aktion = "Keine Änderung nötig"
                ttk.Label(tabelle, text=aktion, style="Dialog.TLabel", wraplength=155).grid(
                    row=zeile, column=4, sticky="nw", pady=4
                )
        for zeile, grund in enumerate(sorted(gruende), start=len(stufen_felder) + 1):
            ttk.Label(tabelle, text=f"Nicht prüfbar: {grund}", wraplength=600,
                      justify="left").grid(
                row=zeile, column=0, columnspan=5, sticky="w", pady=(4, 0)
            )
        return any(feld.titel == "Stufe: Leiter" for feld in stufen_felder)

    def _gruppen_filtern(self, *_args):
        suchtext = self.gruppen_suche.get().strip().casefold()
        treffer = 0
        for name, widget in self.gruppen_zeilen:
            if suchtext in name.casefold():
                widget.grid()
                treffer += 1
            else:
                widget.grid_remove()
        self.gruppen_treffer.set(
            f"{treffer} von {len(self.gruppen_zeilen)} Zuordnungen angezeigt. "
            "Auswahlen bleiben beim Filtern erhalten."
        )

    def _quelle_geaendert(self, name, aktualisieren=True):
        quelle, wert, _nami, _easy, eingabe = self.felder[name]
        if aktualisieren:
            if quelle.get() in ("NaMi", "easyVerein"):
                system = self.momentaufnahme.nami if quelle.get() == "NaMi" else self.momentaufnahme.easy
                ursprung = getattr(system, name)
                wert.set("" if ursprung is None else (
                    ursprung.strftime("%d.%m.%Y") if isinstance(ursprung, date) else ursprung
                ))
            elif quelle.get() == "Nicht ändern":
                wert.set("")
        eingabe.configure(state="normal" if quelle.get() == "Neuer Wert" and not self.laeuft
                          else "readonly")

    def _auswahl_erstellen(self):
        felder = []
        for name, (quelle, variable, nami, easy, _eingabe) in self.felder.items():
            if not (nami.get() or easy.get()):
                if quelle.get() != "Nicht ändern":
                    raise ValueError(f"{dict(FELDER)[name]}: Zielsystem auswählen oder "
                                     "„Nicht ändern“ wählen.")
                continue
            if quelle.get() not in ("NaMi", "easyVerein", "Neuer Wert"):
                raise ValueError(f"Bitte für {dict(FELDER)[name]} einen Zielwert auswählen.")
            text = variable.get().strip()
            wert = text
            if name in ("geburtsdatum", "eintrittsdatum"):
                if text:
                    try:
                        wert = (datetime.strptime(text, "%d.%m.%Y").date()
                                if "." in text else date.fromisoformat(text))
                        if text not in (wert.strftime("%d.%m.%Y"), wert.isoformat()):
                            raise ValueError("Format")
                    except ValueError as fehler:
                        raise ValueError(f"{dict(FELDER)[name]}: gültiges Datum eingeben.") from fehler
                else:
                    wert = None
            felder.append(Feldaenderung(name, wert, nami.get(), easy.get()))
        auswahl = Auswahl(
            tuple(felder),
            tuple(id_ for id_, variable in self.entfernen.items() if variable.get()),
            tuple(id_ for id_, variable in self.hinzufuegen.items() if variable.get()),
        )
        auswahl_pruefen(self.momentaufnahme, auswahl, self.einstellungen)
        return auswahl

    def speichern(self):
        if self.laeuft or self.schreibversuch or self.momentaufnahme is None:
            return
        try:
            auswahl = self._auswahl_erstellen()
        except ValueError as fehler:
            messagebox.showwarning("Änderungen prüfen", str(fehler), parent=self)
            return
        zeilen = []
        leerungen = []
        for feld in auswahl.felder:
            for name, aktiv, system in (
                ("NaMi", feld.nami, self.momentaufnahme.nami),
                ("easyVerein", feld.easy, self.momentaufnahme.easy),
            ):
                if aktiv:
                    alt = getattr(system, feld.feld)
                    aenderung = (f"unverändert ({self._anzeige(alt)})" if alt == feld.wert else
                                 f"{self._anzeige(alt)} → {self._anzeige(feld.wert)}")
                    zeilen.append(f"{name} · {dict(FELDER)[feld.feld]}: {aenderung}")
                    if feld.wert in ("", None) and alt not in ("", None):
                        leerungen.append(f"{name} · {dict(FELDER)[feld.feld]}")
        gruppen = {gruppe.id: gruppe.gruppe.name for gruppe in self.momentaufnahme.gruppen}
        vorschlaege = {gruppe.id: gruppe.name for gruppe in self.einstellungen.gruppen.values()}
        zeilen.extend(f"easyVerein · Gruppe löschen: {gruppen[id_]} (Zuordnung {id_})"
                      for id_ in auswahl.entfernen)
        zeilen.extend(f"easyVerein · Gruppe hinzufügen: {vorschlaege[id_]}"
                      for id_ in auswahl.hinzufuegen)
        if not AenderungsVorschauDialog(self, "\n".join(zeilen)).result:
            return
        if leerungen and not messagebox.askyesno(
            "Werte leeren", "Vorhandene Werte werden geleert:\n" + "\n".join(leerungen)
            + "\n\nWirklich fortfahren?", parent=self,
        ):
            return
        self.status.set("Änderungen werden geprüft …")
        self._starten(self._schreiben_im_hintergrund, (
            self.ereignisse, self.zugang, self.schluessel, self.einstellungen,
            self.momentaufnahme, auswahl, self.beobachter,
        ))

    @staticmethod
    def _schreiben_im_hintergrund(
        ereignisse, zugang, schluessel, einstellungen, snapshot, auswahl, beobachter=None,
    ):
        try:
            optionen = {"beobachter": beobachter} if beobachter is not None else {}
            aenderungen_ausfuehren(
                zugang, schluessel, einstellungen, snapshot, auswahl,
                fortschritt=lambda text: ereignisse.put(("fortschritt", text)),
                **optionen,
            )
        except Schreibfehler as fehler:
            ereignisse.put(("schreibfehler", str(fehler)))
        except (ValueError, EasyVereinFehler) as fehler:
            ereignisse.put(("vorprueffehler", str(fehler)))
        except Exception as fehler:
            ereignisse.put((
                "schreibfehler", f"Der Vorgang wurde unerwartet unterbrochen ({type(fehler).__name__}). "
                "Bitte beide Systeme vor einem erneuten Versuch neu einlesen.",
            ))
        else:
            ereignisse.put(("erfolg",))

    def _ereignisse_pruefen(self):
        while True:
            try:
                ereignis = self.ereignisse.get_nowait()
            except queue.Empty:
                if self.laeuft:
                    self.after(100, self._ereignisse_pruefen)
                return
            if ereignis[0] == "fortschritt":
                self.status.set(ereignis[1])
                continue
            self.laeuft = False
            if ereignis[0] == "daten":
                self.momentaufnahme = ereignis[1]
                self._felder_anzeigen()
                self.status.set("Werte und Zielsysteme ausdrücklich auswählen.")
                self._bedienbar(True)
            elif ereignis[0] == "erfolg":
                self.result = (True, True)
                super().cancel()
            elif ereignis[0] == "schreibfehler":
                self.schreibversuch = True
                self.result = (True, False)
                self.status.set(ereignis[1])
                self.schliessen_button.configure(state="normal", text="Schließen")
                messagebox.showerror("Änderung unvollständig", ereignis[1], parent=self)
            else:
                self.status.set(ereignis[1])
                self._bedienbar(True)
                messagebox.showerror("Änderungen prüfen", ereignis[1], parent=self)
            return

    def cancel(self, event=None):
        if not self.laeuft:
            super().cancel(event)

    def destroy(self):
        super().destroy()
        self.felder.clear()
        self.entfernen.clear()
        self.hinzufuegen.clear()
        self.gruppen_zeilen.clear()
        self.widgets.clear()
        self.status = None
        self.auswahl_text = None
        self.gruppen_suche = None
        self.gruppen_treffer = None
