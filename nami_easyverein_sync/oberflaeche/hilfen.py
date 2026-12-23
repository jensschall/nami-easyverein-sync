def widget_im_canvas_sichtbar(canvas, widget):
    canvas.update_idletasks()
    oben = widget.winfo_rooty() - canvas.winfo_rooty()
    unten = oben + widget.winfo_height()
    bounds = canvas.bbox("all")
    if not bounds:
        return
    if (oben < 0 or unten > canvas.winfo_height()) and bounds[3] > bounds[1]:
        ziel = canvas.canvasy(0) + (oben - 8 if oben < 0 else unten - canvas.winfo_height() + 8)
        canvas.yview_moveto(max(0, (ziel - bounds[1]) / (bounds[3] - bounds[1])))
    links = widget.winfo_rootx() - canvas.winfo_rootx()
    rechts = links + widget.winfo_width()
    if (links < 0 or rechts > canvas.winfo_width()) and bounds[2] > bounds[0]:
        ziel = canvas.canvasx(0) + (links - 8 if links < 0 else rechts - canvas.winfo_width() + 8)
        canvas.xview_moveto(max(0, (ziel - bounds[0]) / (bounds[2] - bounds[0])))


def fenstergroesse_an_bildschirm_anpassen(fenster, breite, hoehe, minbreite, minhoehe):
    verfuegbare_breite = max(1, fenster.winfo_screenwidth() - 40)
    verfuegbare_hoehe = max(1, fenster.winfo_screenheight() - 100)
    fenster.geometry(f"{min(breite, verfuegbare_breite)}x{min(hoehe, verfuegbare_hoehe)}")
    fenster.minsize(min(minbreite, verfuegbare_breite), min(minhoehe, verfuegbare_hoehe))
