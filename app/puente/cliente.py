"""Lado del visor (el que controla): conexión, envío y recepción."""
import hashlib
import json
import logging
import os
import queue
import socket
import struct
import threading
import time

from . import archivos as A
from . import protocolo as P
from .identidad import EquiposConocidos, huella
from .pantalla import Decodificador
from .plataforma import marcar_como_de_otro_equipo
from .red import (PUERTO_DEFECTO, SinEseEquipo, buscar_equipos, conectar_directo, conectar_por_relay, es_id,
                  separar_host_puerto)
from .registro import auditar
from .servidores import servidores

log = logging.getLogger("puente.cliente")
TROZO_ARCHIVO = 256 * 1024


def abrir_conexion(destino: str, cfg, avisar=lambda texto: None):
    """Encuentra el equipo y devuelve (socket, id_destino o '')."""
    destino = destino.strip()
    if not destino:
        raise P.ErrorProtocolo("Escribí el ID o la IP del equipo")
    if es_id(destino):
        id_dest = destino.replace(" ", "").replace("-", "")
        if id_dest == cfg["id"]:
            raise P.ErrorProtocolo("Ese es el ID de este mismo equipo")
        avisar("Buscando en la red local…")
        sin_puerto = False
        for eq in buscar_equipos(0.8):
            if str(eq.get("id")) == id_dest:
                if eq.get("escucha") is False:
                    sin_puerto = True          # está en la red pero no puede recibir conexiones
                    break
                try:
                    avisar(f"Conectando a {eq['ip']}…")
                    return conectar_directo(eq["ip"], int(eq["puerto"])), id_dest
                except OSError:
                    break
        lista = servidores(cfg)
        if lista:
            avisar("Conectando por internet…")
            try:
                return conectar_por_relay(lista, id_dest), id_dest
            except (SinEseEquipo, OSError, P.ErrorProtocolo) as e:
                if sin_puerto:
                    pass                    # abajo se explica lo de la red local
                elif isinstance(e, OSError):
                    raise P.ErrorProtocolo("No se pudo contactar al servidor intermediario")
                elif not isinstance(e, SinEseEquipo):
                    raise
                else:
                    raise P.ErrorProtocolo("Ese equipo no está conectado ahora.\n"
                                       "Fijate que tenga Puente Remoto abierto (o el ícono junto al reloj) "
                                       "y conexión a internet, y que el ID esté bien escrito.")
        if sin_puerto:
            raise P.ErrorProtocolo("Ese equipo está en tu red, pero no puede recibir conexiones: sus puertos "
                                   "los ocupan otros programas.\n"
                                   "En ese equipo tocá «Reintentar conexión» o «Cerrar el programa que "
                                   "ocupa el puerto».")
        raise P.ErrorProtocolo("No se encontró ese ID en la red local, y la conexión por internet "
                               "está desactivada (Configuración > Red e internet).")
    host, puerto = separar_host_puerto(destino, 0)
    if not puerto:
        # sin puerto escrito: se le pregunta al equipo en cuál escucha (puede usar uno alternativo)
        puerto = PUERTO_DEFECTO
        try:
            for eq in buscar_equipos(0.6, destinos=[host]):
                if eq.get("escucha") is not False:
                    puerto = int(eq["puerto"])
                    break
        except (OSError, ValueError):
            pass
    avisar(f"Conectando a {host}:{puerto}…")
    try:
        return conectar_directo(host, puerto), ""
    except socket.timeout:
        raise P.ErrorProtocolo(f"{host} no respondió. ¿Está abierto Puente Remoto allá?")
    except ConnectionRefusedError:
        raise P.ErrorProtocolo(f"{host} no está aceptando conexiones en el puerto {puerto}: Puente Remoto "
                               "está cerrado allá o su puerto lo ocupa otro programa.")
    except OSError as e:
        raise P.ErrorProtocolo(f"No se pudo conectar a {host}:{puerto}\n({e.strerror or e})")


