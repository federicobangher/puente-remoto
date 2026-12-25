"""Ventana de transferencia de archivos (como la de TightVNC): este equipo a la
izquierda, el equipo remoto a la derecha, «Enviar >>» y «<< Recibir» en el medio.

Herramienta creada por Federico Bangher.
"""
import os
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from .. import archivos as A
from ..plataforma import abrir_carpeta
from . import tema as T

ESPERA_REMOTA = 15          # segundos sin respuesta del otro equipo


def _iconos(raiz):
    """Íconos chicos dibujados acá (rojo, blanco y negro)."""
    def nuevo():
        return tk.PhotoImage(master=raiz, width=16, height=16)

    def rect(img, color, x0, y0, x1, y1):
        img.put(color, to=(x0, y0, x1, y1))
    carpeta = nuevo()
    rect(carpeta, T.ROJO_OSCURO, 1, 3, 7, 5)
    rect(carpeta, T.ROJO, 1, 5, 15, 14)
    rect(carpeta, T.ROJO_CLARO, 2, 6, 14, 7)
    archivo = nuevo()
    rect(archivo, "#d9d9d9", 3, 1, 13, 15)
    rect(archivo, "#ffffff", 4, 2, 12, 14)
    for y in (5, 8, 11):
        rect(archivo, T.GRIS, 5, y, 11, y + 1)
    unidad = nuevo()
    rect(unidad, "#bdbdbd", 1, 5, 15, 12)
    rect(unidad, T.GRIS, 2, 6, 14, 11)
    rect(unidad, T.ROJO, 11, 8, 13, 10)
    arriba = nuevo()
    for i in range(6):
        rect(arriba, T.ROJO, 7 - i, 2 + i, 9 + i, 3 + i)
    rect(arriba, T.ROJO, 6, 8, 10, 14)
    return {"carpeta": carpeta, "archivo": archivo, "unidad": unidad, "arriba": arriba}


def pedir_texto(padre, titulo, pregunta):
    """Cuadro chico con los colores del programa. Devuelve el texto o None."""
    d = tk.Toplevel(padre)
    d.title(titulo)
    d.configure(bg=T.FONDO)
    d.transient(padre)
    d.resizable(False, False)
    T.poner_icono(d)
    ttk.Label(d, text=pregunta).pack(padx=16, pady=(14, 6), anchor="w")
    var = tk.StringVar()
    e = ttk.Entry(d, textvariable=var, width=40)
    e.pack(padx=16, fill="x")
    r = {"v": None}

    def aceptar(_=None):
        r["v"] = var.get().strip() or None
        d.destroy()
    pie = ttk.Frame(d)
    pie.pack(fill="x", padx=16, pady=12)
    ttk.Button(pie, text="Cancelar", command=d.destroy).pack(side="right", padx=(6, 0))
    ttk.Button(pie, text="Aceptar", style="Rojo.TButton", command=aceptar).pack(side="right")
    e.bind("<Return>", aceptar)
    d.bind("<Escape>", lambda _: d.destroy())
    e.focus_set()
    d.grab_set()
    padre.wait_window(d)
    return r["v"]


