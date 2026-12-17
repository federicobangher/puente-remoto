"""Conexiones: escucha directa en la red local, servidor intermediario
(relay) con desafío-respuesta, firma y TLS opcional, y búsqueda de equipos."""
import hashlib
import hmac
import json
import logging
import select
import socket
import ssl
import threading
import time

from . import APP, VERSION
from .plataforma import puerto_exclusivo
from .protocolo import (ConexionCerrada, ErrorProtocolo, b64, configurar_socket, de_b64,
                        enviar_linea_json, leer_linea_json)

log = logging.getLogger("puente.red")
PUERTO_DESCUBRIMIENTO = 7071
PUERTO_DEFECTO = 47070
PUERTOS_ALTERNATIVOS = 9        # si el puerto está ocupado se prueba con los 9 siguientes
PREGUNTA = b"PUENTE-REMOTO-2?"
# Conexiones entrantes por servidor intermediario atendidas a la vez (como en la red local)
_CUPO_RELAY = threading.BoundedSemaphore(8)


# ================================================================= directo
class EscuchaDirecta(threading.Thread):
    def __init__(self, puerto: int, al_conectar, max_simultaneas: int = 8):
        super().__init__(daemon=True, name="escucha-lan")
        self.puerto = puerto
        self.al_conectar = al_conectar
        self.activo = True
        self._cupo = threading.BoundedSemaphore(max_simultaneas)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        puerto_exclusivo(self.sock)
        try:
            self.sock.bind(("0.0.0.0", puerto))
        except OSError:
            # Con uso exclusivo, Windows no deja volver a abrir el puerto mientras
            # quedan conexiones anteriores cerrándose: se intenta en modo normal.
            self.sock.close()
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.bind(("0.0.0.0", puerto))
            log.info("Puerto %s abierto en modo compartido (había conexiones cerrándose)", puerto)
        self.sock.listen(16)

    def run(self):
        while self.activo:
            try:
                cli, origen = self.sock.accept()
            except OSError:
                break
            if not self._cupo.acquire(blocking=False):
                log.warning("Demasiadas conexiones simultáneas: se rechaza %s", origen[0])
                cli.close()
                continue
            threading.Thread(target=self._atender, args=(cli, origen[0]), daemon=True,
                             name=f"entrante-{origen[0]}").start()

    def _atender(self, cli, origen):
        try:
            self.al_conectar(cli, origen)
        except Exception:
            log.exception("Error atendiendo conexión de %s", origen)
            try:
                cli.close()
            except OSError:
                pass
        finally:
            self._cupo.release()

    def detener(self):
        self.activo = False
        for accion in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                accion()
            except OSError:
                pass
        if self.is_alive() and threading.current_thread() is not self:
            self.join(2)


def conectar_directo(host: str, puerto: int, espera: float = 8.0) -> socket.socket:
    sock = socket.create_connection((host, puerto), timeout=espera)
    configurar_socket(sock)
    return sock


# ================================================================= relay
def normalizar_huella_tls(texto: str) -> str:
    return "".join(c for c in texto.lower() if c in "0123456789abcdef")


class SocketTLS:
    """Conexión TLS que se puede usar desde varios hilos a la vez (uno mandando la
    imagen y otro recibiendo confirmaciones). Un objeto SSL no admite eso: cuando el
    servidor renueva claves en medio de la sesión (Cloudflare lo hace), mandar y
    recibir al mismo tiempo rompía la conexión (WinError 10035 en Windows).
    Acá el SSL trabaja sin bloquear y siempre de a un hilo por vez; las esperas se
    hacen afuera del candado, así ninguno de los dos lados frena al otro."""

    TROZO = 65536

    def __init__(self, ssock):
        self._s = ssock
        self._timeout = ssock.gettimeout()
        ssock.setblocking(False)
        self._lock = threading.Lock()
        self._cerrado = False

    def _limite(self):
        return None if self._timeout is None else time.monotonic() + self._timeout

    def _esperar(self, leer: bool, limite):
        if self._cerrado:
            raise OSError("conexión cerrada")
        restante = None if limite is None else limite - time.monotonic()
        if restante is not None and restante <= 0:
            raise socket.timeout("timed out")
        espera = 0.5 if restante is None else min(restante, 0.5)   # revisa seguido si se cerró
        try:
            r, w, x = select.select([self._s] if leer else [], [] if leer else [self._s], [self._s], espera)
        except (OSError, ValueError):
            if self._cerrado:
                raise OSError("conexión cerrada")
            raise

    def recv(self, n):
        limite = self._limite()
        while True:
            with self._lock:
                try:
                    return self._s.recv(n)
                except ssl.SSLWantReadError:
                    leer = True
                except ssl.SSLWantWriteError:
                    leer = False
                except BlockingIOError:
                    leer = True
            self._esperar(leer, limite)

    def sendall(self, datos):
        vista = memoryview(datos)
        limite = self._limite()
        while vista:
            trozo = vista[:self.TROZO]
            with self._lock:
                try:
                    enviados = self._s.send(trozo)
                except ssl.SSLWantWriteError:
                    enviados, leer = 0, False
                except ssl.SSLWantReadError:
                    enviados, leer = 0, True
                except BlockingIOError:
                    enviados, leer = 0, False
            if enviados:
                vista = vista[enviados:]
                limite = self._limite()            # hubo avance: el plazo vuelve a empezar
            else:
                self._esperar(leer, limite)

    def send(self, datos):
        self.sendall(datos)
        return len(datos)

    def settimeout(self, t):
        self._timeout = t

    def gettimeout(self):
        return self._timeout

    def setsockopt(self, *a):
        self._s.setsockopt(*a)

    def getpeercert(self, *a, **k):
        return self._s.getpeercert(*a, **k)

    def getpeername(self):
        return self._s.getpeername()

    def fileno(self):
        return self._s.fileno()

    def shutdown(self, como):
        with self._lock:
            self._s.shutdown(como)

    def close(self):
        self._cerrado = True
        try:
            self._s.close()
        except OSError:
            pass