def conectar(destino: str, password: str, cfg, conocidos: EquiposConocidos,
             confiar_en_cambio=lambda id_eq, nombre, vieja, nueva: False, avisar=lambda t: None,
             token_reconexion: bytes = None):
    """Conecta, verifica la identidad del equipo y se autentica.
    confiar_en_cambio se llama si la huella de un equipo conocido cambió."""
    if cfg.politica.get("permitir_control_saliente") is False:
        raise P.ErrorProtocolo("Tu organización no permite controlar otros equipos desde esta PC")
    sock, id_dest = abrir_conexion(destino, cfg, avisar)
    canal = P.Canal(sock)
    sock.settimeout(75)                 # el otro usuario puede tardar en aceptar
    vista = {}

    def verificar(id_eq, nombre, pub):
        estado = conocidos.estado(id_eq, pub)
        vista.update(id=id_eq, nombre=nombre, pub=pub, estado=estado)
        if estado == EquiposConocidos.CAMBIO:
            auditar("huella_cambiada", id_remoto=id_eq, nombre=nombre,
                    anterior=conocidos.huella_guardada(id_eq), nueva=huella(pub))
            if not confiar_en_cambio(id_eq, nombre, conocidos.huella_guardada(id_eq), huella(pub)):
                raise P.ErrorProtocolo("Conexión cancelada: la identidad del equipo cambió.")
        avisar("Verificando contraseña…")

    try:
        info = P.saludo_visor(canal, cfg["nombre"], cfg["id"], id_dest, password, verificar, token_reconexion)
    except (OSError, P.ErrorProtocolo) as e:
        canal.cerrar()
        auditar("conexion_saliente", destino=destino, resultado="error", motivo=str(e)[:200])
        if isinstance(e, socket.timeout):
            raise P.ErrorProtocolo("El otro equipo no respondió a tiempo")
        if isinstance(e, (ConnectionResetError, ConnectionAbortedError)):
            raise P.ErrorProtocolo(
                "El otro equipo cortó la conexión de golpe. Suele ser por una de estas causas:\n"
                "• allá ese puerto lo ocupa otro programa (por ejemplo AnyDesk usa el 7070, o una copia vieja de "
                "Puente Remoto);\n"
                "• un antivirus o firewall (por ejemplo Avast) bloquea la conexión;\n"
                "• los dos equipos tienen versiones distintas de Puente Remoto.")
        if isinstance(e, P.ConexionCerrada):
            raise P.ErrorProtocolo("El otro equipo cerró la conexión")
        if isinstance(e, P.ErrorProtocolo):
            raise
        raise P.ErrorProtocolo(f"Error de conexión: {e}")
    conocidos.recordar(vista["id"], vista["pub"], vista["nombre"])   # sólo tras autenticar
    info["huella"] = huella(vista["pub"])
    info["estado_identidad"] = vista["estado"]
    auditar("conexion_saliente", destino=destino, id_remoto=vista["id"], nombre=vista["nombre"],
            resultado="ok", huella=info["huella"])
    return SesionVisor(canal, info)


