"""Colores y estilos (rojo, blanco y negro; sin azul ni amarillo)."""
import os
import sys
import tkinter as tk
from tkinter import ttk

FONDO = "#121212"
TARJETA = "#1e1e1e"
BORDE = "#323232"
CAMPO = "#2a2a2a"
TEXTO = "#f2f2f2"
TENUE = "#9c9c9c"
ROJO = "#d32f2f"
ROJO_CLARO = "#e8524f"
ROJO_OSCURO = "#9a1f1c"
VERDE = "#43a85b"
GRIS = "#5c5c5c"

FUENTE = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"
MONO = "Consolas" if sys.platform == "win32" else "DejaVu Sans Mono"


def ruta_recurso(nombre: str) -> str:
    """Archivos que viajan con el programa (íconos)."""
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, nombre)
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), nombre)


def poner_icono(ventana):
    try:
        if sys.platform == "win32":
            ventana.iconbitmap(ruta_recurso("icono.ico"))
        else:
            img = tk.PhotoImage(file=ruta_recurso("icono.png"))
            ventana.iconphoto(True, img)
            ventana._icono = img
    except Exception:
        pass


def aplicar(root: tk.Tk):
    root.configure(bg=FONDO)
    from tkinter import font as tkfont
    for nombre in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        try:
            tkfont.nametofont(nombre).configure(family=FUENTE, size=10)
        except tk.TclError:
            pass
    root.option_add("*TCombobox*Listbox.background", CAMPO)
    root.option_add("*TCombobox*Listbox.foreground", TEXTO)
    root.option_add("*TCombobox*Listbox.selectBackground", ROJO)
    root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
    root.option_add("*Menu.background", TARJETA)
    root.option_add("*Menu.foreground", TEXTO)
    root.option_add("*Menu.activeBackground", ROJO)
    root.option_add("*Menu.activeForeground", "#ffffff")
    est = ttk.Style(root)
    est.theme_use("clam")
    est.configure(".", background=FONDO, foreground=TEXTO, fieldbackground=CAMPO,
                  bordercolor=BORDE, lightcolor=BORDE, darkcolor=BORDE,
                  troughcolor=CAMPO, selectbackground=ROJO, selectforeground="#ffffff",
                  focuscolor=ROJO, insertcolor=TEXTO, font=(FUENTE, 10))
    est.configure("TFrame", background=FONDO)
    est.configure("Tarjeta.TFrame", background=TARJETA)
    est.configure("TLabel", background=FONDO, foreground=TEXTO)
    est.configure("Tarjeta.TLabel", background=TARJETA, foreground=TEXTO)
    est.configure("Tenue.TLabel", background=TARJETA, foreground=TENUE, font=(FUENTE, 9))
    est.configure("Pie.TLabel", background=FONDO, foreground=TENUE, font=(FUENTE, 9))
    est.configure("Titulo.TLabel", background=TARJETA, foreground=TEXTO, font=(FUENTE, 12, "bold"))
    est.configure("Grande.TLabel", background=TARJETA, foreground=TEXTO, font=(MONO, 24, "bold"))
    est.configure("Clave.TLabel", background=TARJETA, foreground=ROJO_CLARO, font=(MONO, 17, "bold"))
    est.configure("Encabezado.TLabel", background=FONDO, foreground=TEXTO, font=(FUENTE, 16, "bold"))
    est.configure("TButton", background=CAMPO, foreground=TEXTO, borderwidth=1,
                  padding=(10, 5), relief="flat")
    est.map("TButton", background=[("pressed", BORDE), ("active", "#383838")],
            foreground=[("disabled", GRIS)])
    est.configure("Rojo.TButton", background=ROJO, foreground="#ffffff",
                  font=(FUENTE, 10, "bold"), padding=(14, 7))
    est.map("Rojo.TButton", background=[("disabled", GRIS), ("pressed", ROJO_OSCURO),
                                        ("active", ROJO_CLARO)],
            foreground=[("disabled", "#e0e0e0")])
    est.configure("Chico.TButton", padding=(6, 2), font=(FUENTE, 9))
    est.configure("Barra.TButton", padding=(6, 3), background=TARJETA)
    est.map("Barra.TButton", background=[("pressed", BORDE), ("active", "#383838")])
    est.configure("TEntry", fieldbackground=CAMPO, foreground=TEXTO, padding=6,
                  insertcolor=TEXTO)
    est.map("TEntry", bordercolor=[("focus", ROJO)], lightcolor=[("focus", ROJO)])
    est.configure("TCombobox", fieldbackground=CAMPO, background=CAMPO, foreground=TEXTO,
                  arrowcolor=TEXTO, padding=4)
    est.map("TCombobox", fieldbackground=[("readonly", CAMPO)],
            foreground=[("readonly", TEXTO)], selectbackground=[("readonly", CAMPO)],
            selectforeground=[("readonly", TEXTO)], bordercolor=[("focus", ROJO)])
    for clase, fondo in (("TCheckbutton", FONDO), ("Tarjeta.TCheckbutton", TARJETA)):
        est.configure(clase, background=fondo, foreground=TEXTO, indicatorbackground=CAMPO,
                      indicatorforeground=TEXTO)
        est.map(clase, background=[("active", fondo)],
                indicatorbackground=[("selected", ROJO), ("active", BORDE)])
    est.configure("TMenubutton", background=TARJETA, foreground=TEXTO, padding=(8, 3),
                  arrowcolor=TEXTO)
    est.map("TMenubutton", background=[("active", "#383838")])
    est.configure("Horizontal.TProgressbar", background=ROJO, troughcolor=CAMPO)
    est.configure("TNotebook", background=FONDO, borderwidth=0)
    est.configure("TNotebook.Tab", background=TARJETA, foreground=TENUE, padding=(12, 5))
    est.map("TNotebook.Tab", background=[("selected", ROJO)],
            foreground=[("selected", "#ffffff")])
    est.configure("TSpinbox", fieldbackground=CAMPO, foreground=TEXTO, arrowcolor=TEXTO)
    est.configure("Treeview", background=CAMPO, fieldbackground=CAMPO, foreground=TEXTO,
                  rowheight=24, borderwidth=0)
    est.map("Treeview", background=[("selected", ROJO)], foreground=[("selected", "#ffffff")])
    est.configure("Treeview.Heading", background=TARJETA, foreground=TEXTO, relief="flat",
                  font=(FUENTE, 9, "bold"))
    est.map("Treeview.Heading", background=[("active", BORDE)])
    est.configure("Vertical.TScrollbar", background=BORDE, troughcolor=CAMPO, arrowcolor=TEXTO,
                  bordercolor=CAMPO, lightcolor=BORDE, darkcolor=BORDE)
    est.map("Vertical.TScrollbar", background=[("active", GRIS)])
    est.configure("Huella.TLabel", background=TARJETA, foreground=TENUE, font=(MONO, 9))
    est.configure("Org.TLabel", background=ROJO, foreground="#ffffff", font=(FUENTE, 9, "bold"),
                  padding=(8, 2))
    est.configure("Candado.TLabel", background=TARJETA, foreground=TENUE, font=(FUENTE, 9))
    return est


def lista(padre, **kw):
    """Listbox con los colores del tema."""
    return tk.Listbox(padre, bg=CAMPO, fg=TEXTO, selectbackground=ROJO,
                      selectforeground="#ffffff", highlightthickness=1,
                      highlightbackground=BORDE, highlightcolor=ROJO, borderwidth=0,
                      activestyle="none", font=(FUENTE, 10), **kw)
