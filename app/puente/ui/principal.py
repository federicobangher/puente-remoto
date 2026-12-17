"""Ventana principal de Puente Remoto."""
import json
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

from .. import FIRMA, NOMBRE, VERSION, actualizacion, plataforma, registro, secretos
from .. import protocolo as P
from ..cliente import conectar
from ..config import Configuracion, formatear_id
from ..identidad import EquiposConocidos, Identidad
from ..red import buscar_equipos, es_id, ip_local
from ..servicio import Servicio
from . import dialogos, tema as T
from .bandeja import Bandeja
from .visor import VentanaVisor

log = logging.getLogger("puente.ui")
ESPERA_CONSENTIMIENTO = 30
ESPERAS_RECONEXION = (2, 3, 5, 5, 10, 10, 15, 20, 20)    # ~1,5 minutos en total
PRIMERA_BUSQUEDA_MS = 45 * 1000               # busca actualizaciones al rato de abrir...
INTERVALO_BUSQUEDA_MS = 6 * 3600 * 1000       # ...y cada 6 horas
REINTENTO_OCUPADO_MS = 15 * 60 * 1000         # si hay una sesión, vuelve a probar en 15 minutos


def puede_elevar() -> bool:
    """Windows y el programa NO está abierto como administrador."""
    return plataforma.ES_WINDOWS and not plataforma.es_administrador()


