"""Diálogos: conexión entrante, identidad cambiada, configuración,
historial de auditoría y acerca de."""
import logging
import time
import tkinter as tk
from tkinter import messagebox, ttk

from .. import FIRMA, NOMBRE, VERSION, plataforma, registro
from ..config import RENOVACIONES
from ..protocolo import problemas_clave_fija
from ..red import normalizar_huella_tls
from . import tema as T

log = logging.getLogger("puente.ui")
CANDADO = "🔒 Administrado por tu organización"


def centrar(ventana, padre=None, arriba=False):
    ventana.update_idletasks()
    w, h = ventana.winfo_reqwidth(), ventana.winfo_reqheight()
    if padre is not None and padre.winfo_viewable():
        x = padre.winfo_rootx() + (padre.winfo_width() - w) // 2
        y = padre.winfo_rooty() + (padre.winfo_height() - h) // 2
    else:
        x = (ventana.winfo_screenwidth() - w) // 2
        y = (ventana.winfo_screenheight() - h) // (3 if arriba else 2)
    ventana.geometry(f"+{max(0, x)}+{max(0, y)}")


# ============================================================ consentimiento
def consentimiento(app, sesion, cfg, segundos, al_responder):
    """Pregunta si se acepta una conexión entrante y con qué permisos."""
    d = tk.Toplevel(app.root)
    d.title(f"{NOMBRE} — Conexión entrante")
    T.poner_icono(d)
    d.configure(bg=T.TARJETA)
    d.resizable(False, False)
    d.attributes("-topmost", True)
    m = ttk.Frame(d, style="Tarjeta.TFrame", padding=22)
    m.pack(fill="both", expand=True)
    ttk.Label(m, text="Alguien quiere conectarse a este equipo", style="Titulo.TLabel").pack(anchor="w")
    detalle = f"Equipo: {sesion.nombre_visor}"
    if sesion.id_visor:
        detalle += f"   (ID {sesion.id_visor})"
    detalle += f"\nDesde: {sesion.origen}"
    detalle += "\nEl nombre y el ID los escribe el otro equipo: aceptá sólo si esperabas esta conexión."
    ttk.Label(m, text=detalle, style="Tarjeta.TLabel", justify="left").pack(anchor="w", pady=(10, 8))
    ttk.Label(m, text="Elegí qué le permitís:", style="Tenue.TLabel").pack(anchor="w")
    variables = {}
    textos = {"control": "Usar mi mouse y teclado (si no, sólo ve la pantalla)",
              "portapapeles": "Compartir el portapapeles",
              "archivos": "Transferir archivos (ver mis carpetas, dejarme y llevarse archivos de cualquiera)"}
    for clave, texto in textos.items():
        bloqueado = cfg.bloqueado(f"permiso_{clave}")
        v = tk.BooleanVar(value=bool(cfg[f"permiso_{clave}"]) and not bloqueado)
        chk = ttk.Checkbutton(m, text=texto + ("  (bloqueado por tu organización)" if bloqueado else ""),
                              variable=v, style="Tarjeta.TCheckbutton")
        if bloqueado:
            chk.state(["disabled"])
        chk.pack(anchor="w", pady=2)
        variables[clave] = v
    ttk.Label(m, text="Aceptá sólo si conocés a esta persona. Podés cortar cuando quieras\n"
                      "desde el ícono de Puente Remoto junto al reloj o el cartel rojo de arriba.",
              style="Tenue.TLabel", justify="left").pack(anchor="w", pady=(10, 6))
    lbl = ttk.Label(m, text="", style="Tenue.TLabel")
    lbl.pack(anchor="w")
    botones = ttk.Frame(m, style="Tarjeta.TFrame")
    botones.pack(fill="x", pady=(12, 0))
    respondido = [False]

    def responder(valor):
        if respondido[0]:
            return
        respondido[0] = True
        permisos = {k: v.get() for k, v in variables.items()}
        try:
            d.destroy()
        except tk.TclError:
            pass
        al_responder(valor, permisos)

    ttk.Button(botones, text="Rechazar", command=lambda: responder(False)).pack(side="right")
    ttk.Button(botones, text="Aceptar", style="Rojo.TButton",
               command=lambda: responder(True)).pack(side="right", padx=8)
    d.protocol("WM_DELETE_WINDOW", lambda: responder(False))
    d.bind("<Escape>", lambda e: responder(False))
    fin = time.monotonic() + segundos

    def cuenta():
        if respondido[0]:
            return
        resto = int(fin - time.monotonic())
        if resto <= 0:
            responder(False)
            return
        lbl.configure(text=f"Se rechaza sola en {resto} s")
        d.after(500, cuenta)

    cuenta()
    centrar(d, arriba=True)
    d.lift()
    d.focus_force()
    app.root.bell()
    return d


