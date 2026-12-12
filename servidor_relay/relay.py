#!/usr/bin/env python3
"""Servidor intermediario (relay) de Puente Remoto 2.

Une dos conexiones salientes (equipo controlado y visor) para que se
puedan conectar entre redes distintas. El contenido ya viene cifrado de
punta a punta: el servidor no ve pantalla, teclado ni contraseñas.

Seguridad:
  - La clave del servidor nunca viaja: desafío-respuesta HMAC-SHA256.
  - Cada ID queda atado a la clave pública Ed25519 del equipo que lo
    registró primero (nadie puede "robar" un ID).
  - TLS opcional (--cert/--clave-tls) para ocultar IDs y metadatos.
  - Límites por IP, conexiones totales, tokens de un solo uso con
    vencimiento, túneles con tiempo máximo de inactividad.

Requisitos: Python 3.8+ (para --cert hace falta sólo el módulo ssl
estándar). Sin librerías externas: la firma Ed25519 se verifica con
'cryptography' si está instalada; si no, se acepta sólo con --sin-firmas.

Uso:  python3 relay.py --puerto 7075 --clave CLAVE [--cert c.pem --clave-tls k.pem]

Herramienta creada por Federico Bangher.
"""
import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import ssl
import time

APP = "PuenteRemoto"
VERSION = 2
log = logging.getLogger("relay")

try:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    def firma_valida(pub: bytes, firma: bytes, datos: bytes) -> bool:
        try:
            Ed25519PublicKey.from_public_bytes(pub).verify(firma, datos)
            return True
        except (InvalidSignature, ValueError):
            return False
    HAY_FIRMAS = True
except ImportError:      # pragma: no cover
    HAY_FIRMAS = False

    def firma_valida(pub, firma, datos):
        return False


def _b64(texto) -> bytes:
    if not isinstance(texto, str):
        raise ValueError("no es texto")
    return base64.b64decode(texto.encode("ascii"), validate=True)


