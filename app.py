import queue
import threading
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from marshmallow import ValidationError
from requests import HTTPError

from easyverein_service import (
    EasyVereinFehler, mitgliedsnummern_laden, schluessel_laden, schluessel_speichern,
)
from nami_service import (
    filtern, mitglieder_laden, stufen, zugangsdaten_laden, zugangsdaten_speichern,
)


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
    def __init__(self):
        super().__init__()
        self.title("NaMi-easyVerein-Sync")
        self.geometry("1100x600")
        self.mitglieder = []
        self.ergebnisse = queue.Queue()
        self.easy_ergebnisse = queue.Queue()
        self.easy_status = {}
        self.easy_unzugeordnet = ()
        self.tabellen_mitglieder = {}
        self.laeuft = False

        anmeldung = ttk.LabelFrame(self, text="NaMi-Anmeldung")
        anmeldung.pack(fill="x", padx=12, pady=8)
        self.zugangsdaten_button = ttk.Button(
            anmeldung, text="NaMi-Zugangsdaten speichern / ersetzen",
            command=self.zugangsdaten_eingeben,
        )
        self.zugangsdaten_button.pack(side="left", padx=5, pady=5)
        self.laden = ttk.Button(anmeldung, text="Mitglieder laden", command=self.starten)
        self.laden.pack(side="left", padx=5, pady=5)
        self.zugangsdaten_status = tk.StringVar()
        ttk.Label(anmeldung, textvariable=self.zugangsdaten_status).pack(side="left", padx=5)
        try:
            nami_gespeichert = bool(zugangsdaten_laden())
        except Exception as fehler:
            nami_gespeichert = False
            self.zugangsdaten_status.set(f"Zugangsdatenstatus nicht verfügbar ({type(fehler).__name__}).")
        else:
            self.zugangsdaten_status.set(
                "Zugangsdaten gespeichert; Gültigkeit nicht geprüft." if nami_gespeichert
                else "Keine NaMi-Zugangsdaten gespeichert."
            )

        easy = ttk.LabelFrame(self, text="easyVerein")
        easy.pack(fill="x", padx=12, pady=4)
        self.schluessel_button = ttk.Button(easy, text="API-Schlüssel speichern / ersetzen",
                                             command=self.schluessel_eingeben)
        self.schluessel_button.pack(side="left", padx=5, pady=5)
        self.abgleich_button = ttk.Button(easy, text="Mit easyVerein abgleichen",
                                           command=self.abgleichen, state="disabled")
        self.abgleich_button.pack(side="left", padx=5, pady=5)
        self.vorschau_button = ttk.Button(easy, text="Übertragungsvorschau",
                                           command=self.uebertragungsvorschau, state="disabled")
        self.vorschau_button.pack(side="left", padx=5, pady=5)
        self.schluessel_status = tk.StringVar()
        ttk.Label(easy, textvariable=self.schluessel_status).pack(side="left", padx=5)
        try:
            gespeichert = bool(schluessel_laden())
        except Exception as fehler:
            self.schluessel_status.set(f"Schlüsselstatus nicht verfügbar ({type(fehler).__name__}).")
        else:
            self.schluessel_status.set("Schlüssel gespeichert; Gültigkeit nicht geprüft." if gespeichert
                                       else "Kein API-Schlüssel gespeichert.")

        filterrahmen = ttk.LabelFrame(self, text="Liste filtern")
        filterrahmen.pack(fill="x", padx=12, pady=4)
        self.filter = {}
        for spalte, bezeichnung in enumerate(("Name", "Stufe", "Status", "Beitragsart")):
            ttk.Label(filterrahmen, text=bezeichnung).grid(row=0, column=spalte, padx=5, sticky="w")
            variable = tk.StringVar()
            self.filter[bezeichnung] = variable
            if bezeichnung == "Name":
                feld = ttk.Entry(filterrahmen, textvariable=variable)
            else:
                feld = ttk.Combobox(filterrahmen, textvariable=variable, state="readonly")
                setattr(self, f"auswahl_{bezeichnung}", feld)
            feld.grid(row=1, column=spalte, padx=5, pady=5, sticky="ew")
            filterrahmen.columnconfigure(spalte, weight=1)
            variable.trace_add("write", self.anzeigen)

        rahmen = ttk.Frame(self)
        rahmen.pack(fill="both", expand=True, padx=12, pady=8)
        spalten = ("nummer", "vorname", "nachname", "geburt", "beitrag", "stufe", "easyverein")
        self.tabelle = ttk.Treeview(rahmen, columns=spalten, show="headings")
        self.tabelle.bind("<Control-c>", self.zelle_kopieren)
        self.tabelle.bind("<Control-C>", self.zelle_kopieren)
        for spalte, titel in zip(spalten, ("Mitgliedsnummer", "Vorname", "Nachname",
                                           "Geburtsdatum", "Beitragsart", "Stufe", "easyVerein")):
            self.tabelle.heading(spalte, text=titel)
            self.tabelle.column(spalte, width=140, minwidth=80)
        self.tabelle.column("easyverein", width=210, minwidth=140)
        leiste = ttk.Scrollbar(rahmen, orient="vertical", command=self.tabelle.yview)
        self.tabelle.configure(yscrollcommand=leiste.set)
        self.tabelle.pack(side="left", fill="both", expand=True)
        leiste.pack(side="right", fill="y")
        self.meldung = tk.StringVar(value="Bitte anmelden und Mitglieder laden.")
        ttk.Label(self, textvariable=self.meldung).pack(anchor="w", padx=12, pady=5)
        self.protocol("WM_DELETE_WINDOW", self.schliessen)
        (self.laden if nami_gespeichert else self.zugangsdaten_button).focus_set()
        self.after(100, self.ergebnis_pruefen)
        self.after(100, self.easy_ergebnis_pruefen)

    def zugangsdaten_eingeben(self):
        nummer = simpledialog.askstring("NaMi-Anmeldung", "Mitgliedsnummer eingeben:", parent=self)
        if nummer is None:
            return
        if not nummer.strip():
            messagebox.showwarning("NaMi-Anmeldung", "Die Mitgliedsnummer darf nicht leer sein.")
            return
        passwort = simpledialog.askstring("NaMi-Anmeldung", "Passwort eingeben:", show="*", parent=self)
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
        self.mitglieder = []
        self.easy_status = {}
        self.easy_unzugeordnet = ()
        self.abgleich_button.configure(state="disabled")
        self.vorschau_button.configure(state="disabled")
        self.anzeigen()
        self.zugangsdaten_status.set("Zugangsdaten gespeichert; Gültigkeit nicht geprüft.")
        messagebox.showinfo("NaMi-Anmeldung", "Die Zugangsdaten wurden in Windows gespeichert.")

    def starten(self):
        try:
            zugangsdaten = zugangsdaten_laden()
        except Exception as fehler:
            messagebox.showerror("NaMi-Anmeldung", "Die gespeicherten Zugangsdaten konnten nicht "
                                 f"gelesen werden ({type(fehler).__name__}).")
            return
        if zugangsdaten is None:
            messagebox.showwarning("NaMi-Anmeldung", "Bitte zuerst die NaMi-Zugangsdaten speichern.")
            return
        nummer, passwort = zugangsdaten
        self.mitglieder = []
        self.easy_status = {}
        self.easy_unzugeordnet = ()
        self.anzeigen()
        self.laeuft = True
        self.laden.configure(state="disabled")
        self.zugangsdaten_button.configure(state="disabled")
        self.abgleich_button.configure(state="disabled")
        self.vorschau_button.configure(state="disabled")
        self.schluessel_button.configure(state="disabled")
        self.meldung.set("Mitglieder werden geladen …")
        threading.Thread(target=self.laden_im_hintergrund, args=(nummer, passwort),
                         daemon=True).start()

    def laden_im_hintergrund(self, nummer, passwort):
        try:
            self.ergebnisse.put((mitglieder_laden(nummer, passwort), None))
        except ValidationError as fehler:
            felder = ", ".join(validierungsdetails(fehler.messages)) or "(nicht angegeben)"
            self.ergebnisse.put((None, f"ValidationError\nBetroffene Felder: {felder}"))
        except Exception as fehler:
            self.ergebnisse.put((None, type(fehler).__name__))

    def ergebnis_pruefen(self):
        try:
            mitglieder, fehler = self.ergebnisse.get_nowait()
        except queue.Empty:
            self.after(100, self.ergebnis_pruefen)
            return
        self.laeuft = False
        self.laden.configure(state="normal")
        self.zugangsdaten_button.configure(state="normal")
        self.schluessel_button.configure(state="normal")
        self.vorschau_button.configure(state="normal" if not fehler and mitglieder else "disabled")
        if fehler:
            self.meldung.set("Mitglieder konnten nicht geladen werden.")
            if fehler.startswith("ValidationError\n"):
                messagebox.showerror("NaMi-Validierungsfehler",
                                     f"{fehler}\n\nDie Antwort von NaMi konnte nicht verarbeitet werden.")
            else:
                messagebox.showerror("NaMi-Fehler", f"Anmeldung oder Abruf fehlgeschlagen ({fehler}). "
                                     "Bitte Zugangsdaten, Verbindung und Berechtigungen prüfen.")
        else:
            self.mitglieder = mitglieder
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
        self.after(100, self.ergebnis_pruefen)

    def schluessel_eingeben(self):
        schluessel = simpledialog.askstring("easyVerein", "API-Schlüssel eingeben:",
                                             show="*", parent=self)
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
        self.easy_status = {}
        self.easy_unzugeordnet = ()
        self.anzeigen()
        self.schluessel_status.set("Schlüssel gespeichert; Gültigkeit nicht geprüft.")
        messagebox.showinfo("easyVerein", "Der API-Schlüssel wurde in Windows gespeichert.")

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
        self.easy_status = {}
        self.easy_unzugeordnet = ()
        self.anzeigen()
        self.laeuft = True
        self.laden.configure(state="disabled")
        self.zugangsdaten_button.configure(state="disabled")
        self.abgleich_button.configure(state="disabled")
        self.vorschau_button.configure(state="disabled")
        self.schluessel_button.configure(state="disabled")
        self.meldung.set("easyVerein-Abgleich läuft …")
        threading.Thread(target=self.easy_im_hintergrund, args=(schluessel,), daemon=True).start()

    def easy_im_hintergrund(self, schluessel):
        try:
            self.easy_ergebnisse.put((mitgliedsnummern_laden(schluessel), None, None))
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
        self.laeuft = False
        self.laden.configure(state="normal")
        self.zugangsdaten_button.configure(state="normal")
        self.schluessel_button.configure(state="normal")
        self.abgleich_button.configure(state="normal" if self.mitglieder else "disabled")
        self.vorschau_button.configure(state="normal" if self.mitglieder else "disabled")
        if fehler:
            if http_status == 401:
                self.schluessel_status.set("Schlüssel abgelehnt; bitte ersetzen.")
            self.meldung.set("easyVerein-Abgleich fehlgeschlagen; Ergebnisse nicht verfügbar.")
            messagebox.showerror("easyVerein", fehler)
        else:
            self.easy_status = {
                m.nummer: ergebnis.status.get(m.nummer, "Nein")
                for m in self.mitglieder if m.status.casefold() == "aktiv" and m.nummer
            }
            self.easy_unzugeordnet = ergebnis.unzugeordnete_felder
            if ergebnis.erneuerung_empfohlen:
                self.schluessel_status.set("easyVerein empfiehlt, den Schlüssel zu erneuern.")
            else:
                self.schluessel_status.set("Schlüssel beim letzten Abgleich akzeptiert.")
            self.anzeigen()
            if ergebnis.erneuerung_empfohlen:
                messagebox.showwarning(
                    "easyVerein",
                    "easyVerein empfiehlt die Erneuerung des API-Schlüssels. "
                    "Bitte den Schlüssel bei Bedarf manuell ersetzen."
                )
        self.after(100, self.easy_ergebnis_pruefen)

    def anzeigen(self, *_):
        werte = {name: "" if variable.get() == "Alle" else variable.get()
                 for name, variable in self.filter.items()}
        sichtbar = filtern(self.mitglieder, werte["Name"], werte["Stufe"],
                           werte["Status"], werte["Beitragsart"])
        self.tabelle.delete(*self.tabelle.get_children())
        self.tabellen_mitglieder.clear()
        for m in sichtbar:
            datum = m.geburtsdatum.strftime("%d.%m.%Y") if m.geburtsdatum else ""
            zeile = self.tabelle.insert("", "end", values=(m.nummer, m.vorname, m.nachname,
                                                            datum, m.beitragsart, ", ".join(stufen(m)),
                                                            self.easy_status.get(m.nummer, "Nicht geprüft")
                                                            if m.status.casefold() == "aktiv" else "Nicht geprüft"))
            self.tabellen_mitglieder[zeile] = m
        filter_aktiv = bool(werte["Name"].strip() or werte["Stufe"]
                            or werte["Status"] or werte["Beitragsart"])
        if not filter_aktiv:
            for feld in self.easy_unzugeordnet:
                self.tabelle.insert("", "end", values=(
                    feld.nummer or "(keine Nummer)", "", "", "", "", "",
                    f"Ohne Mitglied (Zuord. {feld.id})",
                ))
        meldung = f"{len(sichtbar)} von {len(self.mitglieder)} Mitgliedern angezeigt."
        if self.easy_unzugeordnet:
            anzahl = len(self.easy_unzugeordnet)
            meldung += (f" {anzahl} Feldzuordnung(en) ohne Mitglied "
                        + ("wegen Filter ausgeblendet." if filter_aktiv else "zusätzlich angezeigt."))
        self.meldung.set(meldung)

    def uebertragungsvorschau(self):
        auswahl = self.tabelle.selection()
        if len(auswahl) != 1 or auswahl[0] not in self.tabellen_mitglieder:
            messagebox.showwarning("Übertragungsvorschau", "Bitte genau ein NaMi-Mitglied auswählen.")
            return
        mitglied = self.tabellen_mitglieder[auswahl[0]]
        def datum(wert):
            return wert.strftime("%d.%m.%Y") if wert else "(fehlt)"
        status = self.easy_status.get(mitglied.nummer, "Nicht geprüft")
        werte = (
            ("DPSG-Mitgliedsnummer", mitglied.nummer),
            ("Vorname", mitglied.vorname),
            ("Nachname", mitglied.nachname),
            ("Geburtsdatum", datum(mitglied.geburtsdatum)),
            ("Eintrittsdatum", datum(mitglied.eintrittsdatum)),
            ("Stufen aus aktiven Tätigkeiten", ", ".join(mitglied.aktive_stufen)),
            ("Straße und Hausnummer", mitglied.strasse),
            ("Postleitzahl", mitglied.plz),
            ("Ort", mitglied.ort),
            ("NaMi-Status", mitglied.status),
            ("easyVerein-Abgleich", status),
        )
        text = "\n".join(f"{name}: {wert or '(fehlt)'}" for name, wert in werte)
        messagebox.showinfo(
            "Übertragungsvorschau – nur lesend",
            f"{text}\n\nDie Übertragung ist noch nicht verfügbar; es werden keine Daten verändert. "
            "Der bisherige easyVerein-Abgleich berücksichtigt nur aktive Mitgliedschaften.",
        )

    def zelle_kopieren(self, _event):
        x, y = self.tabelle.winfo_pointerxy()
        x -= self.tabelle.winfo_rootx()
        y -= self.tabelle.winfo_rooty()
        zeile = self.tabelle.identify_row(y)
        spalte = self.tabelle.identify_column(x)
        if (self.tabelle.identify_region(x, y) != "cell"
                or zeile not in self.tabelle.selection() or not spalte):
            self.meldung.set("Zum Kopieren die Maus über eine Zelle der markierten Zeile halten.")
            return "break"
        wert = self.tabelle.set(zeile, spalte)
        try:
            self.clipboard_clear()
            self.clipboard_append(wert)
        except tk.TclError:
            messagebox.showerror("Kopieren", "Die Zelle konnte nicht in die Zwischenablage kopiert werden.")
            return "break"
        self.meldung.set("Zellinhalt in die Zwischenablage kopiert.")
        return "break"

    def schliessen(self):
        if self.laeuft:
            messagebox.showinfo("Bitte warten", "Der NaMi-Abruf wird noch abgeschlossen.")
            return
        self.destroy()


if __name__ == "__main__":
    Anwendung().mainloop()