class Panel:
    """Un lado de la ventana: ruta, lista y botones."""

    def __init__(self, padre, titulo, iconos, al_abrir, al_subir, al_actualizar, al_nueva):
        self.iconos = iconos
        self.ruta = ""
        self.padre_ruta = None
        self.entradas = []
        self.marco = ttk.Frame(padre)
        ttk.Label(self.marco, text=titulo, font=(T.FUENTE, 10, "bold")).pack(anchor="w")
        self.var_ruta = tk.StringVar(value="Este equipo")
        self.campo = ttk.Entry(self.marco, textvariable=self.var_ruta)
        self.campo.pack(fill="x", pady=(4, 6))
        self.campo.bind("<Return>", lambda e: al_abrir(self.var_ruta.get().strip()))
        cont = ttk.Frame(self.marco)
        cont.pack(fill="both", expand=True)
        self.lista = ttk.Treeview(cont, columns=("tam", "mod"), selectmode="extended", height=16)
        self.lista.heading("#0", text="Nombre", anchor="w")
        self.lista.heading("tam", text="Tamaño", anchor="e")
        self.lista.heading("mod", text="Modificado", anchor="w")
        self.lista.column("#0", width=230, stretch=True)
        self.lista.column("tam", width=90, anchor="e", stretch=False)
        self.lista.column("mod", width=140, stretch=False)
        barra = ttk.Scrollbar(cont, orient="vertical", command=self.lista.yview)
        self.lista.configure(yscrollcommand=barra.set)
        self.lista.pack(side="left", fill="both", expand=True)
        barra.pack(side="right", fill="y")
        self.lista.bind("<Double-1>", lambda e: self._doble(al_abrir, al_subir))
        self.lista.bind("<Return>", lambda e: self._doble(al_abrir, al_subir))
        self.lista.bind("<BackSpace>", lambda e: al_subir())
        botones = ttk.Frame(self.marco)
        botones.pack(fill="x", pady=(6, 0))
        ttk.Button(botones, text="Subir", style="Chico.TButton", command=al_subir).pack(side="left")
        ttk.Button(botones, text="Nueva carpeta", style="Chico.TButton", command=al_nueva).pack(side="left", padx=6)
        ttk.Button(botones, text="Actualizar", style="Chico.TButton", command=al_actualizar).pack(side="left")
        self.lbl_aviso = ttk.Label(self.marco, text="", foreground=T.ROJO_CLARO, wraplength=420)
        self.lbl_aviso.pack(anchor="w", pady=(4, 0))

    def mostrar(self, r):
        self.ruta = r.get("ruta", "")
        self.padre_ruta = r.get("padre")
        self.entradas = [e for e in r.get("entradas", []) if isinstance(e, dict)]
        self.var_ruta.set(self.ruta or "Este equipo")
        self.lista.delete(*self.lista.get_children())
        if self.ruta:
            self.lista.insert("", "end", iid="..", text="  ..", image=self.iconos["arriba"], values=("", ""))
        for i, e in enumerate(self.entradas):
            nombre = str(e.get("n", ""))
            if e.get("d"):
                icono = self.iconos["unidad" if not self.ruta and e.get("r") == nombre else "carpeta"]
                tam = "<Carpeta>" if self.ruta else ""
            else:
                icono, tam = self.iconos["archivo"], _tamano(e.get("t"))
            mod = _fecha(e.get("m"))
            self.lista.insert("", "end", iid=str(i), text="  " + nombre, image=icono, values=(tam, mod))
        aviso = r.get("error") or ("Se muestran los primeros 10.000 elementos" if r.get("truncado") else "")
        self.lbl_aviso.configure(text=aviso)

    def aviso(self, texto):
        self.lbl_aviso.configure(text=texto)

    def seleccion(self):
        return [self.entradas[int(i)] for i in self.lista.selection() if i != ".."]

    def _doble(self, al_abrir, al_subir):
        sel = self.lista.focus()
        if sel == "..":
            al_subir()
        elif sel:
            e = self.entradas[int(sel)]
            if e.get("d"):
                al_abrir(e.get("r") or self.unir(e["n"]))

    def unir(self, nombre):
        r = self.ruta
        if not r:
            return nombre
        sep = "\\" if ("\\" in r or (len(r) >= 2 and r[1] == ":")) else "/"
        return r + nombre if r.endswith(("\\", "/")) else r + sep + nombre


def _tamano(valor):
    try:
        return A.tamano_legible(max(0, int(valor or 0)))
    except (TypeError, ValueError, OverflowError):
        return ""


def _fecha(valor):
    """Fecha de modificación; un archivo con una fecha rara (anterior a 1970, o
    inválida) no tiene que romper toda la lista."""
    try:
        return time.strftime("%d/%m/%Y %H:%M", time.localtime(float(valor))) if valor else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