class SocketWS:
    """Un socket que habla WebSocket por debajo (para servidores detrás de
    Cloudflare Tunnel). Ofrece lo que usa el resto del programa: recv, sendall,
    settimeout, shutdown, close y setsockopt."""

    GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    MAX_TRAMA = 4 * 1024 * 1024

    def __init__(self, sock, sobrante=b""):
        self._s = sock
        self._crudo = bytearray(sobrante)     # bytes recibidos aún sin procesar
        self._datos = bytearray()             # contenido listo para recv()
        self._frag = bytearray()
        self._fin = False
        self._lock_tx = threading.Lock()
        self._lock_rx = threading.Lock()
        self._cerrado_tx = False

    # ---- envío
    @staticmethod
    def _trama(opcode: int, datos: bytes) -> bytes:
        import os as _os
        n = len(datos)
        if n < 126:
            cab = bytes([0x80 | opcode, 0x80 | n])
        elif n < 65536:
            cab = bytes([0x80 | opcode, 0x80 | 126]) + n.to_bytes(2, "big")
        else:
            cab = bytes([0x80 | opcode, 0x80 | 127]) + n.to_bytes(8, "big")
        mascara = _os.urandom(4)
        datos = bytes(datos)
        if n:
            m = (mascara * (n // 4 + 1))[:n]
            datos = (int.from_bytes(datos, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")
        return cab + mascara + datos

    def _enviar_trama(self, opcode, datos=b""):
        with self._lock_tx:
            if self._cerrado_tx:
                raise OSError("conexión cerrada")
            self._s.sendall(self._trama(opcode, bytes(datos)))

    MAX_ENVIO = 512 * 1024          # el servidor acepta tramas de hasta 2 MB: se manda en partes

    def sendall(self, datos):
        datos = memoryview(datos)
        for i in range(0, len(datos), self.MAX_ENVIO):
            self._enviar_trama(0x2, datos[i:i + self.MAX_ENVIO])

    def send(self, datos):
        self.sendall(datos)
        return len(datos)

    # ---- recepción
    def _procesar(self):
        """Saca del búfer crudo todas las tramas completas."""
        while True:
            c = self._crudo
            if len(c) < 2:
                return
            b0, b1 = c[0], c[1]
            n, pos = b1 & 0x7F, 2
            if n == 126:
                if len(c) < 4:
                    return
                n, pos = int.from_bytes(c[2:4], "big"), 4
            elif n == 127:
                if len(c) < 10:
                    return
                n, pos = int.from_bytes(c[2:10], "big"), 10
            if b1 & 0x80 or n > self.MAX_TRAMA:
                raise ErrorProtocolo("Respuesta inválida del servidor (WebSocket)")
            if len(c) < pos + n:
                return
            datos = bytes(c[pos:pos + n])
            del c[:pos + n]
            opcode = b0 & 0x0F
            if opcode == 0x8:
                self._fin = True
                return
            if opcode == 0x9:
                try:
                    self._enviar_trama(0xA, datos[:125])
                except OSError:
                    pass
            elif opcode in (0x0, 0x1, 0x2):
                self._frag += datos
                if b0 & 0x80:
                    self._datos += self._frag
                    self._frag = bytearray()

    def recv(self, n):
        with self._lock_rx:
            self._procesar()          # puede haber tramas completas ya recibidas (p. ej. junto al saludo)
            while not self._datos and not self._fin:
                trozo = self._s.recv(262144)          # respeta el settimeout del socket
                if not trozo:
                    self._fin = True
                    break
                self._crudo += trozo
                self._procesar()
            datos = bytes(self._datos[:n])
            del self._datos[:n]
            return datos

    # ---- resto
    def settimeout(self, t):
        self._s.settimeout(t)

    def gettimeout(self):
        return self._s.gettimeout()

    def setsockopt(self, *a):
        self._s.setsockopt(*a)

    def getpeercert(self, *a, **k):
        return self._s.getpeercert(*a, **k)

    def shutdown(self, como):
        try:
            self._enviar_trama(0x8, (1000).to_bytes(2, "big"))
        except OSError:
            pass
        with self._lock_tx:
            self._cerrado_tx = True
        if como == socket.SHUT_RDWR:
            self._s.shutdown(como)

    def close(self):
        if not self._cerrado_tx:
            try:
                self.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        self._s.close()


def _abrir_ws(srv, espera=10):
    """Conexión wss:// (TLS con certificado público verificado + saludo WebSocket)."""
    import base64
    import os as _os
    crudo = socket.create_connection((srv.host, int(srv.puerto)), timeout=espera)
    configurar_socket(crudo)
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        sock = ctx.wrap_socket(crudo, server_hostname=srv.host)
    except (ssl.SSLError, OSError) as e:
        crudo.close()
        raise ErrorProtocolo(f"No se pudo establecer una conexión segura con el servidor ({e})")
    clave = base64.b64encode(_os.urandom(16))
    anfitrion = srv.host if int(srv.puerto) == 443 else f"{srv.host}:{srv.puerto}"
    pedido = (f"GET {srv.ruta} HTTP/1.1\r\nHost: {anfitrion}\r\nUpgrade: websocket\r\n"
              f"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
              f"User-Agent: PuenteRemoto/{VERSION}\r\nSec-WebSocket-Key: ").encode() + clave + b"\r\n\r\n"
    try:
        sock.sendall(pedido)
        resp = b""
        while b"\r\n\r\n" not in resp:
            trozo = sock.recv(4096)
            if not trozo:
                raise ConexionCerrada("El servidor cerró la conexión")
            resp += trozo
            if len(resp) > 16384:
                raise ErrorProtocolo("Respuesta inválida del servidor")
    except (OSError, ConexionCerrada) as e:
        sock.close()
        raise ErrorProtocolo(f"El servidor intermediario no respondió ({e})")
    cab, sobrante = resp.split(b"\r\n\r\n", 1)
    lineas = cab.decode("latin-1").split("\r\n")
    esperado = base64.b64encode(hashlib.sha1(clave + SocketWS.GUID).digest()).decode()
    campos = {}
    for l in lineas[1:]:
        if ":" in l:
            k, v = l.split(":", 1)
            campos[k.strip().lower()] = v.strip()
    if " 101" not in lineas[0] or campos.get("sec-websocket-accept") != esperado:
        sock.close()
        estado = lineas[0][:60] if lineas else "?"
        raise ErrorProtocolo(f"El servidor intermediario no está disponible ({estado})")
    return SocketWS(SocketTLS(sock), sobrante)


def _abrir_relay(srv, espera=10):
    if getattr(srv, "transporte", "tcp") == "ws":
        return _abrir_ws(srv, espera)
    host, puerto, tls, huella_tls = srv.host, srv.puerto, srv.tls, srv.huella
    crudo = socket.create_connection((host, int(puerto)), timeout=espera)
    configurar_socket(crudo)
    if not tls:
        return crudo
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    esperada = normalizar_huella_tls(huella_tls or "")
    if esperada:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE        # se verifica la huella fijada a mano
    else:
        ctx.load_default_certs()
    try:
        sock = ctx.wrap_socket(crudo, server_hostname=host if not esperada else None)
    except (ssl.SSLError, OSError) as e:
        crudo.close()
        raise ErrorProtocolo(f"No se pudo establecer TLS con el servidor ({e})")
    if esperada:
        real = hashlib.sha256(sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(real, esperada):
            sock.close()
            raise ErrorProtocolo("La huella TLS del servidor intermediario NO coincide. "
                                 "Posible suplantación: conexión cancelada.")
    return SocketTLS(sock)


def _auth(clave: str, reto: bytes) -> str:
    if not clave:
        return ""
    return b64(hmac.new(clave.encode("utf-8"), b"PR2-relay" + reto, hashlib.sha256).digest())


def _leer_reto(sock) -> bytes:
    hola = leer_linea_json(sock)
    if hola.get("app") != APP or hola.get("v") != 2:
        raise ErrorProtocolo("El servidor intermediario no es compatible (actualizalo)")
    reto = de_b64(hola.get("reto"))
    if len(reto) != 32:
        raise ErrorProtocolo("Servidor intermediario inválido")
    return reto


def _conectar_un_relay(srv, id_destino: str, espera: float) -> socket.socket:
    sock = _abrir_relay(srv)
    try:
        sock.settimeout(espera)
        reto = _leer_reto(sock)
        enviar_linea_json(sock, {"op": "conectar", "id": id_destino, "auth": _auth(srv.clave, reto)})
        resp = leer_linea_json(sock)
    except (OSError, ErrorProtocolo) as e:
        sock.close()
        if isinstance(e, ErrorProtocolo) and not isinstance(e, ConexionCerrada):
            raise
        raise ErrorProtocolo("El servidor intermediario no respondió")
    if not resp.get("ok"):
        sock.close()
        motivo = resp.get("motivo") or "El servidor rechazó la conexión"
        if "no está conectado" in motivo:
            raise SinEseEquipo(motivo)
        raise ErrorProtocolo(motivo)
    return sock


class SinEseEquipo(ErrorProtocolo):
    """El servidor respondió, pero ese ID no está conectado a él."""


def conectar_por_relay(servidores, id_destino: str, espera: float = 25.0) -> socket.socket:
    """Prueba los servidores en orden: el equipo puede estar registrado en cualquiera."""
    ultimo = None
    for srv in servidores:
        try:
            return _conectar_un_relay(srv, id_destino, espera)
        except SinEseEquipo as e:
            ultimo = e
        except (OSError, ErrorProtocolo) as e:
            log.info("Servidor %s: %s", srv.host, e)
            if ultimo is None or not isinstance(ultimo, SinEseEquipo):
                ultimo = e if isinstance(e, ErrorProtocolo) else ErrorProtocolo(
                    "No se pudo contactar al servidor intermediario")
    raise ultimo or ErrorProtocolo("No hay servidor intermediario")


class ClienteRelay(threading.Thread):
    """Mantiene este equipo registrado en el servidor intermediario."""

    def __init__(self, srv, cfg, identidad, al_conectar, al_estado):
        super().__init__(daemon=True, name="relay")
        self.srv = srv
        self.cfg = cfg
        self.identidad = identidad
        self.al_conectar = al_conectar
        self.al_estado = al_estado
        self.activo = True
        self.sock = None

    def run(self):
        espera = 3
        while self.activo:
            try:
                self.al_estado("conectando", "")
                self._sesion()
                espera = 3
            except (OSError, ConexionCerrada):
                self.al_estado("error", "Sin conexión con el servidor")
                espera = min(60, espera * 2)
            except ErrorProtocolo as e:
                log.warning("Relay: %s", e)
                self.al_estado("error", str(e))
                espera = 60
            except Exception:
                log.exception("Relay: error inesperado")
                self.al_estado("error", "Error inesperado (ver registro)")
                espera = 60
            finally:
                self._cerrar()
            fin = time.monotonic() + espera
            while self.activo and time.monotonic() < fin:
                time.sleep(0.2)

    def _cerrar(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _sesion(self):
        cfg, srv = self.cfg, self.srv
        self.sock = _abrir_relay(srv)
        self.sock.settimeout(15)
        reto = _leer_reto(self.sock)
        firma = self.identidad.firmar(b"PR2-relay-registro" + reto + cfg["id"].encode())
        enviar_linea_json(self.sock, {"op": "registrar", "id": cfg["id"],
                                      "ident": b64(self.identidad.publica), "firma": b64(firma),
                                      "auth": _auth(srv.clave, reto)})
        resp = leer_linea_json(self.sock)
        if not resp.get("ok"):
            raise ErrorProtocolo(resp.get("motivo") or "Registro rechazado")
        log.info("Registrado en el servidor intermediario %s", srv.host)
        self.al_estado("conectado", "")
        self.sock.settimeout(1.0)
        ultimo_ping = ultimo_dato = time.monotonic()
        buf = b""
        while self.activo:
            if time.monotonic() - ultimo_ping > 25:
                enviar_linea_json(self.sock, {"op": "ping"})
                ultimo_ping = time.monotonic()
            if time.monotonic() - ultimo_dato > 80:
                raise ConexionCerrada("Servidor sin respuesta")
            try:
                trozo = self.sock.recv(4096)
            except socket.timeout:
                continue
            except ssl.SSLWantReadError:
                continue
            if not trozo:
                raise ConexionCerrada("Servidor desconectado")
            ultimo_dato = time.monotonic()
            buf += trozo
            if len(buf) > 65536:
                raise ErrorProtocolo("Respuesta inválida del servidor")
            while b"\n" in buf:
                linea, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(linea.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(msg, dict) and msg.get("op") == "entrante":
                    threading.Thread(target=self._unir, daemon=True, name="relay-unir",
                                     args=(str(msg.get("token", ""))[:64],
                                           str(msg.get("origen", "internet"))[:64])).start()

    def _unir(self, token, origen):
        if not _CUPO_RELAY.acquire(blocking=False):
            log.warning("Demasiadas conexiones simultáneas por el servidor: se ignora una de %s", origen)
            return
        try:
            self._unir_con_cupo(token, origen)
        finally:
            _CUPO_RELAY.release()

    def _unir_con_cupo(self, token, origen):
        srv = self.srv
        try:
            sock = _abrir_relay(srv)
            sock.settimeout(15)
            reto = _leer_reto(sock)
            enviar_linea_json(sock, {"op": "unir", "token": token, "auth": _auth(srv.clave, reto)})
            resp = leer_linea_json(sock)
            if not resp.get("ok"):
                sock.close()
                return
        except (OSError, ErrorProtocolo):
            log.warning("No se pudo atender una conexión entrante por el servidor", exc_info=True)
            return
        try:
            self.al_conectar(sock, f"{origen} (vía servidor)")
        except Exception:
            log.exception("Error en sesión entrante por el servidor")
            sock.close()

    def detener(self):
        self.activo = False
        self._cerrar()


# ================================================================= búsqueda LAN
class RespondedorLAN(threading.Thread):
    def __init__(self, obtener_datos):
        super().__init__(daemon=True, name="busqueda-lan")
        self.obtener_datos = obtener_datos
        self.activo = True
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        puerto_exclusivo(self.sock)
        try:
            self.sock.bind(("0.0.0.0", PUERTO_DESCUBRIMIENTO))
        except OSError:
            self.sock.close()
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.bind(("0.0.0.0", PUERTO_DESCUBRIMIENTO))
        self._ultimas = {}

    def run(self):
        while self.activo:
            try:
                datos, origen = self.sock.recvfrom(512)
            except OSError:
                break
            if not datos.startswith(PREGUNTA):
                continue
            ahora = time.monotonic()
            if ahora - self._ultimas.get(origen[0], 0) < 0.3:      # anti-inundación
                continue
            self._ultimas[origen[0]] = ahora
            if len(self._ultimas) > 1000:
                self._ultimas.clear()
            try:
                self.sock.sendto(json.dumps(dict(self.obtener_datos(), app=APP)).encode(), origen)
            except OSError:
                pass

    def detener(self):
        self.activo = False
        for accion in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                accion()
            except OSError:
                pass
        if self.is_alive() and threading.current_thread() is not self:
            self.join(2)


def ip_local() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _destinos_broadcast():
    destinos = {"255.255.255.255"}
    ips = set()
    try:
        ips.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    ips.add(ip_local())
    for ip in ips:
        if not ip.startswith("127."):
            destinos.add(ip.rsplit(".", 1)[0] + ".255")
    return destinos


def buscar_equipos(espera: float = 1.2, destinos=None):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.2)
    for d in (destinos or _destinos_broadcast()):
        try:
            s.sendto(PREGUNTA, (d, PUERTO_DESCUBRIMIENTO))
        except OSError:
            pass
    vistos, fin = {}, time.monotonic() + espera
    while time.monotonic() < fin:
        try:
            datos, origen = s.recvfrom(2048)
        except socket.timeout:
            continue
        except OSError:
            break
        try:
            info = json.loads(datos.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if (isinstance(info, dict) and info.get("app") == APP and str(info.get("id", "")).isdigit()
                and isinstance(info.get("puerto"), int)):
            info["ip"] = origen[0]
            info["nombre"] = str(info.get("nombre", "?"))[:64]
            vistos[str(info["id"])] = info
    s.close()
    return sorted(vistos.values(), key=lambda i: i["nombre"].lower())


def es_id(texto: str) -> bool:
    limpio = texto.replace(" ", "").replace("-", "")
    return limpio.isdigit() and len(limpio) == 9


def separar_host_puerto(texto: str, puerto_def: int):
    texto = texto.strip()
    if texto.count(":") == 1:
        h, p = texto.split(":")
        if p.isdigit() and 0 < int(p) < 65536:
            return h.strip(), int(p)
    return texto, puerto_def
