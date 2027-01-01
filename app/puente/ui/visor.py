"""Ventana que muestra la pantalla remota y manda mouse y teclado."""
import logging
import os
import queue
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from .. import VERSION
from ..pantalla import CALIDADES
from ..plataforma import BLOQUEOS, abrir_carpeta, carpeta_capturas, estado_bloqueos
from . import tema as T
from .transferencia import VentanaTransferencia

log = logging.getLogger("puente.visor")
NOMBRES_CALIDAD = {"auto": "Automática", "alta": "Alta", "media": "Media", "baja": "Baja"}

# Tk en Windows entrega el código de tecla virtual (VK) en event.keycode.
VK_POR_NOMBRE = {
    "Control_R": 0xA3, "Alt_R": 0xA5, "ISO_Level3_Shift": 0xA5, "Shift_R": 0xA1,
    "Control_L": 0x11, "Alt_L": 0x12, "Shift_L": 0x10, "Win_L": 0x5B, "Win_R": 0x5C,
    "Super_L": 0x5B, "Super_R": 0x5C, "App": 0x5D, "Menu": 0x5D,
    "Return": 0x0D, "BackSpace": 0x08, "Tab": 0x09, "Escape": 0x1B, "space": 0x20,
    "Prior": 0x21, "Next": 0x22, "End": 0x23, "Home": 0x24, "Left": 0x25, "Up": 0x26,
    "Right": 0x27, "Down": 0x28, "Insert": 0x2D, "Delete": 0x2E, "Print": 0x2C,
    "Caps_Lock": 0x14, "Num_Lock": 0x90, "Scroll_Lock": 0x91, "Pause": 0x13,
}
for _i in range(1, 13):
    VK_POR_NOMBRE[f"F{_i}"] = 0x6F + _i

COMBOS = [
    ("Ctrl + Shift + Esc (Administrador de tareas)", [0x11, 0x10, 0x1B]),
    ("Tecla Windows", [0x5B]),
    ("Alt + Tab", [0x12, 0x09]),
    ("Windows + D (mostrar escritorio)", [0x5B, 0x44]),
    ("Windows + R (ejecutar)", [0x5B, 0x52]),
    ("Windows + E (explorador)", [0x5B, 0x45]),
    ("Alt + F4", [0x12, 0x73]),
    ("Impr Pant", [0x2C]),
]


class Ayuda:
    """Cartelito que aparece al dejar el mouse sobre un botón."""

    def __init__(self, widget, texto):
        self.widget, self.texto, self.ventana, self._espera = widget, texto, None, None
        widget.bind("<Enter>", self._programar, add="+")
        widget.bind("<Leave>", self._ocultar, add="+")
        widget.bind("<ButtonPress>", self._ocultar, add="+")

    def _programar(self, _e=None):
        self._ocultar()
        self._espera = self.widget.after(500, self._mostrar)

    def _mostrar(self):
        self._espera = None
        w = self.widget
        v = tk.Toplevel(w)
        v.overrideredirect(True)
        v.attributes("-topmost", True)
        tk.Label(v, text=self.texto, bg="#ffffff", fg="#000000", font=(T.FUENTE, 9),
                 padx=6, pady=2, relief="solid", bd=1).pack()
        v.geometry(f"+{w.winfo_rootx()}+{w.winfo_rooty() + w.winfo_height() + 4}")
        self.ventana = v

    def _ocultar(self, _e=None):
        if self._espera is not None:
            self.widget.after_cancel(self._espera)
            self._espera = None
        if self.ventana is not None:
            try:
                self.ventana.destroy()
            except tk.TclError:
                pass
            self.ventana = None


def vk_de(keysym: str, keycode: int, windows: bool = sys.platform == "win32") -> int:
    if keysym in ("Control_R", "Alt_R", "Shift_R", "ISO_Level3_Shift"):
        return VK_POR_NOMBRE[keysym]
    if windows and 0 < keycode < 256:
        return keycode
    if keysym in VK_POR_NOMBRE:
        return VK_POR_NOMBRE[keysym]
    if len(keysym) == 1 and keysym.isalnum():
        return ord(keysym.upper())
    return 0


def vk_de_evento(ev) -> int:
    return vk_de(ev.keysym, ev.keycode)