class App:
    def __init__(self, minimizado=False, cfg=None):
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = self._error_tk
        T.aplicar(self.root)
        T.poner_icono(self.root)
        self.root.title(NOMBRE)
        self.cfg = cfg or Configuracion()
        registro.configurar(self.cfg.carpeta, self.cfg["id"])
        self.identidad = Identidad(self.cfg.carpeta)
        self.conocidos = EquiposConocidos(self.cfg.carpeta)
        registro.auditar("inicio_app", version=VERSION, huella=self.identidad.huella,
                         politica=self.cfg.politica.activa)
        self._cola = queue.Queue()
        self.visores = []
        self.banner = None
        self._clip_local = self._clip_remoto = None
        self._ult_clip = 0.0
        self._ult_renovacion = 0.0
        self._conectando = False
        self._encontrados = []
        self._buscando = False
        self._actualizando = False
        self._version_avisada = None
        self._archivo_instancia = plataforma.registrar_instancia()
        self.servicio = Servicio(self.cfg, self.identidad, self)
        self.puede_elevar = puede_elevar()
        self._reparar_tareas()
        self._cargar_traspaso()
        self._construir()
        self.root.protocol("WM_DELETE_WINDOW", self.cerrar_ventana)
        self.servicio.iniciar()
        self.refrescar_estado()
        self.bandeja = Bandeja(self)
        dialogos.centrar(self.root)
        if minimizado and self.bandeja.disponible:
            pass                                   # arranca sólo con el ícono junto al reloj
        else:
            self.root.deiconify()
            if minimizado:
                self.root.iconify()
        self.root.after(30, self._tick)
        self.root.after(PRIMERA_BUSQUEDA_MS, self._busqueda_automatica)
        self.root.after(1500, self._resultado_actualizacion)

    # ================================================================ ventana / ícono
    def mostrar(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(200, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def ocultar(self):
        self.root.withdraw()
        if not self.cfg.datos.get("aviso_bandeja_visto"):
            self.cfg["aviso_bandeja_visto"] = True
            self._guardar_cfg()
            self.bandeja.avisar("Puente Remoto sigue funcionando y recibiendo conexiones. "
                                "Lo encontrás en el ícono junto al reloj.")

    def visible(self) -> bool:
        return self.root.state() == "normal"

    def cerrar_ventana(self):
        if self.bandeja.disponible and self.cfg["segundo_plano"]:
            self.ocultar()
        else:
            self.salir()

    def aviso(self, texto, titulo=NOMBRE):
        """Muestra un aviso: en ventana si está abierta, si no como notificación."""
        if self.visible() or not self.bandeja.avisar(texto, titulo):
            messagebox.showinfo(titulo, texto, parent=self.root)

    def copiar_id(self):
        self._copiar(self.cfg["id"])
        self.bandeja.avisar(f"ID {formatear_id(self.cfg['id'])} copiado.")

    def copiar_password(self):
        self._copiar(self.servicio.password)
        self.bandeja.avisar("Contraseña copiada.")

    def alternar_control(self):
        s = self.servicio.sesion
        if s and s.activo:
            s.cambiar_permisos(control=not s.permisos["control"])
            self.bandeja.actualizar()

    def _ruta_traspaso(self):
        return os.path.join(self.cfg.carpeta, "traspaso.dat")

    def _cargar_traspaso(self):
        """Al reiniciar como administrador se conserva la contraseña y la sesión
        en curso puede volver sin que haya que aceptarla de nuevo."""
        ruta = self._ruta_traspaso()
        if not os.path.exists(ruta):
            return
        try:
            with open(ruta, "r", encoding="ascii") as f:
                datos = json.loads(secretos.desproteger(f.read()).decode("utf-8"))
            if "--elevado" in sys.argv and 0 <= time.time() - datos["t"] < 180:
                self.servicio.fijar_password(datos["pw"])
                r = datos.get("reconexion")
                if r:
                    self.servicio.preparar_reconexion(r["id"], r["nombre"], r["permisos"],
                                                      token=P.de_b64(r.get("token", "")))
                log.info("Reiniciado como administrador: se conserva la contraseña")
        except Exception:
            log.warning("No se pudo leer el traspaso", exc_info=True)
        finally:
            try:
                os.remove(ruta)
            except OSError:
                pass

    def reiniciar_como_admin(self):
        if not self.puede_elevar:
            return
        s = self.servicio.sesion
        datos = {"pw": self.servicio.password, "t": time.time()}
        if s and s.activo:
            datos["reconexion"] = {"id": s.id_visor, "nombre": s.nombre_visor, "permisos": s.permisos,
                                   "token": P.b64(s.token_reconexion)}
        try:
            secretos.escribir_privado(self._ruta_traspaso(),
                                      secretos.proteger(json.dumps(datos).encode("utf-8")).encode("ascii"))
        except Exception:
            log.exception("No se pudo preparar el reinicio")
        if not plataforma.reiniciar_como_administrador():
            try:
                os.remove(self._ruta_traspaso())
            except OSError:
                pass
            self.aviso("No se reinició: Windows no dio el permiso de administrador.")
            return
        registro.auditar("reinicio_como_administrador", con_sesion=bool(s and s.activo))
        if s and s.activo:
            s.terminar("El otro equipo se está reiniciando como administrador; reconectando…",
                       reconectar=True)
        self.salir(confirmar=False)

    # ================================================================ actualización y desinstalación
    def _busqueda_automatica(self):
        self.root.after(INTERVALO_BUSQUEDA_MS, self._busqueda_automatica)
        self.buscar_actualizacion(manual=False)

    def _libre(self) -> bool:
        s = self.servicio.sesion
        return not (s and s.activo) and not self.visores and not self._conectando

    def buscar_actualizacion(self, manual=False):
        if self._buscando or self._actualizando:
            return
        if self.cfg.politica.get("permitir_actualizar") is False:
            if manual:
                self.aviso("Las actualizaciones de Puente Remoto las administra tu organización.")
            return
        self._buscando = True

        def trabajo():
            try:
                info = actualizacion.buscar()
            except actualizacion.ErrorActualizacion as e:
                texto = str(e)
                log.info("Búsqueda de actualizaciones: %s", texto)
                self.en_gui(lambda: self._fallo_busqueda(texto, manual))
                return
            except Exception as e:
                log.exception("Error inesperado buscando actualizaciones")
                texto = str(e)
                self.en_gui(lambda: self._fallo_busqueda(texto, manual))
                return
            self.en_gui(lambda: self._resultado_busqueda(info, manual))
        threading.Thread(target=trabajo, daemon=True, name="buscar-actualizacion").start()

    def _fallo_busqueda(self, texto, manual):
        self._buscando = False
        if manual:
            self.mostrar()
            messagebox.showerror(NOMBRE, f"No se pudo buscar actualizaciones.\n{texto}", parent=self.root)

    def _motivo_no_instalable(self, info) -> str:
        modo = actualizacion.modo_de_ejecucion()
        if modo == "portable":
            return "Esta copia es portable: descargá la versión nueva desde GitHub («Ver en GitHub»)."
        if modo != "instalado":
            return "Esta copia no está instalada con INSTALAR.bat: descargá la versión nueva desde GitHub."
        _puede, motivo = actualizacion.puede_instalarse_sola(info)
        return motivo

    def _resultado_busqueda(self, info, manual):
        self._buscando = False
        actualizacion.marcar_busqueda(self.cfg)
        self._guardar_cfg()
        if not info["nueva"]:
            self.aviso_version.pack_forget()
            if manual:
                self.mostrar()
                messagebox.showinfo(NOMBRE, f"Tenés la última versión ({VERSION}).", parent=self.root)
            return
        self._info_nueva = info
        self.lbl_version.configure(text=f"Hay una versión nueva de {NOMBRE}: {info['version']}")
        if not self.aviso_version.winfo_ismapped():
            self.aviso_version.pack(fill="x", padx=20, pady=(0, 6), after=self._enc)
        motivo = self._motivo_no_instalable(info)
        if manual:
            self.mostrar()
            self._abrir_ventana_actualizacion()
        elif not motivo and self.cfg["actualizacion_automatica"] and actualizacion.firma_comprobable(info):
            if self._libre():
                self.actualizar(info, auto=True)
            else:
                self.root.after(REINTENTO_OCUPADO_MS, lambda: self.buscar_actualizacion(False))
        elif self._version_avisada != info["version"]:
            self._version_avisada = info["version"]
            sin_firma = not motivo and self.cfg["actualizacion_automatica"]
            self.bandeja.avisar(f"Hay una versión nueva de {NOMBRE}: {info['version']}."
                                + (" Abrí el programa para instalarla (no se instala sola porque no "
                                   "está firmada)." if sin_firma else ""))

    def _abrir_ventana_actualizacion(self):
        info = getattr(self, "_info_nueva", None)
        if not info:
            return
        dlg = None

        def al_actualizar():
            self.actualizar(info, dlg)
        dlg = dialogos.VentanaActualizacion(self, info, al_actualizar, self._motivo_no_instalable(info))

    def actualizar(self, info, dlg=None, auto=False):
        if self._actualizando:
            return
        if not auto and not self._libre():
            if not messagebox.askyesno(NOMBRE, "Hay una sesión abierta: se va a cortar para actualizar. "
                                               "¿Actualizar igual?", parent=dlg or self.root):
                return
        self._actualizando = True

        def progreso(hecho, total):
            texto = f"Descargando… {hecho / 1048576:.1f} MB" + (f" de {total / 1048576:.1f} MB" if total else "")
            if dlg is not None:
                self.en_gui(lambda: dlg.progreso(hecho, total, texto))

        def trabajo():
            try:
                ruta = actualizacion.descargar_y_verificar(info, progreso)
                if dlg is not None:
                    self.en_gui(lambda: dlg.progreso(1, 1, "Verificado. Instalando…"))
                ps1 = actualizacion.preparar_instalador(ruta)
            except Exception as e:
                texto = str(e)
                log.warning("Actualización fallida: %s", texto)
                registro.auditar("actualizacion_fallida", version=info["version"], motivo=texto[:200])

                def fallo():
                    self._actualizando = False
                    if dlg is not None:
                        dlg.error(texto)
                    elif auto:
                        self.bandeja.avisar(f"No se pudo actualizar a la {info['version']}: {texto}")
                self.en_gui(fallo)
                return
            self.en_gui(lambda: self._instalar(ps1, info, auto))
        threading.Thread(target=trabajo, daemon=True, name="actualizar").start()

    def _instalar(self, ps1, info, auto):
        registro.auditar("actualizacion_iniciada", desde=VERSION, hacia=info["version"], automatica=auto,
                         firmada=info.get("firmada", False))
        self.bandeja.avisar(f"Actualizando {NOMBRE} a la {info['version']}…")
        try:
            actualizacion.marcar_en_curso(info["version"])
            actualizacion.lanzar_instalador(ps1, minimizado=not self.visible(),
                                            visible=not auto and self.visible())
        except OSError as e:
            self._actualizando = False
            self.aviso(f"No se pudo iniciar la instalación: {e}")
            return
        s = self.servicio.sesion
        if s and s.activo:
            s.terminar(f"El otro equipo se está actualizando a la {info['version']}; reconectando…",
                       reconectar=True)
        self.salir(confirmar=False)

    def _resultado_actualizacion(self):
        """Al abrir: avisa cómo terminó la última actualización."""
        estado = actualizacion.leer_estado()
        if not estado or estado.get("resultado") == "en_curso":
            return
        actualizacion.borrar_estado()
        version = str(estado.get("version", ""))
        if estado.get("resultado") == "ok":
            if version == VERSION:
                registro.auditar("actualizacion_terminada", version=VERSION)
                self.bandeja.avisar(f"{NOMBRE} se actualizó a la {VERSION}")
            return
        mensaje = str(estado.get("mensaje") or "error desconocido")[:500]
        detalle = str(estado.get("log") or "")
        registro.auditar("actualizacion_fallida", version=version, motivo=mensaje[:200])
        self.mostrar()
        if messagebox.askyesno(NOMBRE, f"No se pudo instalar la versión {version}:\n\n{mensaje}\n\n"
                                       + (f"Detalle completo en:\n{detalle}\n\n" if detalle else "")
                                       + "¿Abrir la página para descargarla e instalarla a mano?",
                               icon="warning", parent=self.root):
            import webbrowser
            webbrowser.open(f"https://github.com/{actualizacion.REPO}/releases/latest")

    def desinstalar(self):
        if self.cfg.politica.get("permitir_desinstalar") is False:
            self.aviso("Tu organización no permite desinstalar Puente Remoto desde el programa.")
            return
        self.mostrar()
        modo = actualizacion.modo_de_ejecucion()
        if modo != "instalado":
            messagebox.showinfo(NOMBRE, "Esta copia no está instalada (es portable o de prueba): para "
                                        "quitarla, cerrala y borrá su carpeta.", parent=self.root)
            return
        if not messagebox.askyesno(NOMBRE, "¿Desinstalar Puente Remoto de este equipo?\n\nSe cierran las "
                                           "sesiones y el equipo deja de recibir conexiones.",
                                   icon="warning", default="no", parent=self.root):
            return
        borrar = messagebox.askyesno(NOMBRE, "¿Borrar también tu configuración, identidad, libreta e "
                                             "historial?\n\nSi pensás volver a instalarlo, elegí «No» y "
                                             "conservás tu ID.", default="no", parent=self.root)
        registro.auditar("desinstalacion", borrar_configuracion=borrar)
        if not actualizacion.lanzar_desinstalador(borrar):
            messagebox.showerror(NOMBRE, "No se encontró el desinstalador. Usá Configuración de Windows > "
                                         "Aplicaciones instaladas.", parent=self.root)
            return
        self.salir(confirmar=False)

    def abrir_historial(self):
        self.mostrar()
        dialogos.VentanaHistorial(self)

    def _error_tk(self, tipo, valor, tb):
        log.error("Error en la interfaz", exc_info=(tipo, valor, tb))
        messagebox.showerror(NOMBRE, f"Ocurrió un error inesperado:\n{valor}\n\n"
                                     "Quedó anotado en el registro.", parent=self.root)

    # ================================================================ construcción
    def _construir(self):
        r = self.root
        r.geometry("900x600")
        r.minsize(840, 560)
        enc = ttk.Frame(r)
        enc.pack(fill="x", padx=20, pady=(16, 8))
        try:
            from PIL import Image, ImageTk
            self._logo = ImageTk.PhotoImage(Image.open(T.ruta_recurso("icono.png")).resize((36, 36)))
            ttk.Label(enc, image=self._logo).pack(side="left", padx=(0, 10))
        except Exception:
            log.debug("Sin logo", exc_info=True)
        ttk.Label(enc, text=NOMBRE, style="Encabezado.TLabel").pack(side="left")
        if self.cfg.organizacion:
            ttk.Label(enc, text=self.cfg.organizacion, style="Org.TLabel").pack(side="left", padx=12)
        mas = ttk.Menubutton(enc, text="Más", width=6)
        menu = tk.Menu(mas, tearoff=False)
        menu.add_command(label="Buscar actualizaciones", command=lambda: self.buscar_actualizacion(manual=True))
        menu.add_command(label="Acerca de", command=lambda: dialogos.acerca_de(self))
        menu.add_separator()
        menu.add_command(label="Desinstalar Puente Remoto…", command=self.desinstalar)
        mas["menu"] = menu
        mas.pack(side="right")
        ttk.Button(enc, text="⚙  Configuración", command=self.abrir_configuracion).pack(side="right", padx=6)
        ttk.Button(enc, text="Historial", command=lambda: dialogos.VentanaHistorial(self)).pack(side="right")

        self._enc = enc
        self.aviso_version = tk.Frame(r, bg=T.ROJO_OSCURO)
        self.lbl_version = tk.Label(self.aviso_version, text="", bg=T.ROJO_OSCURO, fg="#ffffff",
                                    font=(T.FUENTE, 10, "bold"))
        self.lbl_version.pack(side="left", padx=10, pady=6)
        tk.Button(self.aviso_version, text="Ver y actualizar", bg="#ffffff", fg=T.ROJO_OSCURO, relief="flat",
                  font=(T.FUENTE, 9, "bold"), padx=10,
                  command=lambda: self._abrir_ventana_actualizacion()).pack(side="right", padx=8, pady=4)

        cuerpo = ttk.Frame(r)
        cuerpo.pack(fill="both", expand=True, padx=20, pady=4)
        cuerpo.columnconfigure(0, weight=1, uniform="c")
        cuerpo.columnconfigure(1, weight=1, uniform="c")
        cuerpo.rowconfigure(0, weight=1)
        self._tarjeta_este(cuerpo)
        self._tarjeta_otro(cuerpo)

        pie = ttk.Frame(r)
        pie.pack(fill="x", padx=20, pady=(6, 12))
        ttk.Label(pie, text=f"Versión {VERSION}  ·  cifrado de punta a punta", style="Pie.TLabel").pack(side="left")
        ttk.Label(pie, text=FIRMA, style="Pie.TLabel").pack(side="right")

    def _tarjeta_este(self, padre):
        izq = ttk.Frame(padre, style="Tarjeta.TFrame", padding=18)
        izq.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ttk.Label(izq, text="Permitir el control de este equipo", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(izq, text="Pasale estos datos sólo a quien te va a ayudar.",
                  style="Tenue.TLabel").pack(anchor="w", pady=(2, 12))
        ttk.Label(izq, text="Tu ID", style="Tenue.TLabel").pack(anchor="w")
        f = ttk.Frame(izq, style="Tarjeta.TFrame")
        f.pack(fill="x")
        ttk.Label(f, text=formatear_id(self.cfg["id"]), style="Grande.TLabel").pack(side="left")
        ttk.Button(f, text="Copiar", style="Chico.TButton",
                   command=lambda: self._copiar(self.cfg["id"])).pack(side="right")
        self.lbl_pw_titulo = ttk.Label(izq, text="Contraseña temporal", style="Tenue.TLabel")
        self.lbl_pw_titulo.pack(anchor="w", pady=(12, 0))
        f2 = ttk.Frame(izq, style="Tarjeta.TFrame")
        f2.pack(fill="x")
        self.lbl_pw = ttk.Label(f2, text=self.servicio.password, style="Clave.TLabel")
        self.lbl_pw.pack(side="left")
        ttk.Button(f2, text="Copiar", style="Chico.TButton",
                   command=lambda: self._copiar(self.servicio.password)).pack(side="right")
        ttk.Button(f2, text="Nueva", style="Chico.TButton", command=self._nueva_password).pack(side="right", padx=4)
        ttk.Label(izq, text=f"Huella de seguridad: {self.identidad.huella}",
                  style="Huella.TLabel").pack(anchor="w", pady=(10, 8))
        self.lbl_lan = self._linea_estado(izq)
        self.lbl_relay = self._linea_estado(izq)
        self.lbl_desat = self._linea_estado(izq)
        self.lbl_admin = self._linea_estado(izq)
        acciones = ttk.Frame(izq, style="Tarjeta.TFrame")
        acciones.pack(fill="x", pady=(6, 0))
        self.btn_reintentar = ttk.Button(acciones, text="⟳  Reintentar conexión", style="Chico.TButton",
                                         command=self.reintentar_red)
        self.btn_admin = ttk.Button(acciones, text="Reiniciar como administrador", style="Chico.TButton",
                                    command=self.reiniciar_como_admin)
        acciones2 = ttk.Frame(izq, style="Tarjeta.TFrame")
        acciones2.pack(fill="x", pady=(4, 0))
        self.btn_cerrar_otro = ttk.Button(acciones2, text="Cerrar el programa que ocupa el puerto",
                                          style="Chico.TButton", command=self.cerrar_programa_del_puerto)

    @staticmethod
    def _linea_estado(padre):
        lbl = tk.Label(padre, text="", bg=T.TARJETA, fg=T.TENUE, font=(T.FUENTE, 9),
                       anchor="w", justify="left", wraplength=380)
        lbl.pack(fill="x", pady=1)
        # el texto se acomoda al ancho real (que nunca quede cortado)
        lbl.bind("<Configure>", lambda e: lbl.configure(wraplength=max(120, e.width - 6)))
        return lbl

    def _tarjeta_otro(self, padre):
        der = ttk.Frame(padre, style="Tarjeta.TFrame", padding=18)
        der.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        ttk.Label(der, text="Controlar otro equipo", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(der, text="ID del equipo (o su IP en la red local)",
                  style="Tenue.TLabel").pack(anchor="w", pady=(12, 2))
        self.var_destino = tk.StringVar()
        self.cb_destino = ttk.Combobox(der, textvariable=self.var_destino, font=(T.MONO, 13))
        self.cb_destino.pack(fill="x")
        ttk.Label(der, text="Contraseña", style="Tenue.TLabel").pack(anchor="w", pady=(10, 2))
        self.var_pw = tk.StringVar()
        self.ent_pw = ttk.Entry(der, textvariable=self.var_pw, show="•", font=(T.MONO, 13))
        self.ent_pw.pack(fill="x")
        self.ent_pw.bind("<Return>", lambda e: self.conectar())
        self.cb_destino.bind("<Return>", lambda e: self.ent_pw.focus_set())
        self.btn_conectar = ttk.Button(der, text="Conectar", style="Rojo.TButton", command=self.conectar)
        self.btn_conectar.pack(fill="x", pady=(12, 4))
        if self.cfg.politica.get("permitir_control_saliente") is False:
            self.btn_conectar.state(["disabled"])
            self.btn_conectar.configure(text="Bloqueado por tu organización")
        self.lbl_progreso = ttk.Label(der, text="", style="Tenue.TLabel")
        self.lbl_progreso.pack(anchor="w")

        nb = ttk.Notebook(der)
        nb.pack(fill="both", expand=True, pady=(8, 0))
        lib = ttk.Frame(nb, style="Tarjeta.TFrame", padding=(0, 6, 0, 0))
        red = ttk.Frame(nb, style="Tarjeta.TFrame", padding=(0, 6, 0, 0))
        nb.add(lib, text="Libreta")
        nb.add(red, text="En mi red")
        self.lista_lib = T.lista(lib, height=5)
        self.lista_lib.pack(fill="both", expand=True)
        self.lista_lib.bind("<<ListboxSelect>>", self._elegir_libreta)
        self.lista_lib.bind("<Double-Button-1>", lambda e: self.ent_pw.focus_set())
        bl = ttk.Frame(lib, style="Tarjeta.TFrame")
        bl.pack(fill="x", pady=(6, 0))
        ttk.Button(bl, text="★ Favorito", style="Chico.TButton", command=self._favorito).pack(side="left")
        ttk.Button(bl, text="Quitar", style="Chico.TButton", command=self._quitar_libreta).pack(side="left", padx=6)
        self.lista_red = T.lista(red, height=5)
        self.lista_red.pack(fill="both", expand=True)
        self.lista_red.bind("<<ListboxSelect>>", self._elegir_red)
        self.lista_red.bind("<Double-Button-1>", lambda e: self.ent_pw.focus_set())
        ttk.Button(red, text="Buscar equipos", style="Chico.TButton", command=self.buscar).pack(anchor="w", pady=(6, 0))
        self._refrescar_libreta()

    # ================================================================ bucle
    def _tick(self):
        try:
            while True:
                self._cola.get_nowait()()
        except queue.Empty:
            pass
        except Exception:
            log.exception("Error procesando un evento de la interfaz")
        ahora = time.monotonic()
        if ahora - self._ult_renovacion > 15:
            self._ult_renovacion = ahora
            if self.servicio.revisar_renovacion():
                self.password_cambiada()
            self._texto_renovacion()
        s = self.servicio.sesion
        if s and s.activo:
            if ahora - self._ult_clip > 1.0:
                self._ult_clip = ahora
                self._sincronizar_portapapeles(s)
                self._actualizar_banner(s)
        self.root.after(30, self._tick)

    def en_gui(self, funcion):
        self._cola.put(funcion)

    def _sincronizar_portapapeles(self, s):
        if not s.permisos["portapapeles"]:
            return
        texto = self._leer_clip()
        if texto is not None and texto != self._clip_local and texto != self._clip_remoto:
            self._clip_local = texto
            datos = texto.encode("utf-8")
            if len(datos) <= 1_000_000:
                threading.Thread(target=self._enviar_seguro, args=(s, P.T_PORTAPAPELES, datos),
                                 daemon=True).start()

    @staticmethod
    def _enviar_seguro(sesion, tipo, datos):
        try:
            sesion.canal.enviar(tipo, datos)
        except Exception:
            log.debug("No se pudo enviar el portapapeles", exc_info=True)

    def _leer_clip(self):
        try:
            return self.root.clipboard_get()
        except Exception:
            return None

    def _copiar(self, texto):
        self.root.clipboard_clear()
        self.root.clipboard_append(texto)

    def nueva_password(self):
        self.lbl_pw.configure(text=self.servicio.renovar_password())
        self.bandeja.actualizar()

    _nueva_password = nueva_password

    # ================================================================ estado
    def refrescar_estado(self):
        if not self.cfg["escucha_lan"]:
            self.lbl_lan.configure(text="○  Red local: desactivada", fg=T.TENUE)
        elif self.servicio.escucha:
            nota = ""
            if self.servicio.puerto_lan != int(self.cfg["puerto"]):
                nota = f"  (el {self.cfg['puerto']} está ocupado)"
            self.lbl_lan.configure(text=f"●  Red local: {ip_local()}:{self.servicio.puerto_lan}{nota}",
                                   fg=T.VERDE)
        else:
            self.lbl_lan.configure(text=f"✖  Red local: {self.servicio.estado_lan}", fg=T.ROJO_CLARO)
        estado, detalle = self.servicio.estado_relay
        propio = bool(self.cfg["relay_host"])
        apagado = ("○  Internet: desactivado (sólo red local)" if propio or not self.cfg["relay_automatico"]
                   else "○  Internet: buscando los servidores de Puente Remoto…")
        textos = {"apagado": (apagado, T.TENUE),
                  "conectado": ("●  Internet: listo, te pueden encontrar por tu ID"
                                + (f" ({detalle})" if propio or len(self.servicio.relays) > 1 else ""), T.VERDE),
                  "conectando": ("○  Internet: conectando…", T.TENUE)}
        texto, color = textos.get(estado, (f"✖  Internet: {detalle}", T.ROJO_CLARO))
        self.lbl_relay.configure(text=texto, fg=color)
        if self.cfg.clave_desatendido():
            self.lbl_desat.configure(text="●  Acceso desatendido activado (contraseña fija)", fg=T.ROJO_CLARO)
        else:
            self.lbl_desat.configure(text="")
        if self.puede_elevar:
            self.lbl_admin.configure(text="○  Sin permisos de administrador: no se van a poder manejar "
                                          "instaladores ni programas de administrador", fg=T.TENUE)
            if not self.btn_admin.winfo_ismapped():
                self.btn_admin.pack(side="left", padx=(0, 6))
        else:
            self.lbl_admin.configure(text="●  Abierto como administrador" if plataforma.ES_WINDOWS else "",
                                     fg=T.VERDE)
            self.btn_admin.pack_forget()
        if self.servicio.puerto_ocupado_por and not self.servicio.escucha:
            if not self.btn_cerrar_otro.winfo_ismapped():
                self.btn_cerrar_otro.pack(side="left", padx=(0, 6))
        else:
            self.btn_cerrar_otro.pack_forget()
        hay_error = (self.cfg["escucha_lan"] and not self.servicio.escucha) or estado == "error"
        if hay_error and not self.btn_reintentar.winfo_ismapped():
            self.btn_reintentar.pack(side="left", padx=(0, 6), before=self.btn_admin
                                     if self.btn_admin.winfo_ismapped() else None)
        elif not hay_error:
            self.btn_reintentar.pack_forget()
            self.btn_reintentar.state(["!disabled"])
            self.btn_reintentar.configure(text="⟳  Reintentar conexión")

    def cerrar_programa_del_puerto(self):
        datos = self.servicio.puerto_ocupado_por
        if not datos:
            return
        pid, nombre, propia = datos
        texto = (f"Hay otra copia de Puente Remoto abierta (PID {pid}) ocupando el puerto. ¿Cerrarla?"
                 if propia else
                 f"El puerto lo ocupa «{nombre}» (PID {pid}).\n\nSi no sabés qué programa es, mejor "
                 "cerralo vos o reiniciá la PC. ¿Cerrarlo igual?")
        if not messagebox.askyesno(NOMBRE, texto, icon="warning", default="yes" if propia else "no",
                                   parent=self.root):
            return
        registro.auditar("programa_del_puerto_cerrado", pid=pid, programa=nombre, puente_remoto=propia)
        if not plataforma.cerrar_proceso(pid):
            messagebox.showerror(NOMBRE, f"No se pudo cerrar «{nombre}» (PID {pid}). Cerralo desde el "
                                         "Administrador de tareas o reiniciá la PC.", parent=self.root)
            return
        self.reintentar_red()

    def _reparar_tareas(self):
        """Instalado y abierto como administrador: si faltan las tareas para abrir
        siempre como administrador, se vuelven a crear."""
        if not (plataforma.ES_WINDOWS and plataforma.es_administrador()
                and actualizacion.modo_de_ejecucion() == "instalado"):
            return

        def trabajo():
            try:
                if not plataforma.tarea_existe(plataforma.TAREA):
                    plataforma.instalar_tareas(inicio=plataforma.inicio_con_windows())
                    log.info("Tareas para abrir como administrador recreadas")
            except Exception:
                log.warning("No se pudieron revisar las tareas programadas", exc_info=True)
        threading.Thread(target=trabajo, daemon=True, name="tareas").start()

    def reintentar_red(self):
        self.btn_reintentar.state(["disabled"])
        self.btn_reintentar.configure(text="Reintentando…")
        registro.auditar("red_reintentada")

        def trabajo():
            self.servicio.reiniciar_red()
            self.en_gui(lambda: (self.btn_reintentar.state(["!disabled"]),
                                 self.btn_reintentar.configure(text="⟳  Reintentar conexión"),
                                 self.refrescar_estado()))
        threading.Thread(target=trabajo, daemon=True, name="reintentar-red").start()

    # ---- interfaz que usa Servicio (llega desde otros hilos) ----
    def estado_red_cambiado(self):
        self.en_gui(self.refrescar_estado)

    def password_cambiada(self):
        def cambiar():
            self.lbl_pw.configure(text=self.servicio.password)
            self._texto_renovacion()
            self.bandeja.actualizar()
        self.en_gui(cambiar)

    def _texto_renovacion(self):
        """«Contraseña temporal · cambia a las 00:00» (o cuándo cambia)."""
        momento = self.servicio.proxima_renovacion()
        texto = "Contraseña temporal"
        if self.servicio.renovacion_pendiente:
            texto += " · cambia al terminar la sesión"
        elif momento:
            import datetime
            m = datetime.datetime.fromtimestamp(momento)
            hoy = datetime.date.today()
            if m.date() == hoy + datetime.timedelta(days=1) and m.hour == 0 and m.minute == 0:
                texto += " · cambia esta noche a las 00:00"
            else:
                dia = "" if m.date() == hoy else (" de mañana" if m.date() == hoy + datetime.timedelta(days=1)
                                                   else f" del {m:%d/%m}")
                texto += f" · cambia a las {m:%H:%M}{dia}"
        if self.lbl_pw_titulo.cget("text") != texto:
            self.lbl_pw_titulo.configure(text=texto)

    def pedir_consentimiento(self, sesion):
        listo, resultado = threading.Event(), [False, {}]

        def responder(acepta, permisos):
            resultado[0], resultado[1] = acepta, permisos
            listo.set()

        self.en_gui(lambda: dialogos.consentimiento(self, sesion, self.cfg, ESPERA_CONSENTIMIENTO, responder))
        if not listo.wait(ESPERA_CONSENTIMIENTO + 5):
            return False, {}
        return resultado[0], resultado[1]

    def sesion_iniciada(self, sesion):
        def mostrar():
            self._clip_local = self._leer_clip()
            self._clip_remoto = None
            self._mostrar_banner(sesion)
            self.bandeja.actualizar()
            self.bandeja.avisar(f"{sesion.nombre_visor} está conectado a este equipo.")
        self.en_gui(mostrar)

    def sesion_terminada(self, sesion, motivo):
        def ocultar():
            self._ocultar_banner()
            self.bandeja.actualizar()
            self.bandeja.avisar(f"Sesión terminada: {motivo}")
        self.en_gui(ocultar)

    def bloqueo_cambiado(self, sesion, bloqueada):
        def cambiar():
            if self.banner is None or not self.banner.winfo_exists():
                return
            if bloqueada:
                self.banner_bloqueo.pack(fill="x", padx=12, pady=(0, 6))
                self._desplegar_banner(True)
                self.bandeja.avisar("Hay una ventana de administrador abierta: Windows no deja que te "
                                    "controlen. Tocá «Reiniciar como administrador».")
            else:
                self.banner_bloqueo.pack_forget()
        self.en_gui(cambiar)

    def poner_portapapeles(self, texto):
        def poner():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(texto)
                self._clip_remoto = self._clip_local = texto
            except tk.TclError:
                pass
        self.en_gui(poner)

    def archivo_recibido(self, ruta):
        def avisar():
            self._aviso_banner(f"Archivo recibido: {os.path.basename(ruta)}", os.path.dirname(ruta))
            self.bandeja.avisar(f"Archivo recibido: {os.path.basename(ruta)} (en Descargas\\Puente Remoto)")
        self.en_gui(avisar)

    # ================================================================ cartel de sesión
    # El cartel se ve en ESTE equipo (para saber que te están controlando), pero no
    # sale en la imagen que recibe el otro (Windows 10 2004+). A los pocos segundos
    # se achica a una pastilla chica arriba; con un clic se vuelve a desplegar.
    ESPERA_ACHICAR_MS = 6000

    def _mostrar_banner(self, sesion):
        self._ocultar_banner()
        b = tk.Toplevel(self.root)
        b.overrideredirect(True)
        b.attributes("-topmost", True)
        b.configure(bg=T.ROJO)
        b._movido = False
        b._plegar = None
        b._excluida = False             # True: no sale en la imagen del otro y los clics la atraviesan
        self._banner_chico = tk.Label(b, text="", bg=T.ROJO, fg="#ffffff", font=(T.FUENTE, 9, "bold"),
                                      cursor="hand2", padx=10, pady=1)
        self._banner_chico.bind("<Button-1>", lambda e: self._desplegar_banner(True))
        grande = tk.Frame(b, bg=T.ROJO)
        self._banner_grande = grande
        fila = tk.Frame(grande, bg=T.ROJO)
        fila.pack(padx=12, pady=6)
        self._lbl_banner = tk.Label(fila, text="", bg=T.ROJO, fg="#ffffff", font=(T.FUENTE, 10, "bold"))
        self._lbl_banner.pack(side="left")
        self._var_control = tk.BooleanVar(value=sesion.permisos["control"])
        tk.Checkbutton(fila, text="Permitir mouse y teclado", variable=self._var_control,
                       bg=T.ROJO, fg="#ffffff", selectcolor=T.ROJO_OSCURO, activebackground=T.ROJO,
                       activeforeground="#ffffff", font=(T.FUENTE, 9), highlightthickness=0,
                       command=lambda: sesion.cambiar_permisos(control=self._var_control.get())
                       ).pack(side="left", padx=(14, 0))
        tk.Button(fila, text="Desconectar", bg="#ffffff", fg=T.ROJO_OSCURO, relief="flat",
                  activebackground="#eeeeee", font=(T.FUENTE, 9, "bold"), padx=10,
                  command=self.servicio.cortar_sesion).pack(side="left", padx=(14, 0))
        tk.Button(fila, text="▴", bg=T.ROJO, fg="#ffffff", relief="flat", bd=0, cursor="hand2",
                  activebackground=T.ROJO_OSCURO, activeforeground="#ffffff", font=(T.FUENTE, 10, "bold"),
                  command=lambda: self._desplegar_banner(False)).pack(side="left", padx=(10, 0))
        self.banner_aviso = tk.Label(grande, text="", bg=T.ROJO, fg="#ffffff", font=(T.FUENTE, 9), cursor="hand2")
        self.banner_bloqueo = tk.Frame(grande, bg=T.ROJO_OSCURO)
        tk.Label(self.banner_bloqueo, text="⚠  Windows no deja controlar una ventana de administrador",
                 bg=T.ROJO_OSCURO, fg="#ffffff", font=(T.FUENTE, 9, "bold")).pack(side="left", padx=8, pady=4)
        if self.puede_elevar:
            tk.Button(self.banner_bloqueo, text="Reiniciar como administrador", bg="#ffffff",
                      fg=T.ROJO_OSCURO, relief="flat", font=(T.FUENTE, 9, "bold"), padx=8,
                      command=self.reiniciar_como_admin).pack(side="left", padx=(4, 8), pady=4)
        b._sesion = sesion
        b._desplegado = None
        self.banner = b
        if sesion.bloqueada:
            self.banner_bloqueo.pack(fill="x", padx=12, pady=(0, 6))
        self._actualizar_banner(sesion)
        self._desplegar_banner(True)
        b.bind("<Enter>", lambda e: self._programar_achicar(None))
        b.bind("<Leave>", lambda e: self._programar_achicar(self.ESPERA_ACHICAR_MS))
        self._programar_achicar(self.ESPERA_ACHICAR_MS)
        b.after(60, lambda: self._excluir_banner(b))

        def inicio(e):
            b._arr = (e.x_root - b.winfo_x(), e.y_root - b.winfo_y())

        def mover(e):
            dx, dy = getattr(b, "_arr", (0, 0))
            b._movido = True
            b.geometry(f"+{e.x_root - dx}+{e.y_root - dy}")
        for w in (grande, fila, self._lbl_banner):
            w.bind("<ButtonPress-1>", inicio)
            w.bind("<B1-Motion>", mover)

    def _excluir_banner(self, b):
        """Si Windows lo permite, el cartel no sale en la imagen del que controla. Como
        él no lo ve, la pastilla deja pasar los clics (si no, un clic suyo justo ahí
        caería en el cartel sin que sepa por qué). Acá se corta o se quita el
        control desde el ícono junto al reloj."""
        if self.banner is not b or not b.winfo_exists() or not plataforma.excluir_de_captura(b):
            return
        b._excluida = True
        self._actualizar_banner(b._sesion)
        self._desplegar_banner(False)

    def _desplegar_banner(self, desplegar):
        b = self.banner
        if b is None or not b.winfo_exists():
            return
        if not desplegar and b._sesion.bloqueada:
            desplegar = True            # el aviso de la ventana de administrador no se esconde
        if b._desplegado != desplegar:
            b._desplegado = desplegar
            if desplegar:
                self._banner_chico.pack_forget()
                self._banner_grande.pack()
            else:
                self._banner_grande.pack_forget()
                self._banner_chico.pack()
            b.update_idletasks()
            if not b._movido:
                b.geometry(f"+{(b.winfo_screenwidth() - b.winfo_reqwidth()) // 2}+0")
            if b._excluida:
                plataforma.atravesable(b, not desplegar)
        if desplegar:
            self._programar_achicar(self.ESPERA_ACHICAR_MS)

    def _programar_achicar(self, ms):
        b = self.banner
        if b is None or not b.winfo_exists():
            return
        if b._plegar is not None:
            b.after_cancel(b._plegar)
            b._plegar = None
        if ms is not None:
            b._plegar = b.after(ms, self._achicar_si_corresponde)

    def _achicar_si_corresponde(self):
        b = self.banner
        if b is None or not b.winfo_exists():
            return
        b._plegar = None
        x, y = b.winfo_pointerxy()
        if b.winfo_rootx() <= x < b.winfo_rootx() + b.winfo_width() and \
                b.winfo_rooty() <= y < b.winfo_rooty() + b.winfo_height():
            self._programar_achicar(self.ESPERA_ACHICAR_MS)   # el mouse está encima: se espera
            return
        self._desplegar_banner(False)

    def _actualizar_banner(self, sesion):
        if self.banner is None or not self.banner.winfo_exists():
            return
        if self._var_control.get() != sesion.permisos["control"]:
            self._var_control.set(sesion.permisos["control"])
        seg = int(time.time() - (sesion.inicio or time.time()))
        reloj = f"{seg // 3600:02d}:{seg % 3600 // 60:02d}:{seg % 60:02d}"
        self._lbl_banner.configure(text=f"●  Controlado por {sesion.nombre_visor}  ·  {reloj}")
        if self.banner._excluida:      # sólo indica: se maneja desde el ícono junto al reloj
            self._banner_chico.configure(text=f"●  Controlado por {sesion.nombre_visor}  ·  {reloj}", cursor="")
        else:
            self._banner_chico.configure(text=f"●  {sesion.nombre_visor}  ·  {reloj}  ▾")

    def _aviso_banner(self, texto, carpeta):
        if self.banner is not None and self.banner.winfo_exists():
            self.banner_aviso.configure(text=f"{texto}  (clic para abrir la carpeta)")
            self.banner_aviso.bind("<Button-1>", lambda e: plataforma.abrir_carpeta(carpeta))
            self.banner_aviso.pack(pady=(0, 6))
            self._desplegar_banner(True)

    def _ocultar_banner(self):
        if self.banner is not None:
            try:
                self.banner.destroy()
            except tk.TclError:
                pass
            self.banner = None

    # ================================================================ conectar
    def conectar(self):
        if self._conectando:
            return
        destino, password = self.var_destino.get().strip(), self.var_pw.get()
        if not destino:
            messagebox.showwarning(NOMBRE, "Escribí el ID o la IP del equipo.", parent=self.root)
            return
        if not password:
            messagebox.showwarning(NOMBRE, "Escribí la contraseña.", parent=self.root)
            self.ent_pw.focus_set()
            return
        self._conectando = True
        self.btn_conectar.state(["disabled"])
        self.btn_conectar.configure(text="Conectando…")

        def avisar(texto):
            self.en_gui(lambda: self.lbl_progreso.configure(text=texto))

        def confiar(id_eq, nombre, vieja, nueva):
            listo, r = threading.Event(), [False]

            def preguntar():
                r[0] = dialogos.identidad_cambiada(self.root, nombre, id_eq, vieja, nueva)
                listo.set()
            self.en_gui(preguntar)
            listo.wait(300)
            return r[0]

        def trabajo():
            try:
                sesion = conectar(destino, password, self.cfg, self.conocidos, confiar, avisar)
                self.en_gui(lambda: self._fin_conexion(sesion, "", destino, password))
            except P.ErrorProtocolo as e:
                msg = str(e)
                self.en_gui(lambda: self._fin_conexion(None, msg, destino))
            except Exception as e:
                log.exception("Error inesperado al conectar")
                msg = f"Error inesperado: {e}"
                self.en_gui(lambda: self._fin_conexion(None, msg, destino))

        threading.Thread(target=trabajo, daemon=True, name="conectar").start()

    def _fin_conexion(self, sesion, error, destino, password=None):
        self._conectando = False
        self.btn_conectar.state(["!disabled"])
        self.btn_conectar.configure(text="Conectar")
        self.lbl_progreso.configure(text="")
        if sesion is None:
            messagebox.showerror(NOMBRE, f"No se pudo conectar.\n\n{error}", parent=self.root)
            return
        self.var_pw.set("")
        self.cfg.registrar_en_libreta(destino.replace(" ", "") if es_id(destino) else destino, sesion.nombre)
        self._guardar_cfg()
        self._refrescar_libreta()
        self.visores.append(VentanaVisor(self, sesion, self.cfg, reconexion=(destino, password)))

    # ================================================================ reconexión
    def fin_de_visor(self, visor, motivo, geometria):
        if visor.sesion.corte_de_red and visor.reconexion and visor.reconexion[1]:
            Reconector(self, (visor.reconexion[0], visor.reconexion[1], visor.sesion.token_reconexion),
                       visor.sesion.nombre, motivo, geometria)
        else:
            self.aviso(f"Sesión terminada.\n{motivo}")

    def visor_cerrado(self, visor):
        if visor in self.visores:
            self.visores.remove(visor)
        self._guardar_cfg()

    def _guardar_cfg(self):
        try:
            self.cfg.guardar()
        except OSError:
            log.exception("No se pudo guardar la configuración")

    # ================================================================ libreta y red
    def _texto_entrada(self, e):
        destino = e["destino"]
        d = formatear_id(destino) if es_id(destino) else destino
        return f"{'★ ' if e.get('favorito') else '   '}{e.get('nombre', '')}  ·  {d}  ·  {e.get('ultima', '')}"

    def _refrescar_libreta(self):
        self._libreta = self.cfg.libreta_ordenada()
        self.lista_lib.delete(0, "end")
        for e in self._libreta:
            self.lista_lib.insert("end", " " + self._texto_entrada(e))
        if not self._libreta:
            self.lista_lib.insert("end", "  Acá aparecen los equipos a los que te conectes")
        self.cb_destino.configure(values=[formatear_id(e["destino"]) if es_id(e["destino"]) else e["destino"]
                                          for e in self._libreta])

    def _sel_libreta(self):
        sel = self.lista_lib.curselection()
        return self._libreta[sel[0]] if sel and sel[0] < len(self._libreta) else None

    def _elegir_libreta(self, ev):
        e = self._sel_libreta()
        if e:
            self.var_destino.set(formatear_id(e["destino"]) if es_id(e["destino"]) else e["destino"])

    def _favorito(self):
        e = self._sel_libreta()
        if e:
            e["favorito"] = not e.get("favorito")
            self._guardar_cfg()
            self._refrescar_libreta()

    def _quitar_libreta(self):
        e = self._sel_libreta()
        if e and messagebox.askyesno(NOMBRE, f"¿Quitar «{e.get('nombre')}» de la libreta?", parent=self.root):
            self.cfg["libreta"] = [x for x in self.cfg["libreta"] if x is not e]
            self._guardar_cfg()
            self._refrescar_libreta()

    def buscar(self):
        self.lista_red.delete(0, "end")
        self.lista_red.insert("end", "  Buscando…")

        def trabajo():
            try:
                eqs = [e for e in buscar_equipos(1.5) if str(e.get("id")) != self.cfg["id"]]
            except OSError:
                eqs = []
            self.en_gui(lambda: self._mostrar_encontrados(eqs))
        threading.Thread(target=trabajo, daemon=True, name="buscar").start()

    def _mostrar_encontrados(self, eqs):
        self._encontrados = eqs
        self.lista_red.delete(0, "end")
        if not eqs:
            self.lista_red.insert("end", "  No hay equipos con Puente Remoto abierto en tu red")
        for e in eqs:
            nota = "   (no recibe conexiones)" if e.get("escucha") is False else ""
            self.lista_red.insert("end", f"  {e['nombre']}  ·  {formatear_id(str(e['id']))}  ·  {e['ip']}{nota}")

    def _elegir_red(self, ev):
        sel = self.lista_red.curselection()
        if sel and sel[0] < len(self._encontrados):
            self.var_destino.set(formatear_id(str(self._encontrados[sel[0]]["id"])))

    # ================================================================ otros
    def abrir_configuracion(self):
        self.mostrar()
        dialogos.VentanaConfiguracion(self)

    def salir(self, confirmar=True):
        s = self.servicio.sesion
        if not confirmar:
            pass
        elif (s and s.activo) or self.visores:
            self.mostrar()
            if not messagebox.askyesno(NOMBRE, "Hay una sesión abierta. ¿Salir igual?", parent=self.root):
                return
        elif self.cfg.clave_desatendido():
            self.mostrar()
            if not messagebox.askyesno(NOMBRE, "Tenés el acceso desatendido activado: si salís, este "
                                               "equipo deja de recibir conexiones. ¿Salir igual?",
                                       parent=self.root):
                return
        self.bandeja.detener()
        for v in list(self.visores):
            v.cerrar()
        self.servicio.cortar_sesion("Se cerró Puente Remoto en el equipo")
        self.servicio.detener()
        self._guardar_cfg()
        registro.auditar("salida_app")
        try:
            os.remove(self._archivo_instancia)
        except OSError:
            pass
        self.root.destroy()

    def ejecutar(self):
        self.root.mainloop()


class Reconector:
    """Reintenta la conexión perdida con esperas crecientes (~1,5 minutos)."""

    def __init__(self, app, reconexion, nombre, motivo, geometria):
        self.app = app
        self.destino, self.password, self.token = reconexion
        self.geometria = geometria
        self.cancelado = False
        self.ahora = threading.Event()
        self.corriendo = False
        self.dlg = dialogos.VentanaReconexion(app, nombre, motivo, self.reintentar_ya, self.cancelar)
        registro.auditar("reconexion_intentada", destino=self.destino)
        self._lanzar()

    def _lanzar(self):
        if self.corriendo:
            return
        self.corriendo = True
        threading.Thread(target=self._bucle, daemon=True, name="reconectar").start()

    def reintentar_ya(self):
        if self.corriendo:
            self.ahora.set()
        else:
            self.dlg.barra.start(12)
            self._lanzar()

    def cancelar(self):
        self.cancelado = True
        self.ahora.set()
        if self.dlg.winfo_exists():
            self.dlg.destroy()

    def _estado(self, texto):
        self.app.en_gui(lambda: self.dlg.estado(texto))

    def _bucle(self):
        try:
            total = len(ESPERAS_RECONEXION)
            for n, espera in enumerate(ESPERAS_RECONEXION, 1):
                fin = time.monotonic() + espera
                while not self.cancelado and not self.ahora.is_set() and time.monotonic() < fin:
                    self._estado(f"Intento {n} de {total} en {int(fin - time.monotonic()) + 1} s…")
                    self.ahora.wait(0.5)
                self.ahora.clear()
                if self.cancelado:
                    return
                self._estado(f"Reconectando (intento {n} de {total})…")
                try:
                    sesion = conectar(self.destino, self.password, self.app.cfg, self.app.conocidos,
                                      lambda *a: False, lambda t: None, token_reconexion=self.token)
                except P.ErrorProtocolo as e:
                    texto = str(e)
                    log.info("Reconexión %s fallida: %s", n, texto)
                    if any(x in texto for x in ("Contraseña incorrecta", "rechazó", "identidad", "firma")):
                        self.app.en_gui(lambda: self.dlg.final(
                            f"No se pudo volver a entrar: {texto}\nPedile la contraseña nueva."))
                        return
                    continue
                except Exception:
                    log.exception("Error inesperado al reconectar")
                    continue
                if self.cancelado:
                    sesion.cerrar()
                    return
                self.app.en_gui(lambda: self._exito(sesion))
                return
            self.app.en_gui(lambda: self.dlg.final("No se pudo reconectar. ¿El otro equipo sigue "
                                                   "encendido y con Puente Remoto abierto?"))
        finally:
            self.corriendo = False

    def _exito(self, sesion):
        if self.dlg.winfo_exists():
            self.dlg.destroy()
        registro.auditar("reconexion_lograda", destino=self.destino)
        self.app.visores.append(VentanaVisor(self.app, sesion, self.app.cfg,
                                             reconexion=(self.destino, self.password),
                                             geometria=self.geometria))


EVENTO_MOSTRAR = "Local\\PuenteRemotoFB2-Mostrar"


def _kernel32():
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    k.CreateMutexW.restype = wintypes.HANDLE
    k.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    k.CreateEventW.restype = wintypes.HANDLE
    k.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    k.OpenEventW.restype = wintypes.HANDLE
    k.SetEvent.argtypes = (wintypes.HANDLE,)
    k.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    return k, ctypes


def una_sola_instancia(avisar_a_la_otra=True) -> str:
    """'primera', 'avisada' (ya había otra y se le pidió que se muestre) o
    'sin_aviso' (hay otra, abierta como administrador, a la que esta copia sin
    permisos no puede avisarle)."""
    if not plataforma.ES_WINDOWS:
        return "primera"
    k, ctypes = _kernel32()
    mutex = k.CreateMutexW(None, False, "Local\\PuenteRemotoFB2")
    error = ctypes.get_last_error()
    if mutex and error != 183:
        una_sola_instancia._mutex = mutex
        return "primera"
    if mutex:
        k.CloseHandle(mutex)
    if not avisar_a_la_otra:
        return "sin_aviso"
    evento = k.OpenEventW(0x0002, False, EVENTO_MOSTRAR)        # EVENT_MODIFY_STATE
    if evento:
        k.SetEvent(evento)
        k.CloseHandle(evento)
        return "avisada"
    return "sin_aviso"          # error 5: la otra copia es de administrador


def liberar_instancia():
    mutex = getattr(una_sola_instancia, "_mutex", None)
    if mutex and plataforma.ES_WINDOWS:
        k, _ = _kernel32()
        k.CloseHandle(mutex)
        una_sola_instancia._mutex = None


def _escuchar_pedidos_de_mostrar(app):
    if not plataforma.ES_WINDOWS:
        return
    k, _ = _kernel32()
    evento = k.CreateEventW(None, False, False, EVENTO_MOSTRAR)
    if not evento:
        return

    def esperar():
        while True:
            if k.WaitForSingleObject(evento, 1000) == 0:
                app.en_gui(app.mostrar)
    threading.Thread(target=esperar, daemon=True, name="pedido-mostrar").start()


def _seguir_si_hay_actualizacion_en_curso(minimizado) -> bool:
    """Si se está instalando una actualización, no abre la versión vieja."""
    estado = actualizacion.leer_estado()
    if not estado or estado.get("resultado") != "en_curso":
        return True
    try:
        hace = time.time() - float(estado.get("inicio", 0))
    except (TypeError, ValueError):
        hace = 1e9
    if not 0 <= hace < 600:
        actualizacion.borrar_estado()          # quedó colgado de antes: se ignora
        return True
    if minimizado:
        return False
    raiz = tk.Tk()
    raiz.withdraw()
    seguir = messagebox.askyesno(
        NOMBRE, f"Se está instalando la versión {estado.get('version', '')} (empezó hace {int(hace)} s).\n"
                "Cuando termine, Puente Remoto se abre solo.\n\n¿Abrir igual la versión actual?",
        default="no", parent=raiz)
    raiz.destroy()
    if seguir:
        actualizacion.borrar_estado()
    return seguir


def main():
    argv = sys.argv
    if "--instalar-tareas" in argv:                     # lo usa el instalador (como administrador)
        sys.exit(0 if plataforma.instalar_tareas(inicio="--inicio" in argv) else 1)
    if "--quitar-tareas" in argv:                       # lo usa el desinstalador
        plataforma.quitar_tareas()
        sys.exit(0)
    minimizado = "--minimizado" in argv
    if not _seguir_si_hay_actualizacion_en_curso(minimizado):
        return
    sin_relanzar = any(g in argv for g in plataforma.GUARDAS_ELEVACION)
    if "--elevado" in argv:
        # reinicio como administrador: esperar a que cierre la copia anterior
        fin = time.monotonic() + 20
        while una_sola_instancia(avisar_a_la_otra=False) != "primera":
            if time.monotonic() > fin:
                return
            time.sleep(0.4)
    else:
        estado = una_sola_instancia()
        if estado == "avisada":
            return
        if estado == "sin_aviso":
            # hay otra copia abierta como administrador: se le avisa por la tarea
            if not sin_relanzar:
                plataforma.abrir_como_administrador(minimizado)
            return
        if not sin_relanzar:
            # siempre como administrador (acceso total): se reabre por la tarea, sin preguntar
            liberar_instancia()
            if plataforma.abrir_como_administrador(minimizado):
                return
            if una_sola_instancia() != "primera":
                return
    try:
        app = App(minimizado=minimizado)
        _escuchar_pedidos_de_mostrar(app)
        app.ejecutar()
    except Exception:
        log.exception("Error fatal")
        raise
