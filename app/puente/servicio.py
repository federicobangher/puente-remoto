"""Servicio del equipo controlado: escucha, servidor intermediario,
contraseñas, bloqueo por intentos fallidos y coordinación de sesiones."""
import hmac
import logging
import os
import threading
import time

from . import protocolo as P
from .anfitrion import SesionAnfitrion
from .config import nueva_password_temporal
from .pantalla import Captura
from .plataforma import es_otra_instancia, proceso_en_puerto
from .red import PUERTOS_ALTERNATIVOS
from .red import ClienteRelay, EscuchaDirecta, RespondedorLAN
from .registro import auditar
from .servidores import actualizar_lista, servidores

log = logging.getLogger("puente.servicio")


class Servicio:
    """La 'ui' debe implementar: estado_red_cambiado(), pedir_consentimiento(sesion)
    -> (bool, permisos), sesion_iniciada(s), sesion_terminada(s, motivo),
    poner_portapapeles(texto), archivo_recibido(ruta), password_cambiada()."""

    VENTANA_FALLOS = 300
    MAX_FALLOS_ORIGEN = 5
    MAX_FALLOS_TOTAL = 30

    def __init__(self, cfg, identidad, ui, fabrica_captura=Captura, entrada=None):
        self.cfg = cfg
        self.identidad = identidad
        self.ui = ui
        self.fabrica_captura = fabrica_captura
        self.entrada = entrada
        self.escucha = self.busqueda = None
        self.relays = []                # uno por servidor intermediario
        self._estados_relay = {}
        self.sesion = None
        self._reserva = None
        self._generacion = 0
        self.reconexion = None          # sesión cortada que puede volver sin preguntar
        self.puerto_ocupado_por = None  # (pid, nombre, es_puente_remoto) si otro programa tiene el puerto
        self._fallos = []
        self._lock = threading.Lock()
        self.estado_lan = ""
        self.estado_relay = ("apagado", "")
        self.password = ""
        self._clave_temporal = None
        self._password_desde = time.time()
        self.renovacion_pendiente = False
        self.renovar_password()

    # ------------------------------------------------------------ contraseñas
    def fijar_password(self, pw: str):
        """Usada al reiniciar como administrador: conserva la misma contraseña."""
        self.password = pw
        self._clave_temporal = P.derivar_clave(pw, self.cfg.sal, temporal=True)
        # el horario de cambio sigue siendo el de la contraseña original

    def renovar_password(self):
        pw = nueva_password_temporal()
        clave = P.derivar_clave(pw, self.cfg.sal, temporal=True)
        self.password, self._clave_temporal = pw, clave
        self._password_desde = time.time()
        self.renovacion_pendiente = False
        return pw

    def proxima_renovacion(self):
        """Momento (time.time) en que la contraseña temporal se cambia sola, o None."""
        modo = self.cfg["renovar_password_cada"]
        if modo == "diaria":
            import datetime
            desde = datetime.datetime.fromtimestamp(self._password_desde)
            medianoche = (desde + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            return medianoche.timestamp()
        horas = {"12h": 12, "6h": 6, "1h": 1}.get(modo)
        return self._password_desde + horas * 3600 if horas else None

    def revisar_renovacion(self, ahora=None) -> bool:
        """Cambia la contraseña temporal si ya es la hora (la contraseña fija del
        acceso desatendido no se toca). Nunca corta una sesión: si hay una en
        curso, o una que se cortó y puede reconectarse, espera a que termine.
        Devuelve True si la cambió."""
        momento = self.proxima_renovacion()
        if momento is None or (ahora or time.time()) < momento:
            return False
        ocupado = (self.sesion is not None and self.sesion.activo) or self._reserva is not None
        if self.reconexion and time.monotonic() <= self.reconexion["vence"]:
            ocupado = True
        if ocupado:
            self.renovacion_pendiente = True
            return False
        self.renovar_password()
        auditar("contrasena_temporal_renovada", motivo=f"programada ({self.cfg['renovar_password_cada']})")
        return True

    def claves_validas(self):
        return {"temporal": self._clave_temporal, "fija": self.cfg.clave_desatendido()}

    # ------------------------------------------------------------ red
    def iniciar(self):
        self.reiniciar_red()
        if not os.environ.get("PUENTE_SIN_LISTA_SERVIDORES"):
            threading.Thread(target=self._mantener_lista_servidores, daemon=True, name="lista-servidores").start()

    def _mantener_lista_servidores(self):
        """Lee de GitHub la lista de servidores de Puente Remoto al arrancar y
        cada 6 horas; si cambió, se vuelve a registrar en los nuevos."""
        while True:
            if not self.cfg["relay_host"] and self.cfg["relay_automatico"]:
                actuales = [r.srv for r in self.relays]
                nueva = actualizar_lista()
                if nueva is not None and nueva != actuales:
                    log.info("Lista de servidores intermediarios actualizada: %s", [x.host for x in nueva])
                    self._iniciar_relays()
            time.sleep(6 * 3600)

    def _iniciar_relays(self):
        for r in self.relays:
            try:
                r.detener()
            except Exception:
                log.exception("Error al detener el cliente del servidor")
        self.relays, self._estados_relay = [], {}
        lista = servidores(self.cfg)
        for srv in lista:
            r = ClienteRelay(srv, self.cfg, self.identidad, self._entrante,
                             lambda estado, detalle, srv=srv: self._estado_relay(srv, estado, detalle))
            self.relays.append(r)
            r.start()
        if not lista:
            self.estado_relay = ("apagado", "")
            self.ui.estado_red_cambiado()

    def reiniciar_red(self):
        self.detener()
        self._generacion += 1
        if self.cfg["escucha_lan"]:
            if not self._abrir_escucha():
                threading.Thread(target=self._reintentar_escucha, args=(self._generacion,),
                                 daemon=True, name="reintento-lan").start()
            try:
                self.busqueda = RespondedorLAN(lambda: {"id": self.cfg["id"], "nombre": self.cfg["nombre"],
                                                        "puerto": self.puerto_lan,
                                                        "escucha": self.escucha is not None})
                self.busqueda.start()
            except OSError:
                log.warning("Puerto de búsqueda UDP ocupado", exc_info=True)
                self.busqueda = None
        else:
            self.estado_lan = "Desactivada"
        self._iniciar_relays()
        self.ui.estado_red_cambiado()

    @property
    def puerto_lan(self) -> int:
        """El puerto en el que se escucha de verdad (puede ser uno alternativo)."""
        return self.escucha.puerto if self.escucha else int(self.cfg["puerto"])

    def _abrir_escucha(self) -> bool:
        puerto = int(self.cfg["puerto"])
        primer_error = None
        for alternativo in range(puerto, min(puerto + PUERTOS_ALTERNATIVOS, 65535) + 1):
            try:
                self.escucha = EscuchaDirecta(alternativo, self._entrante)
            except OSError as e:
                primer_error = primer_error or e
                continue
            self.escucha.start()
            self.puerto_ocupado_por = None
            if alternativo == puerto:
                self.estado_lan = f"Escuchando en el puerto {puerto}"
            else:
                quien = proceso_en_puerto(puerto)
                nombre = f" (lo usa {quien[1]})" if quien and quien[0] == "escuchando" and quien[1] else ""
                self.estado_lan = f"Escuchando en el puerto {alternativo}: el {puerto} está ocupado{nombre}"
                log.info(self.estado_lan)
            return True
        e = primer_error
        self.escucha = None
        self.puerto_ocupado_por = None
        quien = proceso_en_puerto(puerto)
        if quien and quien[0] == "escuchando":
            propia = es_otra_instancia(quien[2]) or str(quien[1]).lower() == "puenteremoto.exe"
            self.puerto_ocupado_por = (quien[2], quien[1], propia)
            if propia:
                self.estado_lan = (f"Hay otra copia de Puente Remoto abierta (PID {quien[2]}) "
                                   f"que ocupa el puerto {puerto}")
            else:
                self.estado_lan = (f"El puerto {puerto} lo está usando otro programa: "
                                   f"{quien[1]} (PID {quien[2]})")
        elif quien:
            self.estado_lan = f"El puerto {puerto} se está liberando; reintento solo…"
        else:
            self.estado_lan = f"No se pudo usar el puerto {puerto} ({e.strerror or e}); reintento solo…"
        log.warning(self.estado_lan)
        return False

    def _reintentar_escucha(self, generacion):
        for espera in (3, 5, 10, 15, 30, 30, 60, 60, 120):
            time.sleep(espera)
            if generacion != self._generacion or self.escucha:
                return
            if self._abrir_escucha():
                log.info("Escucha en la red local recuperada")
                self.ui.estado_red_cambiado()
                return
            self.ui.estado_red_cambiado()

    def _estado_relay(self, srv, estado, detalle):
        self._estados_relay[(srv.host, srv.puerto, srv.ruta)] = (estado, detalle)
        estados = [e for e, _ in self._estados_relay.values()]
        n = len(self.relays) or 1
        conectados = estados.count("conectado")
        if conectados:
            detalle = srv.texto if n == 1 else f"{conectados} de {n} servidores"
            self.estado_relay = ("conectado", detalle)
        elif "conectando" in estados:
            self.estado_relay = ("conectando", "")
        else:
            self.estado_relay = ("error", detalle)
        self.ui.estado_red_cambiado()

    def detener(self):
        for comp in [self.escucha, self.busqueda] + list(self.relays):
            if comp:
                try:
                    comp.detener()
                except Exception:
                    log.exception("Error al detener %s", comp)
        self.escucha = self.busqueda = None
        self.relays, self._estados_relay = [], {}

    # ------------------------------------------------------------ fuerza bruta
    def _bloqueado(self, origen) -> bool:
        ip = origen.split(" ")[0]
        ahora = time.monotonic()
        with self._lock:
            self._fallos = [(t, o) for t, o in self._fallos if ahora - t < self.VENTANA_FALLOS]
            propios = sum(1 for _, o in self._fallos if o == ip)
            return propios >= self.MAX_FALLOS_ORIGEN or len(self._fallos) >= self.MAX_FALLOS_TOTAL

    def fallo_password(self, origen):
        ip = origen.split(" ")[0]
        with self._lock:
            self._fallos.append((time.monotonic(), ip))
            propios = sum(1 for _, o in self._fallos if o == ip)
        if propios == self.MAX_FALLOS_ORIGEN:
            auditar("bloqueo_por_intentos", origen=origen, minutos=self.VENTANA_FALLOS // 60)

    # ------------------------------------------------------------ sesiones
    def _entrante(self, sock, origen):
        canal = P.Canal(sock)
        if self._bloqueado(origen):
            try:
                sock.settimeout(5)
                canal.recibir_crudo(P.MAX_SALUDO)
                canal.enviar_crudo(P.canon({"app": "PuenteRemoto", "v": 2,
                                            "error": "Demasiados intentos con contraseña incorrecta. "
                                                     "Esperá 5 minutos."}))
            except (OSError, P.ErrorProtocolo):
                pass
            canal.cerrar_suave()
            return
        SesionAnfitrion(canal, origen, self, entrada=self.entrada,
                        fabrica_captura=self.fabrica_captura).ejecutar()

    def sesion_ocupada(self, sesion) -> bool:
        with self._lock:
            if self.sesion is not None and self.sesion is not sesion and self.sesion.activo:
                return True
            if self._reserva is not None and self._reserva is not sesion:
                return True
            self._reserva = sesion
            return False

    def liberar(self, sesion):
        with self._lock:
            if self._reserva is sesion:
                self._reserva = None

    VENTANA_RECONEXION = 120

    def preparar_reconexion(self, id_visor, nombre, permisos, segundos=None, token=None):
        """Durante unos minutos, el mismo visor puede volver a entrar sin que
        haya que aceptar de nuevo. Necesita la contraseña Y el secreto de un solo
        uso que recibió en la sesión cortada (el nombre y el ID los elige el otro
        equipo, así que solos no prueban nada)."""
        if not id_visor or not token:
            return
        self.reconexion = {"id": id_visor, "nombre": nombre, "permisos": dict(permisos), "token": bytes(token),
                           "vence": time.monotonic() + (segundos or self.VENTANA_RECONEXION)}

    def _es_reconexion(self, sesion):
        r = self.reconexion
        if not r or time.monotonic() > r["vence"]:
            self.reconexion = None
            return None
        token = getattr(sesion, "token_presentado", None)
        if (sesion.id_visor and sesion.id_visor == r["id"] and sesion.nombre_visor == r["nombre"]
                and token and hmac.compare_digest(token, r["token"])):
            self.reconexion = None
            return r
        return None

    def decidir(self, sesion):
        """(aceptar, motivo, permisos)."""
        cfg = self.cfg
        previa = self._es_reconexion(sesion)
        if previa:
            auditar("reconexion_aceptada", visor=sesion.nombre_visor, id_visor=sesion.id_visor,
                    origen=sesion.origen)
            return True, "", previa["permisos"]
        defecto = {"control": cfg["permiso_control"], "portapapeles": cfg["permiso_portapapeles"],
                   "archivos": cfg["permiso_archivos"]}
        if sesion.modo == "fija":
            return True, "", defecto
        if not cfg["pedir_confirmacion"]:
            return True, "", defecto
        acepta, permisos = self.ui.pedir_consentimiento(sesion)
        if not acepta:
            return False, "El usuario del equipo rechazó la conexión", defecto
        # nunca más permisos que los que permite la política
        permisos = {k: bool(permisos.get(k)) and not cfg.bloqueado(f"permiso_{k}") for k in defecto}
        return True, "", permisos

    def sesion_iniciada(self, sesion):
        with self._lock:
            self.sesion = sesion
            if self._reserva is sesion:
                self._reserva = None
        self.ui.sesion_iniciada(sesion)

    def sesion_terminada(self, sesion, motivo):
        with self._lock:
            if self.sesion is sesion:
                self.sesion = None
        # si se cortó la red, se conserva la contraseña para poder reconectar
        if sesion.corte_de_red:
            self.preparar_reconexion(sesion.id_visor, sesion.nombre_visor, sesion.permisos,
                                     token=getattr(sesion, "token_reconexion", None))
        if self.cfg["renovar_tras_sesion"] and sesion.modo == "temporal" and not sesion.corte_de_red:
            self.renovar_password()
            self.ui.password_cambiada()
        self.ui.sesion_terminada(sesion, motivo)

    def bloqueo_cambiado(self, sesion, bloqueada):
        self.ui.bloqueo_cambiado(sesion, bloqueada)

    def poner_portapapeles(self, texto):
        self.ui.poner_portapapeles(texto)

    def archivo_recibido(self, ruta):
        self.ui.archivo_recibido(ruta)

    def cortar_sesion(self, motivo="El usuario del equipo cortó la sesión"):
        s = self.sesion
        if s:
            s.terminar(motivo)