# Shift, Ctrl y Alt: cada uno con su versión genérica, izquierda y derecha
FAMILIAS = ({0x10, 0xA0, 0xA1}, {0x11, 0xA2, 0xA3}, {0x12, 0xA4, 0xA5})
VK_BLOQUEO = set(BLOQUEOS.values())


class Teclado:
    """Traduce las teclas del visor a lo que se manda al otro equipo.

    - Windows avisa "Shift derecho apretado" pero al soltarlo dice "Shift
      izquierdo": el otro equipo se quedaba con el Shift derecho apretado (todo
      en mayúscula). Al soltar un Shift, Ctrl o Alt se suelta el que estaba
      apretado de esa familia.
    - Bloq Mayús, Bloq Num y Bloq Despl no se reenvían como teclas: se manda cómo
      quedaron las luces acá y el otro equipo se iguala. Así nunca se desfasan.
    - La tecla Fn de las notebooks (y teclas sin código) no se manda.
    """

    def __init__(self, enviar, bloqueos_locales=None, igualar=None):
        self.enviar = enviar                    # enviar(vk, abajo)
        self.bloqueos_locales = bloqueos_locales
        self.igualar = igualar                  # None: el otro equipo no lo entiende (versión vieja)
        self.abajo = set()

    def evento(self, abajo: bool, keysym: str, keycode: int, windows: bool = sys.platform == "win32"):
        vk = vk_de(keysym, keycode, windows)
        if not vk or vk == 0xFF:
            return
        if vk in VK_BLOQUEO and self.sincronizar():
            return
        if abajo:
            self.abajo.add(vk)
            self.enviar(vk, True)
            return
        familia = next((f for f in FAMILIAS if vk in f), None)
        sueltas = [v for v in self.abajo if v in familia] if familia else []
        for v in sueltas or [vk]:
            self.abajo.discard(v)
            self.enviar(v, False)

    def sincronizar(self) -> bool:
        """Manda cómo están las luces de este teclado. False si no se puede."""
        if self.igualar is None or self.bloqueos_locales is None:
            return False
        estado = self.bloqueos_locales()
        if estado is None:
            return False
        self.igualar(estado)
        return True

    def soltar_todo(self):
        for v in list(self.abajo):
            self.enviar(v, False)
        self.abajo.clear()