class Relay:
    def __init__(self, clave: str, archivo_ids: str, verificar_firmas=True,
                 max_conexiones=1000, max_por_ip=40, intentos_por_minuto=60,
                 inactividad_tunel=180, max_ids_nuevos_por_ip=20, max_ids_total=200000,
                 max_registrados_por_ip=50, max_tuneles=300, max_tuneles_por_id=5,
                 max_tunel_bytes=64 * 1024 ** 3, max_tunel_segundos=24 * 3600):
        self.clave = clave.encode("utf-8") if clave else b""
        self.archivo_ids = archivo_ids
        self.verificar_firmas = verificar_firmas
        self.max_conexiones = max_conexiones
        self.max_por_ip = max_por_ip
        self.intentos_por_minuto = intentos_por_minuto
        self.inactividad_tunel = inactividad_tunel
        # Límites contra el abuso de la entrada pública (por Cloudflare no se pide clave)
        self.max_ids_nuevos_por_ip = max_ids_nuevos_por_ip      # IDs nuevos por IP cada 24 h
        self.max_ids_total = max_ids_total
        self.max_registrados_por_ip = max_registrados_por_ip    # equipos en línea a la vez por IP
        self.max_tuneles = max_tuneles
        self.max_tuneles_por_id = max_tuneles_por_id
        self.max_tunel_bytes = max_tunel_bytes
        self.max_tunel_segundos = max_tunel_segundos
        self.ids_nuevos = {}          # ip -> [momentos de alta de IDs nuevos]
        self.registrados_ip = {}      # ip -> equipos en línea
        self.tuneles_activos = 0
        self.tuneles_id = {}          # id -> túneles abiertos (y pedidos en curso)
        self.conexiones = 0
        self.por_ip = {}
        self.intentos = {}
        self.anfitriones = {}     # id -> writer de control
        self.pendientes = {}      # token -> (futuro, vence, id)
        self.ids = self._cargar_ids()
        self.tuneles = 0

    # -------------------------------------------------------- persistencia
    def _cargar_ids(self):
        try:
            with open(self.archivo_ids, "r", encoding="utf-8") as f:
                datos = json.load(f)
            return {k: v for k, v in datos.items() if isinstance(v, str)} if isinstance(datos, dict) else {}
        except (OSError, ValueError):
            return {}

    def _guardar_ids(self):
        tmp = self.archivo_ids + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.ids, f)
            os.replace(tmp, self.archivo_ids)
        except OSError as e:
            log.warning("No se pudo guardar %s: %s", self.archivo_ids, e)

    # -------------------------------------------------------- utilidades
    def _auth_ok(self, reto: bytes, recibido, clave=None) -> bool:
        clave = self.clave if clave is None else clave
        if not clave:
            return True
        if not isinstance(recibido, str):
            return False
        esperado = base64.b64encode(hmac.new(clave, b"PR2-relay" + reto,
                                             hashlib.sha256).digest()).decode()
        return hmac.compare_digest(esperado, recibido)

    def _demasiados_intentos(self, ip: str) -> bool:
        ahora = time.monotonic()
        lista = [t for t in self.intentos.get(ip, []) if ahora - t < 60]
        lista.append(ahora)
        self.intentos[ip] = lista
        if len(self.intentos) > 10000:
            self.intentos = {k: v for k, v in self.intentos.items() if v and ahora - v[-1] < 60}
        return len(lista) > self.intentos_por_minuto

    @staticmethod
    async def _leer(reader, espera=15):
        linea = await asyncio.wait_for(reader.readuntil(b"\n"), espera)
        obj = json.loads(linea.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("no es objeto")
        return obj

    @staticmethod
    async def _enviar(writer, obj):
        writer.write(json.dumps(obj).encode("utf-8") + b"\n")
        await asyncio.wait_for(writer.drain(), 15)

    @staticmethod
    def _cerrar(writer):
        try:
            writer.close()
        except Exception:
            pass

    def _limpiar_pendientes(self):
        ahora = time.monotonic()
        for token in [t for t, (_, vence, _) in self.pendientes.items() if vence < ahora]:
            futuro = self.pendientes.pop(token)[0]
            if not futuro.done():
                futuro.cancel()

    # -------------------------------------------------------- conexiones
    async def atender(self, reader, writer, clave=None):
        """clave=None usa la clave general; b"" deja entrar sin clave (entrada pública)."""
        pico = writer.get_extra_info("peername") or ("?",)
        ip = pico[0]
        if self.conexiones >= self.max_conexiones or self.por_ip.get(ip, 0) >= self.max_por_ip:
            self._cerrar(writer)
            return
        self.conexiones += 1
        self.por_ip[ip] = self.por_ip.get(ip, 0) + 1
        cedida = None
        try:
            reto = secrets.token_bytes(32)
            await self._enviar(writer, {"app": APP, "v": VERSION,
                                        "reto": base64.b64encode(reto).decode()})
            try:
                msg = await self._leer(reader)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                    ValueError, UnicodeDecodeError):
                return
            if self._demasiados_intentos(ip):
                await self._enviar(writer, {"ok": False, "motivo": "Demasiados intentos; esperá un minuto"})
                return
            if not self._auth_ok(reto, msg.get("auth"), clave):
                log.warning("Clave del servidor incorrecta desde %s", ip)
                await asyncio.sleep(1)
                await self._enviar(writer, {"ok": False, "motivo": "Clave del servidor incorrecta"})
                return
            op = msg.get("op")
            if op == "registrar":
                await self._registrar(msg, reto, reader, writer, ip)
            elif op == "conectar":
                await self._conectar(msg, reader, writer, ip)
            elif op == "unir":
                cedida = self._unir(msg, reader, writer)
                if cedida:
                    await cedida          # espera a que termine el túnel
        except (ConnectionError, OSError, asyncio.TimeoutError):
            pass
        except Exception:
            log.exception("Error atendiendo a %s", ip)
        finally:
            self.conexiones -= 1
            self.por_ip[ip] -= 1
            if self.por_ip[ip] <= 0:
                del self.por_ip[ip]
            self._cerrar(writer)

    async def _registrar(self, msg, reto, reader, writer, ip):
        id_eq = str(msg.get("id", ""))
        try:
            pub = _b64(msg.get("ident"))
            firma = _b64(msg.get("firma"))
        except ValueError:
            await self._enviar(writer, {"ok": False, "motivo": "Datos inválidos"})
            return
        if not (id_eq.isdigit() and len(id_eq) == 9 and len(pub) == 32):
            await self._enviar(writer, {"ok": False, "motivo": "Datos inválidos"})
            return
        if self.verificar_firmas and not firma_valida(pub, firma, b"PR2-relay-registro" + reto + id_eq.encode()):
            await self._enviar(writer, {"ok": False, "motivo": "Firma inválida"})
            return
        pub_b64 = base64.b64encode(pub).decode()
        guardada = self.ids.get(id_eq)
        if guardada and not hmac.compare_digest(guardada, pub_b64):
            log.warning("Intento de registrar el ID %s con otra identidad desde %s", id_eq, ip)
            await self._enviar(writer, {"ok": False, "motivo": "Ese ID ya pertenece a otro equipo en este servidor"})
            return
        if not guardada:
            ahora = time.time()
            altas = [t for t in self.ids_nuevos.get(ip, []) if ahora - t < 86400]
            if len(altas) >= self.max_ids_nuevos_por_ip or len(self.ids) >= self.max_ids_total:
                log.warning("Demasiados equipos nuevos desde %s", ip)
                await self._enviar(writer, {"ok": False, "motivo": "Demasiados equipos nuevos desde esta conexión; probá mañana"})
                return
            altas.append(ahora)
            self.ids_nuevos[ip] = altas
            if len(self.ids_nuevos) > 10000:
                self.ids_nuevos = {k: v for k, v in self.ids_nuevos.items() if ahora - v[-1] < 86400}
            self.ids[id_eq] = pub_b64
            self._guardar_ids()
        anterior = self.anfitriones.get(id_eq)
        if not anterior and self.registrados_ip.get(ip, 0) >= self.max_registrados_por_ip:
            await self._enviar(writer, {"ok": False, "motivo": "Demasiados equipos en línea desde esta conexión"})
            return
        if anterior:
            self._cerrar(anterior)
        self.anfitriones[id_eq] = writer
        self.registrados_ip[ip] = self.registrados_ip.get(ip, 0) + 1
        try:
            await self._enviar(writer, {"ok": True})
            log.info("Equipo %s en línea (%s)", id_eq, ip)
            while True:
                m = await self._leer(reader, espera=90)
                if m.get("op") == "ping":
                    await self._enviar(writer, {"op": "pong"})
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                ConnectionError, OSError, ValueError, UnicodeDecodeError):
            pass
        finally:
            if self.anfitriones.get(id_eq) is writer:
                del self.anfitriones[id_eq]
            self._baja_registro(ip)
            log.info("Equipo %s fuera de línea", id_eq)

    def _baja_registro(self, ip):
        n = self.registrados_ip.get(ip, 0) - 1
        if n > 0:
            self.registrados_ip[ip] = n
        else:
            self.registrados_ip.pop(ip, None)

    async def _conectar(self, msg, reader, writer, ip):
        id_eq = str(msg.get("id", "")).replace(" ", "")
        destino = self.anfitriones.get(id_eq)
        if not destino:
            await self._enviar(writer, {"ok": False, "motivo": "Ese equipo no está conectado al servidor"})
            return
        self._limpiar_pendientes()
        if len(self.pendientes) > 500 or self.tuneles_activos >= self.max_tuneles:
            await self._enviar(writer, {"ok": False, "motivo": "Servidor ocupado; probá en un rato"})
            return
        if self.tuneles_id.get(id_eq, 0) >= self.max_tuneles_por_id:
            await self._enviar(writer, {"ok": False, "motivo": "Ese equipo ya tiene demasiadas conexiones abiertas"})
            return
        self.tuneles_id[id_eq] = self.tuneles_id.get(id_eq, 0) + 1
        try:
            await self._conectar_seguro(id_eq, destino, reader, writer, ip)
        finally:
            n = self.tuneles_id.get(id_eq, 1) - 1
            if n > 0:
                self.tuneles_id[id_eq] = n
            else:
                self.tuneles_id.pop(id_eq, None)

    async def _conectar_seguro(self, id_eq, destino, reader, writer, ip):
        token = secrets.token_hex(24)
        futuro = asyncio.get_running_loop().create_future()
        self.pendientes[token] = (futuro, time.monotonic() + 15, id_eq)
        try:
            await self._enviar(destino, {"op": "entrante", "token": token, "origen": ip})
            r2, w2, fin_tunel = await asyncio.wait_for(futuro, 15)
        except (asyncio.TimeoutError, asyncio.CancelledError, ConnectionError, OSError):
            await self._enviar(writer, {"ok": False, "motivo": "El equipo no respondió"})
            return
        finally:
            self.pendientes.pop(token, None)
        self.tuneles += 1
        self.tuneles_activos += 1
        inicio = time.monotonic()
        log.info("Túnel %s -> %s abierto", ip, id_eq)
        try:
            await self._enviar(w2, {"ok": True})
            await self._enviar(writer, {"ok": True})
            ultima = [time.monotonic(), 0]        # último movimiento, bytes pasados
            await asyncio.gather(self._tubo(reader, w2, ultima), self._tubo(r2, writer, ultima),
                                 self._vigilar(ultima, writer, w2, inicio))
        finally:
            self.tuneles_activos -= 1
            self._cerrar(w2)
            if not fin_tunel.done():
                fin_tunel.set_result(None)
            log.info("Túnel %s -> %s cerrado (%.0f s)", ip, id_eq, time.monotonic() - inicio)

    def _unir(self, msg, reader, writer):
        entrada = self.pendientes.pop(str(msg.get("token", "")), None)
        if entrada is None or entrada[0].done() or entrada[1] < time.monotonic():
            return None
        fin_tunel = asyncio.get_running_loop().create_future()
        entrada[0].set_result((reader, writer, fin_tunel))
        return fin_tunel

    async def _vigilar(self, ultima, w1, w2, inicio=None):
        inicio = time.monotonic() if inicio is None else inicio
        while not (w1.is_closing() and w2.is_closing()):
            await asyncio.sleep(1)                 # así un túnel cerrado se libera enseguida
            motivo = None
            if time.monotonic() - ultima[0] > self.inactividad_tunel:
                motivo = "inactividad"
            elif ultima[1] > self.max_tunel_bytes:
                motivo = "tope de tráfico (%d MB)" % (ultima[1] // 1048576)
            elif time.monotonic() - inicio > self.max_tunel_segundos:
                motivo = "tope de duración"
            if motivo:
                log.info("Túnel cerrado por %s", motivo)
                self._cerrar(w1)
                self._cerrar(w2)
                return
            if w1.is_closing() or w2.is_closing():
                return

    async def _tubo(self, reader, writer, ultima):
        try:
            while True:
                datos = await reader.read(65536)
                if not datos:
                    break
                ultima[0] = time.monotonic()
                ultima[1] += len(datos)
                writer.write(datos)
                await asyncio.wait_for(writer.drain(), 60)
        except (ConnectionError, OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            pass
        finally:
            self._cerrar(writer)


# ------------------------------------------------------------------ WebSocket (Cloudflare Tunnel)
WS_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX_TRAMA = 2 * 1024 * 1024
WS_MAX_BUFFER = 1024 * 1024


def _xor_mascara(datos: bytes, mascara: bytes) -> bytes:
    if not datos:
        return b""
    n = len(datos)
    m = (mascara * (n // 4 + 1))[:n]
    return (int.from_bytes(datos, "big") ^ int.from_bytes(m, "big")).to_bytes(n, "big")


class LectorWS:
    """Lo mínimo de asyncio.StreamReader que usa el relay (read y readuntil),
    alimentado con el contenido de las tramas WebSocket."""

    def __init__(self, limite=8192):
        self._buf = bytearray()
        self._eof = False
        self._cond = asyncio.Condition()
        self._limite = limite

    async def alimentar(self, datos: bytes):
        async with self._cond:
            while len(self._buf) > WS_MAX_BUFFER and not self._eof:
                await self._cond.wait()
            self._buf += datos
            self._cond.notify_all()

    async def fin(self):
        async with self._cond:
            self._eof = True
            self._cond.notify_all()

    async def read(self, n=-1):
        async with self._cond:
            while not self._buf and not self._eof:
                await self._cond.wait()
            if n < 0:
                n = len(self._buf)
            datos = bytes(self._buf[:n])
            del self._buf[:n]
            self._cond.notify_all()
            return datos

    async def readuntil(self, separador=b"\n"):
        async with self._cond:
            while True:
                i = self._buf.find(separador)
                if i >= 0:
                    fin = i + len(separador)
                    datos = bytes(self._buf[:fin])
                    del self._buf[:fin]
                    self._cond.notify_all()
                    return datos
                if len(self._buf) > self._limite:
                    raise asyncio.LimitOverrunError("línea demasiado larga", len(self._buf))
                if self._eof:
                    parcial = bytes(self._buf)
                    self._buf.clear()
                    raise asyncio.IncompleteReadError(parcial, None)
                await self._cond.wait()


class EscritorWS:
    """Lo mínimo de asyncio.StreamWriter que usa el relay, enviando tramas binarias."""

    def __init__(self, writer, ip):
        self._w = writer
        self._ip = ip
        self._cerrado = False

    @staticmethod
    def trama(opcode: int, datos: bytes) -> bytes:
        n = len(datos)
        if n < 126:
            cab = bytes([0x80 | opcode, n])
        elif n < 65536:
            cab = bytes([0x80 | opcode, 126]) + n.to_bytes(2, "big")
        else:
            cab = bytes([0x80 | opcode, 127]) + n.to_bytes(8, "big")
        return cab + datos

    def write(self, datos: bytes):
        if datos and not self._cerrado:
            self._w.write(self.trama(0x2, bytes(datos)))

    async def drain(self):
        await self._w.drain()

    def close(self):
        if not self._cerrado:
            self._cerrado = True
            try:
                self._w.write(self.trama(0x8, (1000).to_bytes(2, "big")))
            except Exception:
                pass
        try:
            self._w.close()
        except Exception:
            pass

    def is_closing(self):
        return self._cerrado or self._w.is_closing()

    def get_extra_info(self, nombre, defecto=None):
        if nombre == "peername":
            return (self._ip, 0)
        return self._w.get_extra_info(nombre, defecto)


class PuertaWS:
    """Recibe las conexiones que trae cloudflared (Cloudflare Tunnel) como WebSocket
    en un puerto local y las entrega al relay como si fueran conexiones TCP."""

    def __init__(self, relay, ruta="/puente", confiar_en_cabeceras=True, clave=b""):
        self.relay = relay
        self.clave = clave            # b"": la entrada por Cloudflare es pública (todo va cifrado de punta a punta)
        self.ruta = ruta
        self.confiar = confiar_en_cabeceras

    async def atender(self, reader, writer):
        try:
            cab = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
                ConnectionError, OSError):
            writer.close()
            return
        lineas = cab.decode("latin-1").split("\r\n")
        partes = lineas[0].split(" ")
        campos = {}
        for l in lineas[1:]:
            if ":" in l:
                k, v = l.split(":", 1)
                campos[k.strip().lower()] = v.strip()
        ruta = partes[1].split("?", 1)[0] if len(partes) > 1 else ""
        clave_ws = campos.get("sec-websocket-key", "")
        if (len(partes) < 3 or partes[0] != "GET" or ruta != self.ruta or
                "websocket" not in campos.get("upgrade", "").lower() or not clave_ws):
            cuerpo = b"Puente Remoto\n"
            writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Type: text/plain\r\nContent-Length: "
                         + str(len(cuerpo)).encode() + b"\r\nConnection: close\r\n\r\n" + cuerpo)
            try:
                await asyncio.wait_for(writer.drain(), 5)
            except Exception:
                pass
            writer.close()
            return
        acepta = base64.b64encode(hashlib.sha1(clave_ws.encode() + WS_GUID).digest())
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + acepta + b"\r\n\r\n")
        ip = (writer.get_extra_info("peername") or ("?",))[0]
        if self.confiar:
            ip = (campos.get("cf-connecting-ip") or campos.get("x-forwarded-for", "").split(",")[0].strip()
                  or ip)[:64]
        lector = LectorWS()
        escritor = EscritorWS(writer, ip)
        bomba = asyncio.ensure_future(self._bombear(reader, writer, lector))
        try:
            await self.relay.atender(lector, escritor, self.clave)
        finally:
            bomba.cancel()
            escritor.close()

    async def _bombear(self, reader, writer, lector):
        fragmentos = bytearray()
        try:
            while True:
                b0, b1 = await reader.readexactly(2)
                opcode, enmascarada, n = b0 & 0x0F, b1 & 0x80, b1 & 0x7F
                if n == 126:
                    n = int.from_bytes(await reader.readexactly(2), "big")
                elif n == 127:
                    n = int.from_bytes(await reader.readexactly(8), "big")
                if n > WS_MAX_TRAMA or not enmascarada:
                    break
                mascara = await reader.readexactly(4)
                datos = _xor_mascara(await reader.readexactly(n), mascara) if n else b""
                if opcode == 0x8:
                    break
                if opcode == 0x9:                       # ping -> pong
                    writer.write(EscritorWS.trama(0xA, datos[:125]))
                    continue
                if opcode == 0xA:
                    continue
                if opcode in (0x0, 0x1, 0x2):
                    fragmentos += datos
                    if len(fragmentos) > WS_MAX_TRAMA:
                        break
                    if b0 & 0x80:
                        await lector.alimentar(bytes(fragmentos))
                        fragmentos.clear()
        except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            await lector.fin()


async def principal(args):
    relay = Relay(args.clave, args.archivo_ids, verificar_firmas=not args.sin_firmas,
                  max_ids_nuevos_por_ip=args.max_ids_nuevos_por_ip, max_tuneles_por_id=args.max_tuneles_por_id,
                  max_tunel_bytes=args.max_tunel_mb * 1048576, max_tunel_segundos=args.max_tunel_minutos * 60)
    contexto = None
    if args.cert:
        contexto = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        contexto.minimum_version = ssl.TLSVersion.TLSv1_2
        contexto.load_cert_chain(args.cert, args.clave_tls)
    servidor = await asyncio.start_server(relay.atender, args.host, args.puerto,
                                          limit=8192, ssl=contexto)
    log.info("Servidor intermediario de Puente Remoto %s en %s:%s | TLS: %s | clave: %s | firmas: %s",
             VERSION, args.host, args.puerto, "sí" if contexto else "no",
             "sí" if args.clave else "NO", "sí" if relay.verificar_firmas else "NO")
    if not args.clave:
        log.warning("Sin clave: cualquiera puede usar este servidor. Usá --clave.")
    tareas = []
    servidor_ws = None
    if getattr(args, "puerto_ws", 0):
        puerta = PuertaWS(relay, args.ruta_ws, clave=(args.clave_ws or "").encode("utf-8"))
        servidor_ws = await asyncio.start_server(puerta.atender, args.host_ws, args.puerto_ws, limit=16384)
        log.info("WebSocket para Cloudflare Tunnel en http://%s:%s%s (entrada %s)", args.host_ws, args.puerto_ws,
                 args.ruta_ws, "con clave" if args.clave_ws else "pública")
        tareas.append(asyncio.ensure_future(servidor_ws.serve_forever()))
    if getattr(args, "duckdns_dominio", "") and getattr(args, "duckdns_token", ""):
        tareas.append(asyncio.ensure_future(AvisoDuckDNS(args.duckdns_dominio, args.duckdns_token).bucle()))
    async with servidor:
        await servidor.serve_forever()


# ------------------------------------------------------------------ DNS dinámico
class AvisoDuckDNS:
    """Avisa la IP pública de la casa a DuckDNS (gratis) cada 5 minutos, para que
    los programas encuentren el servidor siempre por el mismo nombre aunque la
    IP cambie. DuckDNS toma la IP de la conexión: no hace falta averiguarla."""

    def __init__(self, dominio: str, token: str, cada: int = 300):
        self.dominio = dominio.strip().lower().removesuffix(".duckdns.org")
        self.token = token.strip()
        self.cada = cada
        self.ultimo = ""

    def avisar(self) -> bool:
        import urllib.parse
        import urllib.request
        url = "https://www.duckdns.org/update?" + urllib.parse.urlencode(
            {"domains": self.dominio, "token": self.token, "verbose": "true"})
        try:
            with urllib.request.urlopen(url, timeout=20) as r:
                respuesta = r.read(512).decode("utf-8", "replace").split("\n")
        except OSError as e:
            log.warning("DuckDNS: no se pudo avisar la IP (%s)", e)
            return False
        if respuesta[0].strip() != "OK":
            log.error("DuckDNS rechazó el aviso: revisá el dominio y el token")
            return False
        ip = respuesta[1].strip() if len(respuesta) > 1 else ""
        if ip != self.ultimo:
            log.info("DuckDNS: %s.duckdns.org -> %s", self.dominio, ip)
            self.ultimo = ip
        return True

    async def bucle(self):
        while True:
            await asyncio.get_running_loop().run_in_executor(None, self.avisar)
            await asyncio.sleep(self.cada)


def generar_certificado(cert: str, clave_tls: str):
    """Certificado TLS propio (10 años) sin necesitar openssl (Windows)."""
    import datetime
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    k = ec.generate_private_key(ec.SECP256R1())
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "puente-relay")])
    ahora = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(ahora - datetime.timedelta(days=1))
         .not_valid_after(ahora + datetime.timedelta(days=3650)).sign(k, hashes.SHA256()))
    with open(clave_tls, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(cert, "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))


def huella_certificado(cert: str) -> str:
    with open(cert, "rb") as f:
        der = ssl.PEM_cert_to_DER_cert(f.read().decode("ascii"))
    return hashlib.sha256(der).hexdigest()


def main():
    p = argparse.ArgumentParser(description="Servidor intermediario de Puente Remoto 2")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--puerto", type=int, default=7075)
    p.add_argument("--clave", default=os.environ.get("PUENTE_CLAVE", ""))
    p.add_argument("--max-ids-nuevos-por-ip", type=int, default=20, help="IDs nuevos por IP cada 24 h")
    p.add_argument("--max-tuneles-por-id", type=int, default=5, help="Conexiones simultáneas a un mismo equipo")
    p.add_argument("--max-tunel-mb", type=int, default=64 * 1024, help="Tráfico máximo de una conexión (MB)")
    p.add_argument("--max-tunel-minutos", type=int, default=24 * 60, help="Duración máxima de una conexión")
    p.add_argument("--cert", default=os.environ.get("PUENTE_CERT", ""), help="Certificado TLS (PEM)")
    p.add_argument("--clave-tls", default=os.environ.get("PUENTE_CLAVE_TLS", ""), help="Clave privada TLS (PEM)")
    p.add_argument("--sin-firmas", action="store_true",
                   help="No verificar firmas Ed25519 (sólo si no se puede instalar 'cryptography')")
    p.add_argument("--archivo-ids", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "ids_registrados.json"))
    p.add_argument("--config", default=os.environ.get("PUENTE_CONFIG", ""),
                   help="Archivo JSON con clave, cert, clave_tls, puerto, duckdns_dominio, duckdns_token "
                        "(lo usa el instalador de Windows)")
    p.add_argument("--registro", default="", help="Archivo de registro (se rota solo)")
    p.add_argument("--duckdns-dominio", default=os.environ.get("PUENTE_DUCKDNS_DOMINIO", ""))
    p.add_argument("--duckdns-token", default=os.environ.get("PUENTE_DUCKDNS_TOKEN", ""))
    p.add_argument("--puerto-ws", type=int, default=int(os.environ.get("PUENTE_PUERTO_WS", "0") or 0),
                   help="Puerto local para recibir el túnel de Cloudflare como WebSocket (0 = no)")
    p.add_argument("--host-ws", default="127.0.0.1",
                   help="Dirección del WebSocket local (dejala en 127.0.0.1: sólo la usa cloudflared)")
    p.add_argument("--ruta-ws", default="/puente")
    p.add_argument("--clave-ws", default=os.environ.get("PUENTE_CLAVE_WS", ""),
                   help="Clave para la entrada por WebSocket (vacía = pública, como AnyDesk)")
    p.add_argument("--generar-certificado", action="store_true",
                   help="Crea --cert y --clave-tls si no existen, muestra la huella y sale")
    args = p.parse_args()
    if args.config:
        with open(args.config, "r", encoding="utf-8-sig") as f:
            conf = json.load(f)
        for clave_json, atributo in (("clave", "clave"), ("cert", "cert"), ("clave_tls", "clave_tls"),
                                     ("puerto", "puerto"), ("archivo_ids", "archivo_ids"),
                                     ("registro", "registro"), ("duckdns_dominio", "duckdns_dominio"),
                                     ("duckdns_token", "duckdns_token"), ("puerto_ws", "puerto_ws"),
                                     ("ruta_ws", "ruta_ws"), ("clave_ws", "clave_ws")):
            if conf.get(clave_json) not in (None, ""):
                setattr(args, atributo, conf[clave_json])
    manejadores = [logging.StreamHandler()]
    if args.registro:
        from logging.handlers import RotatingFileHandler
        os.makedirs(os.path.dirname(os.path.abspath(args.registro)), exist_ok=True)
        manejadores = [RotatingFileHandler(args.registro, maxBytes=2_000_000, backupCount=3, encoding="utf-8")]
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=manejadores)
    if args.generar_certificado:
        if not (args.cert and args.clave_tls):
            p.error("--generar-certificado necesita --cert y --clave-tls")
        if not os.path.exists(args.cert):
            generar_certificado(args.cert, args.clave_tls)
        print(huella_certificado(args.cert))
        return
    if not HAY_FIRMAS and not args.sin_firmas:
        p.error("Falta la librería 'cryptography' (sudo apt install python3-cryptography) "
                "o usá --sin-firmas")
    if args.cert and not args.clave_tls:
        p.error("--cert necesita --clave-tls")
    try:
        asyncio.run(principal(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