class SesionVisor:
    """Eventos (llegan desde hilos de red; la interfaz debe pasarlos a su hilo):
    al_portapapeles(texto), al_archivo(ok, mensaje), al_progreso(nombre, enviado, total),
    al_permisos(dict), al_fin(motivo).
    Transferencia (2.8.0): al_lista(dict), al_bajada(ok, mensaje, ruta),
    al_progreso_bajada(nombre, recibido, total)."""

    def __init__(self, canal: P.Canal, info: dict):
        self.canal = canal
        self.info = info
        self.nombre = str(info.get("nombre", "Equipo remoto"))
        self.id_remoto = str(info.get("id", ""))
        self.huella = info.get("huella", "")
        mons = info.get("monitores")
        self.monitores = mons if isinstance(mons, list) and mons else [{"w": 0, "h": 0}]
        permisos = info.get("permisos") if isinstance(info.get("permisos"), dict) else {}
        self.permisos = {k: bool(permisos.get(k)) for k in ("control", "portapapeles", "archivos")}
        self.decod = Decodificador()
        self.lock_imagen = threading.Lock()
        self.nuevo = False
        self.activo = False
        self.motivo_fin = ""
        self._control = queue.Queue()
        self._masivo = queue.Queue()
        self._cupo_masivo = threading.Semaphore(16)
        self.cuadros = 0
        self.inicio = time.time()
        self.al_portapapeles = self.al_archivo = self.al_progreso = None
        self.al_permisos = self.al_fin = self.al_aviso = None
        self.bloqueada = False          # Windows bloquea el control en el otro equipo
        self.estad_remota = {}          # cómo va la transmisión del otro lado (diagnóstico)
        self.al_estadisticas = None
        self.ultimo_cuadro = time.monotonic()
        self.decod_ms = 0.0
        self._ultimo_registro = time.monotonic()
        self.corte_de_red = False       # True si conviene reconectar
        self.version_remota = str(info.get("version", ""))
        self.token_reconexion = info.get("token_reconexion")   # para volver a entrar si se corta
        self.al_lista = self.al_bajada = self.al_progreso_bajada = None
        self._pedido = 0
        self._bajada = None             # la bajada en curso
        self._bajada_lista = threading.Event()
        self._bajada_cancelar = False
        # la bajada la tocan la recepción, la ventana (Cancelar) y el control de tiempo:
        # sin este candado, cancelar justo mientras llegaba un trozo cortaba toda la sesión
        self._lock_bajada = threading.RLock()
        self._envio_cancelado = False

    def iniciar(self):
        self.activo = True
        self.canal.sock.settimeout(30)
        threading.Thread(target=self._bucle_envio, daemon=True, name="visor-envio").start()
        threading.Thread(target=self._bucle_recepcion, daemon=True, name="visor-recepcion").start()

    # ------------------------------------------------------------ envío
    def enviar(self, tipo: bytes, datos: bytes = b""):
        if self.activo:
            self._control.put((tipo, datos))

    def _bucle_envio(self):
        ultimo = time.monotonic()
        try:
            while self.activo:
                try:
                    tipo, datos = self._control.get(timeout=0.02)
                    masivo = False
                except queue.Empty:
                    try:
                        tipo, datos = self._masivo.get_nowait()
                        masivo = True
                    except queue.Empty:
                        if time.monotonic() - ultimo > 5:
                            self.canal.enviar(P.T_LATIDO)
                            ultimo = time.monotonic()
                        continue
                if tipo is None:
                    break
                self.canal.enviar(tipo, datos)
                ultimo = time.monotonic()
                if masivo:
                    self._cupo_masivo.release()
        except (OSError, P.ErrorProtocolo):
            self.corte_de_red = self.corte_de_red or self.activo
            self._terminar("Se perdió la conexión")

    def mover(self, nx, ny):
        if self.permisos["control"]:
            self.enviar(P.T_MOV, struct.pack("!HH", nx, ny))

    def boton(self, boton, abajo, nx, ny):
        if self.permisos["control"]:
            self.enviar(P.T_BOTON, struct.pack("!BBHH", boton, 1 if abajo else 0, nx, ny))

    def rueda(self, delta, nx, ny):
        if self.permisos["control"]:
            self.enviar(P.T_RUEDA, struct.pack("!hHH", max(-32768, min(32767, delta)), nx, ny))

    def tecla(self, vk, abajo):
        if self.permisos["control"]:
            self.enviar(P.T_TECLA, struct.pack("!HB", vk, 1 if abajo else 0))

    def entiende_bloqueos(self) -> bool:
        """El otro equipo iguala las luces de Bloq Mayús / Num / Despl (2.9.3 o más nueva)."""
        try:
            return tuple(int(x) for x in self.version_remota.split(".")[:3]) >= (2, 9, 3)
        except ValueError:
            return False

    def igualar_bloqueos(self, estado: dict):
        if self.permisos["control"] and estado:
            self.enviar(P.T_BLOQUEOS, json.dumps({k: bool(v) for k, v in estado.items()}).encode())

    def fijar_params(self, **params):
        self.enviar(P.T_PARAMS, json.dumps(params).encode("utf-8"))

    def portapapeles(self, texto: str):
        datos = texto.encode("utf-8")
        if self.permisos["portapapeles"] and len(datos) <= 1_000_000:
            self.enviar(P.T_PORTAPAPELES, datos)

    def tomar_para_dibujar(self):
        """(imagen, zona cambiada, cursor) del último cuadro, o None si no hay nada
        nuevo. Copia sólo la zona cambiada, para soltar enseguida el cuadro."""
        with self.lock_imagen:
            if not self.nuevo or self.decod.imagen is None:
                return None
            self.nuevo = False
            img = self.decod.imagen
            zona = self.decod.tomar_sucio() or (0, 0, img.width, img.height)
            area = (zona[2] - zona[0]) * (zona[3] - zona[1])
            if area >= 0.5 * img.width * img.height:
                zona = (0, 0, img.width, img.height)
            return img.crop(zona), zona, img.size, self.decod.cursor

    def puede_transferir(self) -> bool:
        """El otro equipo entiende la transferencia en las dos direcciones (2.8.0 o más nueva)."""
        try:
            return tuple(int(x) for x in self.version_remota.split(".")[:3]) >= (2, 8, 0)
        except ValueError:
            return False

    def _nuevo_pedido(self):
        self._pedido += 1
        return self._pedido

    def listar_remoto(self, ruta: str):
        p = self._nuevo_pedido()
        self.enviar(P.T_LISTAR, json.dumps({"ruta": ruta, "pedido": p}).encode("utf-8"))
        return p

    def crear_carpeta_remota(self, ruta: str, nombre: str):
        p = self._nuevo_pedido()
        self.enviar(P.T_MKDIR, json.dumps({"ruta": ruta, "nombre": nombre, "pedido": p}).encode("utf-8"))
        return p

    def bajar_archivos(self, rutas_remotas, carpeta_local):
        """Trae archivos del otro equipo a una carpeta de este, de a uno."""
        self._bajada_cancelar = False
        threading.Thread(target=self._bajar_archivos, args=(list(rutas_remotas), carpeta_local),
                         daemon=True, name="visor-bajadas").start()

    def cancelar_bajada(self):
        self._bajada_cancelar = True
        self.enviar(P.T_BAJ_CANCELAR, b"{}")
        self._cerrar_bajada(False, "Recepción cancelada")

    def _bajar_archivos(self, rutas, carpeta):
        for ruta in rutas:
            if not self.activo or self._bajada_cancelar:
                return
            p = self._nuevo_pedido()
            self._bajada_lista.clear()
            self._bajada = {"pedido": p, "carpeta": carpeta, "nombre": os.path.basename(ruta.replace("\\", "/")),
                            "f": None, "ultimo": time.monotonic()}
            self.enviar(P.T_BAJAR, json.dumps({"ruta": ruta, "pedido": p}).encode("utf-8"))
            while self.activo and not self._bajada_lista.wait(1.0):
                b = self._bajada
                if b and time.monotonic() - b["ultimo"] > 60:
                    self.enviar(P.T_BAJ_CANCELAR, b"{}")
                    self._cerrar_bajada(False, f"{b['nombre']}: el otro equipo dejó de responder")

    def _cerrar_bajada(self, *a, **k):
        with self._lock_bajada:
            return self._cerrar_bajada_sin_lock(*a, **k)

    def _bajada_inicio(self, r):
        with self._lock_bajada:
            return self._bajada_inicio_sin_lock(r)

    def _bajada_datos(self, datos):
        with self._lock_bajada:
            return self._bajada_datos_sin_lock(datos)

    def _bajada_fin(self, r):
        with self._lock_bajada:
            return self._bajada_fin_sin_lock(r)

    def _cerrar_bajada_sin_lock(self, ok, mensaje, ruta=""):
        b, self._bajada = self._bajada, None
        if b and b.get("f"):
            try:
                b["f"].close()
            except OSError:
                pass
            if not ok:
                try:
                    os.remove(b["parte"])
                except OSError:
                    pass
        self._bajada_lista.set()
        if b is not None and self.al_bajada:
            self.al_bajada(ok, mensaje, ruta)

    def _bajada_inicio_sin_lock(self, r):
        b = self._bajada
        if not b or r.get("pedido") != b["pedido"]:
            return
        if r.get("error"):
            self._cerrar_bajada(False, str(r["error"])[:300])
            return
        try:
            tam = int(r.get("tam", -1))
        except (TypeError, ValueError):
            tam = -1
        nombre = A.nombre_seguro(str(r.get("nombre") or b["nombre"]))
        try:
            from .plataforma import espacio_libre
            if tam < 0:
                raise OSError("tamaño inválido")
            if espacio_libre(b["carpeta"]) < tam + 100 * 1024 * 1024:
                self.enviar(P.T_BAJ_CANCELAR, b"{}")
                self._cerrar_bajada(False, f"{nombre}: no hay espacio suficiente en este equipo")
                return
            final = A.ruta_libre(b["carpeta"], nombre)
            b.update({"nombre": nombre, "final": final, "parte": final + ".parte", "tam": tam, "rec": 0,
                      "sha": hashlib.sha256(), "ultimo": time.monotonic()})
            b["f"] = open(b["parte"], "xb")
        except OSError as e:
            self.enviar(P.T_BAJ_CANCELAR, b"{}")
            self._cerrar_bajada(False, f"No se pudo guardar {nombre}: {e.strerror or e}")
            return
        if self.al_progreso_bajada:
            self.al_progreso_bajada(nombre, 0, tam)

    def _bajada_datos_sin_lock(self, datos):
        b = self._bajada
        if not b or not b.get("f"):
            return
        if b["rec"] + len(datos) > b["tam"]:
            self.enviar(P.T_BAJ_CANCELAR, b"{}")
            self._cerrar_bajada(False, f"{b['nombre']}: llegaron más datos de los anunciados")
            return
        try:
            b["f"].write(datos)
        except OSError as e:
            self.enviar(P.T_BAJ_CANCELAR, b"{}")
            self._cerrar_bajada(False, f"Error al escribir {b['nombre']}: {e.strerror or e}")
            return
        b["sha"].update(datos)
        b["rec"] += len(datos)
        ahora = time.monotonic()
        if self.al_progreso_bajada and ahora - b.get("aviso", 0) > 0.25:
            b["aviso"] = ahora
            self.al_progreso_bajada(b["nombre"], b["rec"], b["tam"])
        b["ultimo"] = ahora

    def _bajada_fin_sin_lock(self, r):
        b = self._bajada
        if not b or r.get("pedido") != b["pedido"] or not b.get("f"):
            return
        try:
            b["f"].close()
        except OSError:
            pass
        if b["rec"] != b["tam"] or r.get("sha256") != b["sha"].hexdigest():
            self._cerrar_bajada(False, f"{b['nombre']}: llegó incompleto o dañado")
            return
        try:
            os.replace(b["parte"], b["final"])
        except OSError as e:
            self._cerrar_bajada(False, f"No se pudo guardar {b['nombre']}: {e.strerror or e}")
            return
        b["f"] = None
        auditar("archivo_recibido_del_equipo", origen=self.id_remoto or self.nombre, archivo=b["final"],
                bytes=b["tam"], sha256=r.get("sha256"))
        if self.al_progreso_bajada:
            self.al_progreso_bajada(b["nombre"], b["tam"], b["tam"])
        marcar_como_de_otro_equipo(b["final"])
        self._cerrar_bajada(True, os.path.basename(b["final"]), b["final"])

    def cancelar_envio(self):
        """Corta el envío en curso: el otro equipo borra lo que llegó a medias."""
        self._envio_cancelado = True

    def enviar_archivos(self, rutas, carpeta_remota=""):
        self._envio_cancelado = False
        threading.Thread(target=self._enviar_archivos, args=(list(rutas), carpeta_remota), daemon=True,
                         name="visor-archivos").start()

    def _enviar_archivos(self, rutas, carpeta_remota=""):
        for ruta in rutas:
            if not self.activo or self._envio_cancelado:
                return
            nombre = os.path.basename(ruta)
            try:
                total = os.path.getsize(ruta)
                sha = hashlib.sha256()
                with open(ruta, "rb") as f:
                    inicio = {"nombre": nombre, "tam": total}
                    if carpeta_remota:
                        inicio["carpeta"] = carpeta_remota
                    self._encolar_masivo(P.T_ARCH_INICIO, json.dumps(inicio).encode("utf-8"))
                    enviado, ultimo_aviso = 0, 0.0
                    while self.activo and enviado < total:
                        if self._envio_cancelado:
                            self._encolar_masivo(P.T_ARCH_FIN, json.dumps({"sha256": "", "cancelado": True}).encode())
                            auditar("archivo_envio_cancelado", destino=self.id_remoto or self.nombre, archivo=nombre)
                            return
                        trozo = f.read(min(TROZO_ARCHIVO, total - enviado))
                        if not trozo:
                            break
                        sha.update(trozo)
                        self._encolar_masivo(P.T_ARCH_DATOS, trozo)
                        enviado += len(trozo)
                        if self.al_progreso and time.monotonic() - ultimo_aviso > 0.25:
                            self.al_progreso(nombre, enviado, total)
                            ultimo_aviso = time.monotonic()
                    self._encolar_masivo(P.T_ARCH_FIN, json.dumps({"sha256": sha.hexdigest()}).encode())
                    if self.al_progreso:
                        self.al_progreso(nombre, enviado, total)
                auditar("archivo_enviado", destino=self.id_remoto or self.nombre, archivo=nombre,
                        bytes=total, sha256=sha.hexdigest())
            except OSError as e:
                if self.al_archivo:
                    self.al_archivo(False, f"No se pudo leer {nombre}: {e.strerror or e}")

    def _encolar_masivo(self, tipo, datos):
        while self.activo:
            if self._cupo_masivo.acquire(timeout=0.5):
                self._masivo.put((tipo, datos))
                return

    # ------------------------------------------------------------ recepción
    def _bucle_recepcion(self):
        try:
            while self.activo:
                tipo, datos = self.canal.recibir()
                if tipo == P.T_CUADRO:
                    t0 = time.monotonic()
                    preparado = self.decod.preparar(datos)      # descomprime sin trabar el dibujo
                    self.decod_ms = 0.9 * self.decod_ms + 0.1 * (time.monotonic() - t0) * 1000
                    self.ultimo_cuadro = time.monotonic()
                    with self.lock_imagen:
                        self.decod.aplicar_preparado(preparado)
                        self.nuevo = True
                    # se confirma al recibirlo (no al dibujarlo): el otro equipo ya
                    # prepara el siguiente mientras acá se dibuja el último
                    self.enviar(P.T_ACK, b"\x00\x01")
                    self.cuadros += 1
                elif tipo == P.T_ESTADISTICAS:
                    r = P.cargar_json(datos)
                    self.estad_remota = {k: v for k, v in r.items() if isinstance(v, (int, float, bool))}
                    if time.monotonic() - self._ultimo_registro >= 60:
                        self._ultimo_registro = time.monotonic()
                        log.info("Sesión (visor): cuadros=%s descomprimir=%.1f ms; otro equipo: %s",
                                 self.cuadros, self.decod_ms, self.estad_remota)
                    if self.al_estadisticas:
                        self.al_estadisticas(dict(self.estad_remota))
                elif tipo == P.T_PORTAPAPELES:
                    if self.al_portapapeles and self.permisos["portapapeles"]:
                        self.al_portapapeles(datos.decode("utf-8", "replace"))
                elif tipo == P.T_BAJ_DATOS:
                    self._bajada_datos(datos)
                elif tipo == P.T_BAJ_INICIO:
                    self._bajada_inicio(P.cargar_json(datos))
                elif tipo == P.T_BAJ_FIN:
                    self._bajada_fin(P.cargar_json(datos))
                elif tipo == P.T_LISTA:
                    if self.al_lista:
                        self.al_lista(P.cargar_json(datos))
                elif tipo == P.T_ARCH_RESULT:
                    r = P.cargar_json(datos)
                    if self.al_archivo:
                        self.al_archivo(bool(r.get("ok")), str(r.get("mensaje", ""))[:300])
                elif tipo == P.T_PERMISOS:
                    r = P.cargar_json(datos)
                    self.permisos = {k: bool(r.get(k)) for k in self.permisos}
                    if self.al_permisos:
                        self.al_permisos(dict(self.permisos))
                elif tipo == P.T_AVISO:
                    r = P.cargar_json(datos)
                    self.bloqueada = bool(r.get("bloqueado"))
                    if self.al_aviso:
                        self.al_aviso(dict(r))
                elif tipo == P.T_SALIR:
                    r = P.cargar_json(datos)
                    self.corte_de_red = bool(r.get("reconectar"))
                    motivo = str(r.get("motivo", ""))[:200]
                    self._terminar(motivo or "El otro equipo cerró la sesión", avisar=False)
                    return
        except socket.timeout:
            self.corte_de_red = self.corte_de_red or self.activo
            self._terminar("El otro equipo dejó de responder", avisar=False)
        except (OSError, P.ErrorProtocolo, ValueError, struct.error) as e:
            log.info("Recepción terminada: %s", e)
            self.corte_de_red = self.corte_de_red or self.activo
            self._terminar("Se perdió la conexión" if self.activo else self.motivo_fin, avisar=False)
        except Exception:
            log.exception("Error inesperado en el visor")
            self._terminar("Error interno (ver registro)", avisar=False)

    # ------------------------------------------------------------ fin
    def cerrar(self, motivo="Sesión cerrada por el visor"):
        if not self.activo:
            # sesión que nunca arrancó (por ejemplo, reconexión cancelada): igual hay que soltarla
            if not self.canal.cerrado:
                try:
                    self.canal.enviar_json(P.T_SALIR, {"motivo": ""})
                except Exception:
                    pass
                self._cerrar_ordenado()
            return
        self._terminar(motivo, avisar=True)

    def _cerrar_ordenado(self):
        """Cierre ordenado en segundo plano (no traba la ventana): en Windows un
        cierre de golpe puede borrar el aviso de fin, y el otro equipo lo tomaría
        como un corte de red (no renovaría la contraseña)."""
        threading.Thread(target=self.canal.cerrar_suave, args=(1.5,), daemon=True, name="cierre").start()

    def _terminar(self, motivo, avisar=False):
        if not self.activo:
            return
        self.activo = False
        self.motivo_fin = motivo
        self._control.put((None, None))
        if self._bajada:
            self._cerrar_bajada(False, "La sesión terminó")
        if avisar:
            try:
                self.canal.enviar_json(P.T_SALIR, {"motivo": ""})
            except Exception:
                pass
            self._cerrar_ordenado()
        else:
            self.canal.cerrar()
        auditar("sesion_saliente_fin", destino=self.id_remoto or self.nombre, motivo=motivo,
                duracion_s=int(time.time() - self.inicio))
        if self.al_fin:
            self.al_fin(motivo)