# ============================================================ actualización
class VentanaActualizacion(tk.Toplevel):
    """Muestra la versión nueva, sus novedades y permite instalarla."""

    def __init__(self, app, info, al_actualizar, motivo_bloqueo=""):
        super().__init__(app.root)
        self.title(f"{NOMBRE} — Actualización")
        T.poner_icono(self)
        self.configure(bg=T.TARJETA)
        self.transient(app.root)
        m = ttk.Frame(self, style="Tarjeta.TFrame", padding=20)
        m.pack(fill="both", expand=True)
        ttk.Label(m, text=f"Hay una versión nueva: {info['version']}", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(m, text=f"Tenés la {VERSION}.  " + ("✔ Versión firmada por su autor." if info.get("firmada")
                                                      else "Versión todavía sin firmar."),
                  style="Tenue.TLabel").pack(anchor="w", pady=(2, 10))
        caja = tk.Text(m, height=14, width=78, wrap="word", bg=T.CAMPO, fg=T.TEXTO, relief="flat",
                       font=(T.FUENTE, 9), padx=8, pady=6, insertbackground=T.TEXTO,
                       selectbackground=T.ROJO, highlightthickness=0)
        caja.insert("1.0", info.get("notas") or "Sin notas.")
        caja.configure(state="disabled")
        caja.pack(fill="both", expand=True)
        self.lbl = ttk.Label(m, text=motivo_bloqueo, style="Tenue.TLabel", wraplength=560, justify="left")
        self.lbl.pack(anchor="w", pady=(10, 0))
        self.barra = ttk.Progressbar(m, length=560, maximum=1000)
        b = ttk.Frame(m, style="Tarjeta.TFrame")
        b.pack(fill="x", pady=(12, 0))
        ttk.Button(b, text="Cerrar", command=self.destroy).pack(side="right")
        ttk.Button(b, text="Ver en GitHub", command=lambda: __import__("webbrowser").open(info["pagina"])
                   ).pack(side="right", padx=8)
        self.btn = ttk.Button(b, text="Actualizar ahora", style="Rojo.TButton", command=al_actualizar)
        if not motivo_bloqueo:
            self.btn.pack(side="right")
        centrar(self, app.root)

    def progreso(self, hecho, total, texto):
        if not self.winfo_exists():
            return
        if not self.barra.winfo_ismapped():
            self.barra.pack(fill="x", pady=(8, 0), before=self.lbl)
        self.barra["value"] = 1000 * hecho / total if total else 0
        self.lbl.configure(text=texto)
        self.btn.state(["disabled"])

    def error(self, texto):
        if self.winfo_exists():
            self.lbl.configure(text=f"✖  {texto}")
            self.btn.state(["!disabled"])
            self.btn.configure(text="Reintentar")


# ============================================================ reconexión
class VentanaReconexion(tk.Toplevel):
    """Aviso de conexión perdida con reintentos automáticos."""

    def __init__(self, app, nombre, motivo, al_reintentar, al_cancelar):
        super().__init__(app.root)
        self.title(f"{NOMBRE} — Reconectando")
        T.poner_icono(self)
        self.configure(bg=T.TARJETA)
        self.resizable(False, False)
        self.attributes("-topmost", True)
        m = ttk.Frame(self, style="Tarjeta.TFrame", padding=22)
        m.pack(fill="both", expand=True)
        ttk.Label(m, text=f"Se cortó la conexión con {nombre}", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(m, text=motivo, style="Tenue.TLabel", wraplength=420, justify="left").pack(anchor="w", pady=(4, 12))
        self.lbl = ttk.Label(m, text="Preparando…", style="Tarjeta.TLabel", wraplength=420, justify="left")
        self.lbl.pack(anchor="w")
        self.barra = ttk.Progressbar(m, mode="indeterminate", length=420)
        self.barra.pack(fill="x", pady=(10, 4))
        self.barra.start(12)
        b = ttk.Frame(m, style="Tarjeta.TFrame")
        b.pack(fill="x", pady=(12, 0))
        ttk.Button(b, text="Cerrar", command=al_cancelar).pack(side="right")
        self.btn = ttk.Button(b, text="Reintentar ahora", style="Rojo.TButton", command=al_reintentar)
        self.btn.pack(side="right", padx=8)
        self.protocol("WM_DELETE_WINDOW", al_cancelar)
        centrar(self, arriba=True)

    def estado(self, texto):
        if self.winfo_exists():
            self.lbl.configure(text=texto)

    def final(self, texto):
        if self.winfo_exists():
            self.barra.stop()
            self.lbl.configure(text=texto)
            self.btn.configure(text="Reintentar")


# ============================================================ identidad cambiada
def identidad_cambiada(padre, nombre, id_eq, vieja, nueva) -> bool:
    texto = (f"¡ATENCIÓN! La identidad del equipo «{nombre}» (ID {id_eq}) cambió.\n\n"
             f"Huella guardada:  {vieja}\nHuella actual:     {nueva}\n\n"
             "Puede ser porque reinstalaron Puente Remoto en esa PC, o porque alguien "
             "se está haciendo pasar por ella.\n\n"
             "Confirmá con la otra persona (por teléfono) que la huella que ve en su "
             "pantalla es la actual. ¿Confiar en la nueva identidad?")
    return messagebox.askyesno("Puente Remoto — Seguridad", texto, icon="warning",
                               default="no", parent=padre)


# ============================================================ historial
class VentanaHistorial(tk.Toplevel):
    NOMBRES = {
        "inicio_app": "Programa iniciado", "sesion_inicio": "Sesión entrante iniciada",
        "sesion_fin": "Sesión entrante terminada", "conexion_rechazada": "Conexión rechazada",
        "contrasena_incorrecta": "Contraseña incorrecta", "bloqueo_por_intentos": "Bloqueo por intentos",
        "archivo_recibido": "Archivo recibido", "archivo_enviado": "Archivo enviado",
        "conexion_saliente": "Conexión a otro equipo", "sesion_saliente_fin": "Fin de control remoto",
        "huella_cambiada": "¡Identidad cambiada!", "permisos_cambiados": "Permisos cambiados",
        "config_cambiada": "Configuración cambiada", "salida_app": "Programa cerrado",
    }

    def __init__(self, app):
        super().__init__(app.root)
        self.title(f"Historial — {NOMBRE}")
        T.poner_icono(self)
        self.configure(bg=T.FONDO)
        self.geometry("900x520")
        self.transient(app.root)
        arriba = ttk.Frame(self, padding=(12, 12, 12, 6))
        arriba.pack(fill="x")
        ttk.Label(arriba, text="Registro de auditoría", style="Encabezado.TLabel").pack(side="left")
        ttk.Button(arriba, text="Abrir carpeta", command=lambda: plataforma.abrir_carpeta(
            registro.carpeta_registros())).pack(side="right")
        ttk.Button(arriba, text="Verificar integridad", command=self._verificar).pack(side="right", padx=6)
        ttk.Button(arriba, text="Actualizar", command=self._cargar).pack(side="right")
        marco = ttk.Frame(self, padding=(12, 0, 12, 12))
        marco.pack(fill="both", expand=True)
        cols = ("fecha", "evento", "detalle")
        self.tabla = ttk.Treeview(marco, columns=cols, show="headings")
        for c, t, w in (("fecha", "Fecha y hora", 170), ("evento", "Evento", 200), ("detalle", "Detalle", 480)):
            self.tabla.heading(c, text=t)
            self.tabla.column(c, width=w, anchor="w", stretch=(c == "detalle"))
        barra = ttk.Scrollbar(marco, orient="vertical", command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=barra.set)
        self.tabla.pack(side="left", fill="both", expand=True)
        barra.pack(side="right", fill="y")
        self._cargar()

    def _cargar(self):
        self.tabla.delete(*self.tabla.get_children())
        for e in registro.leer_auditoria(1000):
            datos = e.get("datos", {})
            detalle = " · ".join(f"{k}: {self._valor(v)}" for k, v in datos.items() if k != "sha256")
            fecha = str(e.get("t", ""))[:19].replace("T", " ")
            self.tabla.insert("", "end", values=(fecha, self.NOMBRES.get(e.get("evento"), e.get("evento")),
                                                 detalle))

    @staticmethod
    def _valor(v):
        if isinstance(v, bool):
            return "sí" if v else "no"
        if isinstance(v, dict):
            return ", ".join(f"{k}={'sí' if x is True else 'no' if x is False else x}" for k, x in v.items())
        if isinstance(v, list):
            return ", ".join(map(str, v))
        return str(v)

    def _verificar(self):
        ok, n, msg = registro.verificar_auditoria()
        (messagebox.showinfo if ok else messagebox.showerror)(
            "Integridad del registro", f"{msg}\n({n} eventos en el archivo actual)", parent=self)


# ============================================================ acerca de
def acerca_de(app):
    messagebox.showinfo(
        f"Acerca de {NOMBRE}",
        f"{NOMBRE} {VERSION}\n{FIRMA}\n\n"
        f"ID de este equipo: {app.cfg['id']}\n"
        f"Huella de seguridad: {app.identidad.huella}\n\n"
        "Seguridad:\n"
        "• Cifrado AES-256-GCM de punta a punta\n"
        "• Intercambio de claves X25519 (claves nuevas en cada sesión)\n"
        "• Contraseñas con SPAKE2 (nunca viajan; sin ataques de diccionario)\n"
        "• Identidad del equipo Ed25519 con huella verificable\n"
        "• Secretos protegidos con DPAPI de Windows\n"
        "• Registro de auditoría a prueba de alteraciones",
        parent=app.root)


# ============================================================ configuración
class VentanaConfiguracion(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        cfg = self.cfg = app.cfg
        self.title(f"Configuración — {NOMBRE}")
        T.poner_icono(self)
        self.configure(bg=T.FONDO)
        self.resizable(False, False)
        self.transient(app.root)
        if cfg.organizacion or cfg.politica.activa:
            ttk.Label(self, text=f"  {CANDADO}{': ' + cfg.organizacion if cfg.organizacion else ''}  ",
                      style="Org.TLabel").pack(fill="x", padx=12, pady=(12, 0))
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=12, pady=12)
        self.v = {}

        g = self._pestana(nb, "General")
        self._texto(g, "nombre", "Nombre de este equipo (lo ve quien se conecta)")
        self.v_inicio = tk.BooleanVar(value=plataforma.inicio_con_windows())
        ttk.Checkbutton(g, text="Iniciar con Windows (queda sólo el ícono junto al reloj)",
                        variable=self.v_inicio, style="Tarjeta.TCheckbutton").pack(anchor="w", pady=(10, 4))
        self._check(g, "segundo_plano", "Al cerrar la ventana, seguir funcionando junto al reloj")
        self._check(g, "actualizacion_automatica",
                    "Actualizarse solo con las versiones nuevas firmadas (cuando no hay sesiones)")

        s = self._pestana(nb, "Seguridad")
        self._check(s, "pedir_confirmacion", "Pedirme confirmación cuando usen la contraseña temporal")
        self._check(s, "renovar_tras_sesion", "Cambiar la contraseña temporal después de cada sesión")
        self._opcion(s, "renovar_password_cada", "Cambiar sola la contraseña temporal (la fija del acceso "
                     "desatendido no cambia nunca)", RENOVACIONES)
        ttk.Label(s, text="Permisos que se ofrecen por defecto al aceptar:",
                  style="Tenue.TLabel").pack(anchor="w", pady=(12, 2))
        self._check(s, "permiso_control", "Usar mouse y teclado")
        self._check(s, "permiso_portapapeles", "Compartir portapapeles")
        self._check(s, "permiso_archivos", "Transferir archivos (el que controla ve las carpetas de este equipo, envía y recibe)")
        self._texto(s, "max_archivo_mb", "Tamaño máximo por archivo (MB)", ancho=10)
        self._texto(s, "inactividad_min", "Cortar sesiones sin actividad después de (minutos, 0 = nunca)", ancho=10)

        d = self._pestana(nb, "Acceso desatendido")
        ttk.Label(d, text="Para entrar a TUS equipos sin que nadie tenga que aceptar.\n"
                          f"Usá una contraseña de al menos {cfg.min_largo_clave} caracteres con letras y números.",
                  style="Tenue.TLabel", justify="left").pack(anchor="w", pady=(0, 8))
        self._check(d, "desatendido_activo", "Permitir acceso con contraseña fija")
        self.v_pw1, self.v_pw2 = tk.StringVar(), tk.StringVar()
        aviso = " (vacío = no cambiarla)" if cfg.datos["desatendido_clave"] else ""
        self._entrada_libre(d, "Contraseña fija" + aviso, self.v_pw1, show="•",
                            bloqueada=cfg.bloqueado("desatendido_activo"))
        self._entrada_libre(d, "Repetir contraseña", self.v_pw2, show="•",
                            bloqueada=cfg.bloqueado("desatendido_activo"))

        r = self._pestana(nb, "Red e internet")
        self._check(r, "escucha_lan", "Aceptar conexiones directas en la red local")
        self._texto(r, "puerto", "Puerto en la red local (TCP)", ancho=10)
        ttk.Label(r, text="Conexión por internet (sólo con el ID, como AnyDesk)",
                  style="Titulo.TLabel").pack(anchor="w", pady=(14, 2))
        self._check(r, "relay_automatico", "Usar los servidores de Puente Remoto (automático)")
        ttk.Label(r, text="Servidor propio (opcional; si lo completás, se usa éste en lugar de los automáticos):",
                  style="Tenue.TLabel").pack(anchor="w", pady=(10, 0))
        self._texto(r, "relay_host", "Dirección (IP, dominio o wss://...; vacío = automático)")
        self._texto(r, "relay_puerto", "Puerto", ancho=10)
        self.v_rclave = tk.StringVar(value=cfg.relay_clave())
        self._entrada_libre(r, "Clave del servidor", self.v_rclave, show="•",
                            bloqueada=cfg.bloqueado("relay_clave"))
        self._check(r, "relay_tls", "Usar TLS con el servidor (recomendado)")
        self._texto(r, "relay_huella_tls", "Huella TLS del servidor (SHA-256, la muestra el instalador del servidor)")

        abajo = ttk.Frame(self)
        abajo.pack(fill="x", padx=12, pady=(0, 12))
        ttk.Label(abajo, text=FIRMA, style="Pie.TLabel").pack(side="left")
        ttk.Button(abajo, text="Cancelar", command=self.destroy).pack(side="right")
        ttk.Button(abajo, text="Guardar", style="Rojo.TButton", command=self.guardar).pack(side="right", padx=8)
        centrar(self, app.root)
        self.grab_set()

    # ---- constructores de campos
    def _pestana(self, nb, titulo):
        f = ttk.Frame(nb, style="Tarjeta.TFrame", padding=16)
        nb.add(f, text=titulo)
        return f

    def _candado(self, padre):
        ttk.Label(padre, text=CANDADO, style="Tenue.TLabel").pack(anchor="w")

    def _check(self, padre, clave, texto):
        var = tk.BooleanVar(value=bool(self.cfg[clave]))
        chk = ttk.Checkbutton(padre, text=texto, variable=var, style="Tarjeta.TCheckbutton")
        chk.pack(anchor="w", pady=3)
        if self.cfg.bloqueado(clave):
            chk.state(["disabled"])
            chk.configure(text=texto + "  🔒")
        self.v[clave] = var

    def _opcion(self, padre, clave, texto, opciones: dict):
        """Lista desplegable: guarda la clave interna, muestra el texto."""
        bloqueada = self.cfg.bloqueado(clave)
        ttk.Label(padre, text=texto + ("  🔒" if bloqueada else ""), style="Tenue.TLabel").pack(anchor="w", pady=(8, 2))
        nombres = list(opciones.values())
        visible = tk.StringVar(value=opciones.get(self.cfg[clave], nombres[0]))
        cb = ttk.Combobox(padre, textvariable=visible, values=nombres, state="readonly", width=30)
        if bloqueada:
            cb.state(["disabled"])
        cb.pack(anchor="w")

        class _Var:                                 # devuelve la clave interna al guardar
            def get(self_inner):
                return next((k for k, n in opciones.items() if n == visible.get()), self.cfg[clave])
        self.v[clave] = _Var()

    def _texto(self, padre, clave, texto, ancho=46):
        var = tk.StringVar(value=str(self.cfg[clave]))
        self._entrada_libre(padre, texto, var, ancho=ancho, bloqueada=self.cfg.bloqueado(clave))
        self.v[clave] = var

    @staticmethod
    def _entrada_libre(padre, texto, var, show=None, ancho=46, bloqueada=False):
        ttk.Label(padre, text=texto + ("  🔒" if bloqueada else ""), style="Tenue.TLabel").pack(anchor="w", pady=(8, 2))
        e = ttk.Entry(padre, textvariable=var, width=ancho)
        if show:
            e.configure(show=show)
        if bloqueada:
            e.state(["disabled"])
        e.pack(anchor="w")
        return e

    # ---- guardar
    def _error(self, texto):
        messagebox.showerror("Configuración", texto, parent=self)

    def guardar(self):
        cfg, v = self.cfg, self.v
        try:
            numeros = {k: int(v[k].get()) for k in ("puerto", "relay_puerto", "max_archivo_mb", "inactividad_min")}
        except ValueError:
            return self._error("Revisá los campos numéricos (puertos, tamaño, minutos).")
        if not (1 <= numeros["puerto"] <= 65535 and 1 <= numeros["relay_puerto"] <= 65535):
            return self._error("Los puertos tienen que estar entre 1 y 65535.")
        if not 1 <= numeros["max_archivo_mb"] <= 1_000_000 or not 0 <= numeros["inactividad_min"] <= 1440:
            return self._error("Tamaño máximo: 1 a 1.000.000 MB. Inactividad: 0 a 1440 minutos.")
        huella = normalizar_huella_tls(v["relay_huella_tls"].get())
        if huella and len(huella) != 64:
            return self._error("La huella TLS tiene que ser un SHA-256 (64 caracteres hexadecimales).")
        pw1, pw2 = self.v_pw1.get(), self.v_pw2.get()
        if pw1 or pw2:
            if pw1 != pw2:
                return self._error("Las contraseñas fijas no coinciden.")
            problemas = problemas_clave_fija(pw1, cfg.min_largo_clave)
            if problemas:
                return self._error("La contraseña fija tiene que:\n• " + "\n• ".join(problemas))
        if v["desatendido_activo"].get() and not cfg.bloqueado("desatendido_activo") \
                and not (pw1 or cfg.datos["desatendido_clave"]):
            return self._error("Para el acceso desatendido tenés que poner una contraseña fija.")

        antes = {k: cfg[k] for k in ("escucha_lan", "puerto", "relay_host", "relay_puerto",
                                     "relay_tls", "relay_huella_tls", "nombre")}
        antes_clave = cfg.relay_clave()
        cambios = []
        for clave, var in v.items():
            if cfg.bloqueado(clave):
                continue
            valor = var.get()
            if clave in numeros:
                valor = numeros[clave]
            elif clave == "relay_huella_tls":
                valor = huella
            elif isinstance(valor, str):
                valor = valor.strip()
            if clave == "nombre":
                valor = valor[:40] or cfg["nombre"]
            if cfg.datos.get(clave) != valor:
                cambios.append(clave)
            cfg[clave] = valor
        if pw1:
            cfg.fijar_desatendido(pw1)
            cambios.append("clave_fija")
        if not cfg.bloqueado("relay_clave") and self.v_rclave.get() != antes_clave:
            cfg.fijar_relay_clave(self.v_rclave.get())
            cambios.append("relay_clave")
        try:
            cfg.guardar()
        except OSError as e:
            return self._error(f"No se pudo guardar: {e}")
        try:
            plataforma.fijar_inicio_con_windows(self.v_inicio.get())
        except OSError:
            log.exception("No se pudo cambiar el inicio con Windows")
        if cambios:
            registro.auditar("config_cambiada", campos=sorted(set(cambios)))
        despues = {k: cfg[k] for k in antes}
        if despues != antes or "relay_clave" in cambios:
            self.app.servicio.reiniciar_red()
        self.app.refrescar_estado()
        if "renovar_password_cada" in cambios:
            self.app._ult_renovacion = 0.0          # que el cartel de «cambia a las…» se actualice ya
        self.destroy()