class VentanaVisor(tk.Toplevel):
    def __init__(self, app, sesion, cfg, reconexion=None, geometria=None):
        super().__init__(app.root)
        self.app = app
        self.reconexion = reconexion            # (destino, contraseña) sólo en memoria
        self.sesion = sesion
        self.cfg = cfg
        self.title(f"{sesion.nombre} — Puente Remoto")
        T.poner_icono(self)
        self.configure(bg="#000000")
        ancho = min(1400, int(self.winfo_screenwidth() * 0.8))
        alto = min(900, int(self.winfo_screenheight() * 0.8))
        self.geometry(geometria or f"{ancho}x{alto}")
        self.minsize(640, 400)
        self._cola = queue.Queue()
        self._foto = None
        self._tam_mostrado = (1, 1)
        self._origen = (0, 0)
        self._mouse_dentro = False
        self._dibujo_ms = 0.0
        self._diag = None
        self._mov_pendiente = None
        self.teclado = Teclado(sesion.tecla, estado_bloqueos,
                               sesion.igualar_bloqueos if sesion.entiende_bloqueos() else None)
        self._cerrando = False
        self._pantalla_completa = False
        self._resize_id = None
        self._ult_tam_pedido = None
        self._stats = (time.monotonic(), 0, 0)
        self._clip_local = self._leer_clip()
        self._clip_remoto = None
        self._ult_clip = 0
        self.transferencia = None
        self._construir()
        sesion.al_permisos = lambda p: self._cola.put(lambda: self._aplicar_permisos(p))
        sesion.al_aviso = lambda a: self._cola.put(lambda: self._aplicar_aviso(a))
        sesion.al_portapapeles = lambda t: self._cola.put(lambda: self._poner_clip(t))
        sesion.al_archivo = lambda ok, m: self._cola.put(lambda: self._resultado_archivo(ok, m))
        sesion.al_progreso = lambda n, e, t: self._cola.put(lambda: self._progreso(n, e, t))
        sesion.al_fin = lambda motivo: self._cola.put(lambda: self._fin(motivo))
        self.protocol("WM_DELETE_WINDOW", self.cerrar)
        sesion.iniciar()
        self._aplicar_permisos(sesion.permisos)
        self.after(50, self._pedir_tamano)
        self.after(10, self._tick)
        self.focus_force()
        self.lienzo.focus_set()

    # ------------------------------------------------------------ interfaz
    def _construir(self):
        barra = tk.Frame(self, bg=T.TARJETA, height=40)
        barra.pack(side="top", fill="x")
        ttk.Button(barra, text="Desconectar", style="Rojo.TButton",
                   command=self.cerrar).pack(side="right", padx=8, pady=4)
        self.lbl_estado = tk.Label(barra, text="Conectando…", fg=T.TENUE, bg=T.TARJETA,
                                   font=(T.FUENTE, 9))
        self.lbl_estado.pack(side="right", padx=8)
        self.lbl_modo = tk.Label(barra, text="", fg="#ffffff", bg=T.ROJO_OSCURO, font=(T.FUENTE, 9, "bold"))
        tk.Label(barra, text="●", fg=T.ROJO, bg=T.TARJETA, font=(T.FUENTE, 12)).pack(side="left", padx=(10, 4))

        opciones = ["Todos los monitores"] + [
            f"Monitor {i} · {m.get('w')}×{m.get('h')}"
            for i, m in enumerate(self.sesion.monitores[1:], start=1)]
        self.var_monitor = tk.StringVar(value=opciones[1] if len(opciones) > 1 else opciones[0])
        self._opciones_mon = opciones
        cb = ttk.Combobox(barra, textvariable=self.var_monitor, values=opciones,
                          state="readonly", width=20)
        cb.pack(side="left", padx=4, pady=5)
        cb.bind("<<ComboboxSelected>>", lambda e: self._cambiar_params())

        self.var_calidad = tk.StringVar(value=NOMBRES_CALIDAD.get(self.cfg["calidad"], "Automática"))
        cbq = ttk.Combobox(barra, textvariable=self.var_calidad, values=list(NOMBRES_CALIDAD.values()),
                           state="readonly", width=10)
        cbq.pack(side="left", padx=4)
        cbq.bind("<<ComboboxSelected>>", lambda e: self._cambiar_params())

        mb = ttk.Menubutton(barra, text="Más", width=6)
        menu = tk.Menu(mb, tearoff=False)
        teclas = tk.Menu(menu, tearoff=False)
        for texto, vks in COMBOS:
            teclas.add_command(label=texto, command=lambda v=vks: self._combo(v))
        teclas.add_separator()
        teclas.add_command(label="Ctrl + Alt + Supr: Windows no lo permite (usá Ctrl+Shift+Esc)",
                           state="disabled")
        menu.add_cascade(label="Enviar teclas", menu=teclas)
        menu.add_command(label="Guardar captura de pantalla", command=self._guardar_captura)
        self.var_clip = tk.BooleanVar(value=True)
        menu.add_checkbutton(label="Compartir portapapeles", variable=self.var_clip)
        menu.add_separator()
        menu.add_command(label="Diagnóstico de la conexión", command=self._abrir_diagnostico)
        self._menu = menu
        mb["menu"] = menu
        mb.pack(side="left", padx=4)
        self.btn_archivos = ttk.Button(barra, text="Archivos", style="Barra.TButton",
                                       command=self._abrir_transferencia)
        self.btn_archivos.pack(side="left", padx=4)
        self.btn_pc = ttk.Button(barra, text="Completa", style="Barra.TButton",
                                 command=self._alternar_pantalla_completa)
        self.btn_pc.pack(side="left", padx=4)
        # Botón con cuatro cuadraditos blancos: abre el menú Inicio del equipo remoto
        self._img_inicio = tk.PhotoImage(width=18, height=18)
        for x0 in (1, 10):
            for y0 in (1, 10):
                self._img_inicio.put("#ffffff", to=(x0, y0, x0 + 7, y0 + 7))
        self.btn_inicio = ttk.Button(barra, image=self._img_inicio, style="Barra.TButton",
                                     command=self._menu_inicio)
        self.btn_inicio.pack(side="left", padx=4)
        Ayuda(self.btn_inicio, "Abrir el menú Inicio del equipo remoto")

        info = tk.Frame(self, bg=T.FONDO)
        info.pack(side="bottom", fill="x")
        tk.Label(info, text=f"🔒  Cifrado de punta a punta · {self.sesion.nombre} · ID "
                            f"{self.sesion.id_remoto or '—'} · huella {self.sesion.huella}",
                 fg=T.TENUE, bg=T.FONDO, font=(T.FUENTE, 8)).pack(side="left", padx=10, pady=2)
        self.marco_bloqueo = tk.Frame(self, bg=T.ROJO_OSCURO)
        tk.Label(self.marco_bloqueo, bg=T.ROJO_OSCURO, fg="#ffffff", font=(T.FUENTE, 9, "bold"),
                 justify="left", wraplength=1100,
                 text="⚠  Windows no deja controlar la ventana activa del otro equipo: es un programa "
                      "abierto como administrador (por ejemplo un instalador). Pedile a la otra persona que "
                      "toque «Reiniciar como administrador» en el cartel rojo o en el ícono junto al reloj. "
                      "La conexión se recupera sola."
                 ).pack(side="left", padx=10, pady=5)
        self.marco_progreso = tk.Frame(self, bg=T.TARJETA)
        self.lbl_progreso = tk.Label(self.marco_progreso, text="", fg=T.TEXTO, bg=T.TARJETA,
                                     font=(T.FUENTE, 9))
        self.lbl_progreso.pack(side="left", padx=10)
        self.barra_progreso = ttk.Progressbar(self.marco_progreso, length=260, maximum=1000)
        self.barra_progreso.pack(side="left", padx=6, pady=4)

        self.lienzo = tk.Canvas(self, bg="#000000", highlightthickness=0, cursor="arrow",
                                takefocus=True)
        self.lienzo.pack(side="top", fill="both", expand=True)
        self.item_img = self.lienzo.create_image(0, 0, anchor="nw")
        self.item_cursor = self.lienzo.create_oval(0, 0, 0, 0, outline=T.ROJO, width=2,
                                                   state="hidden")
        self.item_texto = self.lienzo.create_text(20, 20, anchor="nw", fill=T.TENUE,
                                                  text="Esperando imagen…", font=(T.FUENTE, 12))
        lz = self.lienzo
        lz.bind("<Configure>", self._al_redimensionar)
        lz.bind("<Motion>", self._al_mover)
        for b in (1, 2, 3):
            lz.bind(f"<ButtonPress-{b}>", lambda e, b=b: self._al_boton(e, b, True))
            lz.bind(f"<ButtonRelease-{b}>", lambda e, b=b: self._al_boton(e, b, False))
        lz.bind("<MouseWheel>", self._al_rueda)
        lz.bind("<Button-4>", lambda e: self._rueda_linux(e, 120))
        lz.bind("<Button-5>", lambda e: self._rueda_linux(e, -120))
        lz.bind("<KeyPress>", self._al_tecla_abajo)
        lz.bind("<KeyRelease>", self._al_tecla_arriba)
        lz.bind("<Enter>", self._al_entrar)
        lz.bind("<Leave>", self._al_salir)
        lz.bind("<FocusOut>", lambda e: self._soltar_teclas())
        lz.bind("<FocusIn>", lambda e: self.teclado.sincronizar())

    # ------------------------------------------------------------ bucle
    def _tick(self):
        if self._cerrando:
            return
        try:
            while True:
                self._cola.get_nowait()()
                if self._cerrando:
                    return
        except queue.Empty:
            pass
        self._dibujar()
        ahora = time.monotonic()
        if ahora - self._ult_clip > 1.0:
            self._ult_clip = ahora
            self._revisar_clip()
            self._actualizar_stats()
        self.after(10, self._tick)

    def _dibujar(self):
        datos = self.sesion.tomar_para_dibujar()
        if datos is None:
            return
        t0 = time.monotonic()
        try:
            self._dibujar_datos(datos)
        finally:
            self._dibujo_ms = 0.9 * self._dibujo_ms + 0.1 * (time.monotonic() - t0) * 1000

    def _dibujar_datos(self, datos):
        trozo, zona, tam, cursor = datos
        cw = max(1, self.lienzo.winfo_width())
        ch = max(1, self.lienzo.winfo_height())
        completo = zona == (0, 0) + tam
        if tam[0] > cw or tam[1] > ch:
            # más grande que la ventana (por ejemplo, justo después de achicarla): se achica acá
            if not completo:
                with self.sesion.lock_imagen:
                    trozo = self.sesion.decod.imagen.copy()
                completo = True
            f = min(cw / tam[0], ch / tam[1])
            trozo = trozo.resize((max(1, int(tam[0] * f)), max(1, int(tam[1] * f))), Image.BILINEAR)
            tam = trozo.size
        if self._foto is None or (self._foto.width(), self._foto.height()) != tam:
            if not completo:
                with self.sesion.lock_imagen:
                    trozo = self.sesion.decod.imagen.copy()
            self._foto = ImageTk.PhotoImage(trozo)
            self.lienzo.itemconfigure(self.item_img, image=self._foto)
        elif completo:
            self._foto.paste(trozo)
        else:
            # sólo la parte que cambió: copiar la imagen entera a la ventana es lo más lento
            parche = ImageTk.PhotoImage(trozo)
            self.tk.call(str(self._foto), "copy", str(parche), "-to", zona[0], zona[1])
            del parche
        w, h = tam
        ox, oy = (cw - w) // 2, (ch - h) // 2
        if self._origen != (ox, oy) or self._tam_mostrado != (w, h):
            self._origen, self._tam_mostrado = (ox, oy), (w, h)
            self.lienzo.coords(self.item_img, ox, oy)
        self.lienzo.itemconfigure(self.item_texto, state="hidden")
        if cursor and not (self._mouse_dentro and self.sesion.permisos.get("control")):
            # con el mouse propio sobre la imagen se ve tu flecha, que no tiene demora:
            # el círculo (que llega con cada imagen) se esconde para que no "tironee"
            cx, cy = ox + cursor[0] * w, oy + cursor[1] * h
            self.lienzo.coords(self.item_cursor, cx - 4, cy - 4, cx + 4, cy + 4)
            self.lienzo.itemconfigure(self.item_cursor, state="normal")
            self.lienzo.tag_raise(self.item_cursor)
        else:
            self.lienzo.itemconfigure(self.item_cursor, state="hidden")

    def _actualizar_stats(self):
        t0, c0, b0 = self._stats
        ahora = time.monotonic()
        c, b = self.sesion.cuadros, self.sesion.canal.bytes_rx
        dt = max(0.001, ahora - t0)
        fps = (c - c0) / dt
        kbs = (b - b0) / dt / 1024
        velocidad = f"{kbs / 1024:.1f} MB/s" if kbs > 1024 else f"{kbs:.0f} KB/s"
        remota = self.sesion.estad_remota
        texto = f"{fps:.0f} fps · {velocidad}"
        if remota.get("rtt_ms"):
            texto += f" · {remota['rtt_ms']} ms"
        sin_imagen = ahora - self.sesion.ultimo_cuadro
        if sin_imagen > 4 and self.sesion.activo:
            texto = f"sin imagen hace {int(sin_imagen)} s"
        self.lbl_estado.configure(text=texto)
        self._stats = (ahora, c, b)
        protegida = remota.get("captura_ok") is False
        if protegida:
            self.lienzo.itemconfigure(self.item_texto, state="normal", fill="#ffffff",
                                      width=max(200, self.lienzo.winfo_width() - 40),
                                      text="La pantalla del otro equipo está protegida (pantalla de bloqueo, "
                                           "ventana de permisos de Windows o monitor apagado).\n"
                                           "La conexión sigue activa: la imagen vuelve sola.")
            self.lienzo.tag_raise(self.item_texto)
        elif self._tam_mostrado != (1, 1):
            self.lienzo.itemconfigure(self.item_texto, state="hidden")
        if self._diag is not None:
            self._refrescar_diagnostico()

    # ------------------------------------------------------------ diagnóstico
    def _texto_diagnostico(self):
        s, r = self.sesion, self.sesion.estad_remota
        lineas = [
            f"Puente Remoto {VERSION} · conectado a {s.nombre} (ID {s.id_remoto or '—'})",
            "",
            "ESTE EQUIPO (el que controla)",
            f"  Imagen mostrada: {self._tam_mostrado[0]}×{self._tam_mostrado[1]}",
            f"  Descomprimir: {s.decod_ms:.1f} ms por imagen · dibujar: {self._dibujo_ms:.1f} ms",
            f"  Recibido: {s.canal.bytes_rx / 1048576:.1f} MB en {s.cuadros} imágenes",
            "",
            "EL OTRO EQUIPO (el controlado)",
        ]
        if not r:
            lineas.append("  (todavía sin datos; si no aparecen en unos segundos, el otro equipo "
                          "tiene una versión anterior a la 2.6)")
        else:
            lineas += [
                f"  Captura de pantalla: {r.get('captura_ms', 0)} ms · preparar imagen: {r.get('prep_ms', 0)} ms",
                f"  Calidad: {r.get('calidad')} · objetivo: {r.get('fps_obj')} imágenes por segundo",
                f"  Demora de la red: {r.get('rtt_ms')} ms (mínima {r.get('rtt_min_ms')} ms)",
                f"  Velocidad que entrega la red: {r.get('red_kbs')} KB/s",
                f"  En camino: {r.get('en_vuelo')} imágenes ({r.get('en_vuelo_kb')} KB)",
                f"  Pantalla: {'se captura bien' if r.get('captura_ok', True) else 'PROTEGIDA (bloqueo/UAC/apagada)'}",
            ]
            limite = []
            if r.get("captura_ms", 0) > 35:
                limite.append("la captura de pantalla del otro equipo es lenta")
            if r.get("rtt_ms", 0) - r.get("rtt_min_ms", 0) > 120:
                limite.append("la red se satura (se baja la calidad sola)")
            if s.decod_ms + self._dibujo_ms > 30:
                limite.append("este equipo tarda en mostrar la imagen")
            lineas += ["", "Qué limita ahora: " + ("; ".join(limite) if limite else "nada (va bien)")]
        return "\n".join(lineas)

    def _abrir_diagnostico(self):
        if self._diag is not None and self._diag.winfo_exists():
            self._diag.lift()
            return
        v = tk.Toplevel(self)
        v.title("Diagnóstico de la conexión")
        v.configure(bg=T.FONDO)
        T.poner_icono(v)
        self._diag_txt = tk.Text(v, width=78, height=18, bg=T.TARJETA, fg=T.TEXTO, relief="flat",
                                 font=("Consolas", 10), padx=10, pady=8)
        self._diag_txt.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        botones = tk.Frame(v, bg=T.FONDO)
        botones.pack(fill="x", padx=10, pady=(0, 10))

        def copiar():
            self.clipboard_clear()
            self.clipboard_append(self._texto_diagnostico())
        ttk.Button(botones, text="Copiar", command=copiar).pack(side="left")
        ttk.Button(botones, text="Cerrar", command=v.destroy).pack(side="right")
        v.bind("<Destroy>", lambda e: setattr(self, "_diag", None) if e.widget is v else None)
        self._diag = v
        self._refrescar_diagnostico()

    def _refrescar_diagnostico(self):
        if self._diag is None or not self._diag.winfo_exists():
            self._diag = None
            return
        self._diag_txt.configure(state="normal")
        self._diag_txt.delete("1.0", "end")
        self._diag_txt.insert("1.0", self._texto_diagnostico())
        self._diag_txt.configure(state="disabled")

    # ------------------------------------------------------------ parámetros
    def _al_redimensionar(self, ev):
        if self._resize_id:
            self.after_cancel(self._resize_id)
        self._resize_id = self.after(250, self._pedir_tamano)

    def _pedir_tamano(self):
        self._resize_id = None
        self._cambiar_params()

    def _cambiar_params(self):
        try:
            monitor = self._opciones_mon.index(self.var_monitor.get())
        except ValueError:
            monitor = 1
        clave = next((k for k, v in NOMBRES_CALIDAD.items() if v == self.var_calidad.get()), "auto")
        self.cfg["calidad"] = clave
        cw = max(64, self.lienzo.winfo_width())
        ch = max(64, self.lienzo.winfo_height())
        jpeg, fps = CALIDADES.get(clave, (0, 24))
        self.sesion.fijar_params(monitor=monitor, max_w=cw, max_h=ch, calidad=jpeg, fps=fps)
        self.lienzo.focus_set()

    # ------------------------------------------------------------ mouse
    def _normalizar(self, x, y):
        ox, oy = self._origen
        w, h = self._tam_mostrado
        nx = min(1.0, max(0.0, (x - ox) / max(1, w - 1)))
        ny = min(1.0, max(0.0, (y - oy) / max(1, h - 1)))
        return int(nx * 65535), int(ny * 65535)

    def _dentro(self, x, y):
        ox, oy = self._origen
        w, h = self._tam_mostrado
        return ox <= x < ox + w and oy <= y < oy + h

    def _al_entrar(self, ev):
        self._mouse_dentro = True
        self.lienzo.focus_set()
        self.lienzo.itemconfigure(self.item_cursor, state="hidden")

    def _al_salir(self, ev):
        self._mouse_dentro = False

    def _al_mover(self, ev):
        if not self._dentro(ev.x, ev.y):
            return
        primera = self._mov_pendiente is None
        self._mov_pendiente = (ev.x, ev.y)
        if primera:
            self.after(12, self._enviar_movimiento)

    def _enviar_movimiento(self):
        if self._mov_pendiente:
            self.sesion.mover(*self._normalizar(*self._mov_pendiente))
        self._mov_pendiente = None

    def _al_boton(self, ev, boton, abajo):
        self.lienzo.focus_set()
        if abajo and not self._dentro(ev.x, ev.y):
            return
        self._mov_pendiente = None
        self.sesion.boton(boton, abajo, *self._normalizar(ev.x, ev.y))

    def _al_rueda(self, ev):
        if self._dentro(ev.x, ev.y):
            self.sesion.rueda(int(ev.delta), *self._normalizar(ev.x, ev.y))

    def _rueda_linux(self, ev, delta):
        if self._dentro(ev.x, ev.y):
            self.sesion.rueda(delta, *self._normalizar(ev.x, ev.y))

    # ------------------------------------------------------------ teclado
    def _al_tecla_abajo(self, ev):
        self.teclado.evento(True, ev.keysym, ev.keycode)
        return "break"

    def _al_tecla_arriba(self, ev):
        self.teclado.evento(False, ev.keysym, ev.keycode)
        return "break"

    def _soltar_teclas(self):
        self.teclado.soltar_todo()

    def _menu_inicio(self):
        self._soltar_teclas()
        self._combo([0x5B])            # tecla Windows

    def _combo(self, vks):
        for vk in vks:
            self.sesion.tecla(vk, True)
        for vk in reversed(vks):
            self.sesion.tecla(vk, False)
        self.lienzo.focus_set()

    # ------------------------------------------------------------ portapapeles
    def _leer_clip(self):
        try:
            return self.clipboard_get()
        except (tk.TclError, Exception):
            return None

    def _revisar_clip(self):
        if not self.var_clip.get() or not self.sesion.permisos["portapapeles"]:
            return
        texto = self._leer_clip()
        if texto is not None and texto != self._clip_local and texto != self._clip_remoto:
            self._clip_local = texto
            self.sesion.portapapeles(texto)

    def _poner_clip(self, texto):
        if not self.var_clip.get():
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(texto)
            self._clip_remoto = self._clip_local = texto
        except tk.TclError:
            pass

    # ------------------------------------------------------------ archivos
    def _aplicar_aviso(self, aviso):
        if aviso.get("bloqueado"):
            if not self.marco_bloqueo.winfo_ismapped():
                self.marco_bloqueo.pack(side="top", fill="x", before=self.lienzo)
        else:
            self.marco_bloqueo.pack_forget()

    def _aplicar_permisos(self, p):
        self.btn_archivos.state(["!disabled"] if p["archivos"] else ["disabled"])
        self.btn_inicio.state(["!disabled"] if p["control"] else ["disabled"])
        if self.transferencia is not None:
            self.transferencia.permisos(p)
        self._menu.entryconfigure(2, state="normal" if p["portapapeles"] else "disabled")
        if p["control"]:
            self.after(200, self.teclado.sincronizar)
            self.lbl_modo.pack_forget()
            self.lienzo.configure(cursor="arrow")
        else:
            self._soltar_teclas()
            self.lbl_modo.configure(text="  SÓLO VER  ")
            self.lbl_modo.pack(side="right", padx=6, before=self.lbl_estado)
            self.lienzo.configure(cursor="X_cursor")

    def _guardar_captura(self):
        with self.sesion.lock_imagen:
            img = self.sesion.decod.imagen.copy() if self.sesion.decod.imagen else None
        if img is None:
            return
        try:
            carpeta = carpeta_capturas()
            nombre = time.strftime(f"{self.sesion.nombre[:30]} %Y-%m-%d %H-%M-%S.png")
            nombre = "".join(c if c not in '<>:"/\\|?*' else "_" for c in nombre)
            ruta = os.path.join(carpeta, nombre)
            img.save(ruta)
            self._mostrar_aviso("Captura guardada en Imágenes\\Puente Remoto", carpeta)
        except OSError as e:
            messagebox.showerror("Puente Remoto", f"No se pudo guardar la captura: {e}", parent=self)

    def _mostrar_aviso(self, texto, carpeta=None):
        if not self.marco_progreso.winfo_ismapped():
            self.marco_progreso.pack(side="top", fill="x", before=self.lienzo)
        self.barra_progreso["value"] = 1000
        self.lbl_progreso.configure(text=texto, cursor="hand2" if carpeta else "")
        self.lbl_progreso.bind("<Button-1>", lambda e: carpeta and abrir_carpeta(carpeta))
        self.after(6000, lambda: self.marco_progreso.winfo_exists() and self.marco_progreso.pack_forget())

    def _abrir_transferencia(self):
        """Ventana para enviar y recibir archivos (como la de TightVNC)."""
        if not self.sesion.puede_transferir():
            messagebox.showinfo(
                "Puente Remoto", "El otro equipo tiene una versión anterior de Puente Remoto: por ahora sólo "
                "se le pueden enviar archivos (le llegan a Descargas\\Puente Remoto). Para enviar y recibir "
                "eligiendo las carpetas, actualizalo a la 2.8.0 o más nueva.", parent=self)
            self._elegir_archivos()
            return
        if self.transferencia is not None and self.transferencia.winfo_exists():
            self.transferencia.deiconify()
            self.transferencia.lift()
            self.transferencia.focus_force()
            return
        self.transferencia = VentanaTransferencia(self, self.sesion, self._cola.put)

    def _elegir_archivos(self):
        rutas = filedialog.askopenfilenames(parent=self, title="Elegí los archivos a enviar")
        if rutas:
            if not self.marco_progreso.winfo_ismapped():
                self.marco_progreso.pack(side="top", fill="x", before=self.lienzo)
            self.lbl_progreso.configure(text="Preparando envío…")
            self.barra_progreso["value"] = 0
            self.sesion.enviar_archivos(rutas)

    def _progreso(self, nombre, enviado, total):
        if self.transferencia is not None:
            self.transferencia.progreso_envio(nombre, enviado, total)
            return
        if not self.marco_progreso.winfo_ismapped():
            self.marco_progreso.pack(side="top", fill="x", before=self.lienzo)
        self.lbl_progreso.configure(text=f"Enviando {nombre}…")
        self.barra_progreso["value"] = 1000 * enviado / max(1, total)

    def _resultado_archivo(self, ok, mensaje):
        if self.transferencia is not None:
            self.transferencia.resultado_envio(ok, mensaje)
            return
        if ok:
            self.lbl_progreso.configure(text=f"✔ Enviado: {mensaje} (en Descargas\\Puente Remoto)")
        else:
            self.lbl_progreso.configure(text=f"✖ {mensaje}")
        if not self.marco_progreso.winfo_ismapped():
            self.marco_progreso.pack(side="top", fill="x", before=self.lienzo)
        self.after(6000, lambda: self.marco_progreso.winfo_exists() and self.marco_progreso.pack_forget())

    # ------------------------------------------------------------ ventana
    def _alternar_pantalla_completa(self):
        self._pantalla_completa = not self._pantalla_completa
        self.attributes("-fullscreen", self._pantalla_completa)
        self.btn_pc.configure(text="Ventana" if self._pantalla_completa else "Completa")
        self.lienzo.focus_set()

    def cerrar(self):
        if self._cerrando:
            return
        self._cerrando = True
        self._soltar_teclas()
        self._cerrar_transferencia()
        self.sesion.cerrar()
        self.app.visor_cerrado(self)
        self.destroy()

    def _cerrar_transferencia(self):
        if self.transferencia is not None:
            try:
                self.transferencia.cerrar()
            except tk.TclError:
                pass
            self.transferencia = None

    def _fin(self, motivo):
        if self._cerrando:
            return
        self._cerrando = True
        self._cerrar_transferencia()
        geometria = self.geometry()
        self.app.visor_cerrado(self)
        self.destroy()
        self.app.fin_de_visor(self, motivo, geometria)