class VentanaTransferencia(tk.Toplevel):
    def __init__(self, visor, sesion, en_ui):
        super().__init__(visor)
        # atada al visor: siempre queda encima de él (también en pantalla completa)
        # y se minimiza junto con él, así no queda escondida detrás
        self.transient(visor)
        self.visor = visor
        self.sesion = sesion
        self.en_ui = en_ui
        self.title(f"Transferencia de archivos · {sesion.nombre}")
        self.configure(bg=T.FONDO)
        self.minsize(900, 520)
        T.poner_icono(self)
        self.iconos = _iconos(self)
        self._esperando = None          # (pedido, momento) del último listado remoto
        self._subidas_pendientes = 0
        self._recibiendo = False
        self._pedido_local = 0
        self._construir()
        sesion.al_lista = lambda r: en_ui(lambda: self._lista_remota(r))
        sesion.al_bajada = lambda ok, m, ruta: en_ui(lambda: self._resultado_bajada(ok, m, ruta))
        sesion.al_progreso_bajada = lambda n, r, t: en_ui(lambda: self._progreso("Recibiendo", n, r, t))
        self.protocol("WM_DELETE_WINDOW", self.cerrar)
        self.abrir_local("")
        self.abrir_remoto("")
        self.after(1000, self._vigilar)

    # ------------------------------------------------------------ armado
    def _construir(self):
        cuerpo = ttk.Frame(self)
        cuerpo.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        cuerpo.columnconfigure(0, weight=1)
        cuerpo.columnconfigure(2, weight=1)
        cuerpo.rowconfigure(0, weight=1)
        self.local = Panel(cuerpo, "Este equipo", self.iconos, self.abrir_local, self.subir_local,
                           lambda: self.abrir_local(self.local.ruta), self.nueva_local)
        self.local.marco.grid(row=0, column=0, sticky="nsew")
        medio = ttk.Frame(cuerpo)
        medio.grid(row=0, column=1, padx=10)
        self.btn_enviar = ttk.Button(medio, text="Enviar  >>", style="Rojo.TButton", command=self.enviar)
        self.btn_enviar.pack(pady=(0, 10), fill="x")
        self.btn_recibir = ttk.Button(medio, text="<<  Recibir", style="Rojo.TButton", command=self.recibir)
        self.btn_recibir.pack(fill="x")
        self.remoto = Panel(cuerpo, f"Equipo remoto · {self.sesion.nombre}", self.iconos, self.abrir_remoto,
                            self.subir_remoto, lambda: self.abrir_remoto(self.remoto.ruta), self.nueva_remota)
        self.remoto.marco.grid(row=0, column=2, sticky="nsew")
        pie = ttk.Frame(self)
        pie.pack(fill="x", padx=12, pady=(0, 12))
        self.lbl_estado = ttk.Label(pie, text="Elegí archivos y tocá «Enviar >>» o «<< Recibir».",
                                    style="Pie.TLabel")
        self.lbl_estado.pack(side="left")
        ttk.Button(pie, text="Cerrar", command=self.cerrar).pack(side="right")
        self.btn_cancelar = ttk.Button(pie, text="Cancelar", command=self.cancelar, state="disabled")
        self.btn_cancelar.pack(side="right", padx=6)
        self.barra = ttk.Progressbar(pie, length=240, maximum=1000)
        self.barra.pack(side="right", padx=6)

    # ------------------------------------------------------------ este equipo
    def abrir_local(self, ruta):
        """En otro hilo: un disco que tarda en despertar o una unidad de red
        desconectada no congela el visor."""
        if ruta == "Este equipo":
            ruta = ""
        self._pedido_local += 1
        pedido = self._pedido_local
        self.local.aviso("Cargando…")

        def trabajo():
            r = A.listar(ruta)
            self.en_ui(lambda: self._lista_local(pedido, r))
        threading.Thread(target=trabajo, daemon=True, name="transferencia-local").start()

    def _lista_local(self, pedido, r):
        if pedido == self._pedido_local and self.winfo_exists():
            self.local.mostrar(r)

    def subir_local(self):
        if self.local.ruta:
            self.abrir_local(self.local.padre_ruta or "")

    def nueva_local(self):
        if not self.local.ruta:
            self.local.aviso("Abrí primero una carpeta")
            return
        nombre = pedir_texto(self, "Nueva carpeta", "Nombre de la carpeta nueva en este equipo:")
        if nombre:
            error = A.crear_carpeta(self.local.ruta, nombre)
            self.abrir_local(self.local.ruta)
            if error:
                self.local.aviso(error)

    # ------------------------------------------------------------ equipo remoto
    def abrir_remoto(self, ruta):
        if ruta == "Este equipo":
            ruta = ""
        if not self.sesion.permisos.get("archivos"):
            self.remoto.aviso("El otro equipo no permite transferir archivos")
            return
        self.remoto.aviso("Cargando…")
        self._esperando = (self.sesion.listar_remoto(ruta), time.monotonic())

    def subir_remoto(self):
        if self.remoto.ruta:
            self.abrir_remoto(self.remoto.padre_ruta or "")

    def nueva_remota(self):
        if not self.remoto.ruta:
            self.remoto.aviso("Abrí primero una carpeta del equipo remoto")
            return
        nombre = pedir_texto(self, "Nueva carpeta", "Nombre de la carpeta nueva en el equipo remoto:")
        if nombre:
            self._esperando = (self.sesion.crear_carpeta_remota(self.remoto.ruta, nombre), time.monotonic())

    def _lista_remota(self, r):
        if self._esperando and r.get("pedido") == self._esperando[0]:
            self._esperando = None
        if r.get("ruta") == "" and r.get("error") and self.remoto.ruta:
            self.remoto.aviso(r["error"])          # sin permiso: se mantiene lo que había
            return
        self.remoto.mostrar(r)

    def _vigilar(self):
        if not self.winfo_exists():
            return
        if self._esperando and time.monotonic() - self._esperando[1] > ESPERA_REMOTA:
            self._esperando = None
            self.remoto.aviso("El otro equipo no respondió")
        self.after(1000, self._vigilar)

    # ------------------------------------------------------------ transferir
    def enviar(self):
        sel = self.local.seleccion()
        archivos = [os.path.join(self.local.ruta, e["n"]) for e in sel if not e.get("d")]
        if not self.remoto.ruta:
            messagebox.showinfo("Puente Remoto", "Abrí la carpeta del equipo remoto donde querés dejar los archivos.",
                                parent=self)
            return
        if not archivos:
            messagebox.showinfo("Puente Remoto", "Elegí uno o más archivos de este equipo (a la izquierda). "
                                "Las carpetas completas no se envían: abrila y elegí los archivos.", parent=self)
            return
        self._subidas_pendientes += len(archivos)
        self.btn_cancelar.state(["!disabled"])
        self._estado(f"Enviando {len(archivos)} archivo(s) a {self.remoto.ruta}…")
        self.sesion.enviar_archivos(archivos, self.remoto.ruta)

    def recibir(self):
        sel = self.remoto.seleccion()
        archivos = [self.remoto.unir(e["n"]) for e in sel if not e.get("d")]
        if not self.local.ruta:
            messagebox.showinfo("Puente Remoto", "Abrí la carpeta de este equipo donde querés guardar los archivos.",
                                parent=self)
            return
        if not archivos:
            messagebox.showinfo("Puente Remoto", "Elegí uno o más archivos del equipo remoto (a la derecha). "
                                "Las carpetas completas no se reciben: abrila y elegí los archivos.", parent=self)
            return
        self._recibiendo = True
        self.btn_cancelar.state(["!disabled"])
        self._estado(f"Recibiendo {len(archivos)} archivo(s) en {self.local.ruta}…")
        self._por_recibir = len(archivos)
        self.sesion.bajar_archivos(archivos, self.local.ruta)

    def cancelar(self):
        if self._recibiendo:
            self.sesion.cancelar_bajada()
            self._recibiendo = False
        if self._subidas_pendientes:
            self.sesion.cancelar_envio()
            self._subidas_pendientes = 0
            self._estado("Envío cancelado: el otro equipo borra lo que llegó a medias")
        self.btn_cancelar.state(["disabled"])
        self.barra["value"] = 0

    # llamados desde la ventana del visor (envíos) y desde la sesión (recepciones)
    def progreso_envio(self, nombre, enviado, total):
        self._progreso("Enviando", nombre, enviado, total)

    def resultado_envio(self, ok, mensaje):
        self._subidas_pendientes = max(0, self._subidas_pendientes - 1)
        self._estado(f"✔ Enviado: {mensaje}" if ok else f"✖ {mensaje}")
        if self._subidas_pendientes == 0:
            if not self._recibiendo:
                self.btn_cancelar.state(["disabled"])
            if self.remoto.ruta:
                self.abrir_remoto(self.remoto.ruta)

    def _resultado_bajada(self, ok, mensaje, ruta):
        self._por_recibir = max(0, getattr(self, "_por_recibir", 1) - 1)
        if ok:
            self._estado(f"✔ Recibido: {mensaje}")
            self.lbl_estado.bind("<Button-1>", lambda e: abrir_carpeta(os.path.dirname(ruta)))
        else:
            self._estado(f"✖ {mensaje}")
        if self._por_recibir == 0 or not ok and mensaje == "Recepción cancelada":
            self._recibiendo = False
            self.btn_cancelar.state(["disabled"])
            if self.local.ruta:
                self.abrir_local(self.local.ruta)

    def _progreso(self, accion, nombre, hecho, total):
        self.barra["value"] = 1000 * hecho / max(1, total)
        self._estado(f"{accion} {nombre}… {A.tamano_legible(hecho)} de {A.tamano_legible(total)}")

    def _estado(self, texto):
        self.lbl_estado.configure(text=texto[:140])

    def permisos(self, p):
        if not p.get("archivos"):
            self.remoto.aviso("El otro equipo dejó de permitir la transferencia de archivos")

    def cerrar(self):
        if self._recibiendo:
            self.sesion.cancelar_bajada()
        self.sesion.al_lista = self.sesion.al_bajada = self.sesion.al_progreso_bajada = None
        self.visor.transferencia = None
        self.destroy()
