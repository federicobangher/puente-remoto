"""Protocolo seguro de Puente Remoto (versión 2).

Capas:
 1. Mensajes con largo (4 bytes) sobre TCP.
 2. Saludo: X25519 efímero (secreto hacia adelante) + firma Ed25519 del
    anfitrión sobre todo el saludo (identidad verificable, huella).
 3. Autenticación con SPAKE2 (PAKE): la contraseña nunca viaja y un
    atacante en el medio sólo puede probar UNA contraseña por conexión
    (no hay ataque de diccionario fuera de línea). Confirmación mutua.
 4. Re-clave final: las claves de la sesión dependen a la vez del
    intercambio X25519 y de la contraseña. Cifrado AES-256-GCM con
    contadores por dirección (cualquier alteración corta la conexión).
"""
import base64
import hashlib
import hmac
import json
import os
import socket
import struct
import threading

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from spake2 import SPAKE2_A, SPAKE2_B

from . import APP, VERSION_PROTOCOLO
from .identidad import verificar_firma

MAX_MENSAJE = 16 * 1024 * 1024
MAX_SALUDO = 64 * 1024
ITERACIONES_PBKDF2 = 310_000          # recomendación OWASP para PBKDF2-SHA256
ALFABETO_TEMPORAL = "abcdefghjkmnpqrstuvwxyz23456789"

# Tipos de mensaje (1 byte)
T_AUTH = b"U"
T_INFO = b"I"
T_PARAMS = b"P"
T_CUADRO = b"F"
T_ACK = b"A"
T_MOV = b"m"
T_BOTON = b"b"
T_RUEDA = b"w"
T_TECLA = b"k"
T_BLOQUEOS = b"B"          # visor -> anfitrión: {"mayus", "num", "despl"} cómo están sus luces (2.9.3+)
T_PORTAPAPELES = b"C"
T_ARCH_INICIO = b"S"
T_ARCH_DATOS = b"D"
T_ARCH_FIN = b"E"
T_ARCH_RESULT = b"R"
T_PERMISOS = b"X"
T_AVISO = b"N"           # anfitrión -> visor: estado (p. ej. control bloqueado por Windows)
T_LATIDO = b"h"
T_ESTADISTICAS = b"Z"     # anfitrión -> visor: cómo va la transmisión (diagnóstico)
T_SALIR = b"Q"
# Transferencia de archivos en las dos direcciones (2.8.0)
T_LISTAR = b"L"            # visor -> anfitrión: {"ruta", "pedido"} ("" = Este equipo)
T_LISTA = b"l"             # anfitrión -> visor: {"pedido", "ruta", "padre", "entradas", "error"?}
T_MKDIR = b"M"             # visor -> anfitrión: {"ruta", "nombre", "pedido"}
T_BAJAR = b"G"             # visor -> anfitrión: {"ruta", "pedido"}  (traer un archivo)
T_BAJ_INICIO = b"g"        # anfitrión -> visor: {"pedido", "nombre", "tam"} o {"pedido", "error"}
T_BAJ_DATOS = b"d"         # anfitrión -> visor: trozo del archivo
T_BAJ_FIN = b"e"           # anfitrión -> visor: {"pedido", "sha256"}
T_BAJ_CANCELAR = b"c"      # visor -> anfitrión: {"pedido"}


class ErrorProtocolo(Exception):
    """Error con mensaje legible para el usuario."""


class ConexionCerrada(ErrorProtocolo):
    pass


class ErrorAutenticacion(ErrorProtocolo):
    pass


# ------------------------------------------------------------------ utilidades
def b64(datos: bytes) -> str:
    return base64.b64encode(datos).decode("ascii")


def de_b64(texto) -> bytes:
    if not isinstance(texto, str):
        raise ErrorProtocolo("Dato inválido")
    try:
        return base64.b64decode(texto.encode("ascii"), validate=True)
    except ValueError:
        raise ErrorProtocolo("Dato inválido")


def canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def cargar_json(datos: bytes):
    try:
        obj = json.loads(datos.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ErrorProtocolo("Mensaje inválido")
    if not isinstance(obj, dict):
        raise ErrorProtocolo("Mensaje inválido")
    return obj


def _hkdf(clave: bytes, info: bytes, largo: int, sal: bytes = None) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=largo, salt=sal, info=info).derive(clave)


def _mac(clave: bytes, datos: bytes) -> bytes:
    return hmac.new(clave, datos, hashlib.sha256).digest()


# ------------------------------------------------------------------ contraseñas
def normalizar_temporal(texto: str) -> str:
    return "".join(c for c in texto.strip().lower() if c not in " -")


def es_password_temporal(texto: str) -> bool:
    t = normalizar_temporal(texto)
    return len(t) == 8 and all(c in ALFABETO_TEMPORAL for c in t)


def derivar_clave(password: str, sal: bytes, temporal: bool = None) -> bytes:
    if temporal is None:
        temporal = es_password_temporal(password)
    texto = normalizar_temporal(password) if temporal else password.strip()
    return hashlib.pbkdf2_hmac("sha256", texto.encode("utf-8"), sal, ITERACIONES_PBKDF2, 32)


def problemas_clave_fija(password: str, minimo: int = 10):
    """Devuelve una lista de problemas (vacía si la contraseña sirve)."""
    p = []
    if len(password) < minimo:
        p.append(f"tener al menos {minimo} caracteres")
    if not any(c.isalpha() for c in password) or not any(c.isdigit() for c in password):
        p.append("combinar letras y números")
    if es_password_temporal(password):
        p.append("no tener el formato de una contraseña temporal")
    if password != password.strip():
        p.append("no empezar ni terminar con espacios")
    return p


# ------------------------------------------------------------------ red
def configurar_socket(sock: socket.socket):
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass


def recibir_exacto(sock, n: int) -> bytes:
    partes, faltan = [], n
    while faltan:
        trozo = sock.recv(min(faltan, 1 << 20))
        if not trozo:
            raise ConexionCerrada("La conexión se cerró")
        partes.append(trozo)
        faltan -= len(trozo)
    return b"".join(partes)


def leer_linea(sock, maximo: int = 8192) -> bytes:
    """Lee hasta '\\n' sin consumir datos de más."""
    datos = bytearray()
    while True:
        b = sock.recv(1)
        if not b:
            raise ConexionCerrada("La conexión se cerró")
        if b == b"\n":
            return bytes(datos)
        datos += b
        if len(datos) > maximo:
            raise ErrorProtocolo("Respuesta demasiado larga")


def enviar_linea_json(sock, obj: dict):
    sock.sendall(json.dumps(obj).encode("utf-8") + b"\n")


def leer_linea_json(sock) -> dict:
    return cargar_json(leer_linea(sock))


class Canal:
    """Mensajes con largo; cifrado AES-256-GCM una vez establecido."""

    def __init__(self, sock):
        self.sock = sock
        configurar_socket(sock)
        self._lock_tx = threading.Lock()
        self._aead_tx = self._aead_rx = None
        self._ctr_tx = self._ctr_rx = 0
        self.bytes_rx = self.bytes_tx = 0
        self.cerrado = False

    def _enviar_crudo_sin_lock(self, datos: bytes):
        if len(datos) > MAX_MENSAJE:
            raise ErrorProtocolo("Mensaje demasiado grande")
        self.sock.sendall(struct.pack("!I", len(datos)) + datos)
        self.bytes_tx += len(datos) + 4

    def enviar_crudo(self, datos: bytes):
        with self._lock_tx:
            self._enviar_crudo_sin_lock(datos)

    def recibir_crudo(self, maximo: int = MAX_MENSAJE) -> bytes:
        (largo,) = struct.unpack("!I", recibir_exacto(self.sock, 4))
        if largo > maximo:
            raise ErrorProtocolo("Mensaje demasiado grande")
        datos = recibir_exacto(self.sock, largo)
        self.bytes_rx += largo + 4
        return datos

    def activar_cifrado(self, clave_tx: bytes, clave_rx: bytes):
        with self._lock_tx:
            self._aead_tx, self._aead_rx = AESGCM(clave_tx), AESGCM(clave_rx)
            self._ctr_tx = self._ctr_rx = 0

    def reclave(self, secreto: bytes, rol: str):
        m = _hkdf(secreto, b"PR2 sesion", 64)
        v2a, a2v = m[:32], m[32:]
        if rol == "visor":
            self.activar_cifrado(v2a, a2v)
        else:
            self.activar_cifrado(a2v, v2a)

    @staticmethod
    def _nonce(contador: int) -> bytes:
        return b"\x00\x00\x00\x00" + struct.pack("!Q", contador)

    def enviar(self, tipo: bytes, datos: bytes = b""):
        with self._lock_tx:
            if self._aead_tx is None:
                raise ErrorProtocolo("Canal sin cifrar")
            cifrado = self._aead_tx.encrypt(self._nonce(self._ctr_tx), tipo + datos, None)
            self._ctr_tx += 1
            self._enviar_crudo_sin_lock(cifrado)

    def recibir(self, maximo: int = MAX_MENSAJE):
        if self._aead_rx is None:
            raise ErrorProtocolo("Canal sin cifrar")
        cifrado = self.recibir_crudo(maximo)
        try:
            claro = self._aead_rx.decrypt(self._nonce(self._ctr_rx), cifrado, None)
        except Exception:
            raise ErrorProtocolo("Datos alterados en el camino: conexión cortada por seguridad")
        self._ctr_rx += 1
        if not claro:
            raise ErrorProtocolo("Mensaje vacío")
        return claro[:1], claro[1:]

    def enviar_json(self, tipo: bytes, obj):
        self.enviar(tipo, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def recibir_json(self, tipo_esperado: bytes, maximo: int = MAX_MENSAJE):
        tipo, datos = self.recibir(maximo)
        if tipo == T_INFO and tipo_esperado != T_INFO:
            info = cargar_json(datos)
            if not info.get("ok", False):
                raise ErrorProtocolo(str(info.get("motivo") or "Conexión rechazada"))
        if tipo != tipo_esperado:
            raise ErrorProtocolo("Respuesta inesperada del otro equipo")
        return cargar_json(datos)

    def cerrar_suave(self, espera: float = 1.5):
        """Cierre ordenado: avisa el fin y descarta lo que quede por leer, así el
        otro lado recibe el último mensaje (por ejemplo «Contraseña incorrecta»)
        en lugar de un corte de golpe (WinError 10054)."""
        try:
            self.sock.shutdown(socket.SHUT_WR)
            self.sock.settimeout(0.5)
            import time as _t
            fin = _t.monotonic() + espera
            while _t.monotonic() < fin:
                if not self.sock.recv(65536):
                    break
        except (OSError, ValueError):
            pass
        self.cerrar()

    def cerrar(self):
        self.cerrado = True
        for accion in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close):
            try:
                accion()
            except OSError:
                pass


# ------------------------------------------------------------------ saludo
def _x25519():
    priv = X25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return priv, pub


def _claves_canal(priv, pub_otro: bytes, nonce_v: bytes, nonce_a: bytes, th0: bytes):
    compartido = priv.exchange(X25519PublicKey.from_public_bytes(pub_otro))
    m = _hkdf(compartido, b"PR2 canal" + th0, 64, sal=nonce_v + nonce_a)
    return m[:32], m[32:]           # visor->anfitrión, anfitrión->visor


def _confirmaciones(kp: bytes, th0: bytes):
    m = _hkdf(kp, b"PR2 confirma" + th0, 96)
    return m[:32], m[32:64], m[64:]   # conf visor, conf anfitrión, secreto de sesión


def _ids_pake(th0: bytes):
    return b"PR2-visor" + th0, b"PR2-anfitrion" + th0


def _token(valor):
    """Secreto de reconexión (32 bytes) o None si no vino o no es válido."""
    if not isinstance(valor, str):
        return None
    try:
        t = de_b64(valor)
    except ErrorProtocolo:
        return None
    return t if len(t) == 32 else None


def saludo_visor(canal: Canal, mi_nombre: str, mi_id: str, destino_id: str, password: str,
                 verificar_identidad, token_reconexion: bytes = None):
    """Lado del que controla. verificar_identidad(id, nombre, clave_publica) debe
    lanzar ErrorProtocolo si el usuario no confía. Devuelve la info del anfitrión.
    token_reconexion: el secreto que dio el otro equipo en la sesión que se cortó
    (así puede volver a entrar sin que lo tengan que aceptar de nuevo)."""
    priv, eph = _x25519()
    nonce_v = os.urandom(32)
    c1 = {"app": APP, "v": VERSION_PROTOCOLO, "rol": "visor", "nombre": mi_nombre[:64],
          "id": mi_id, "destino": destino_id or "", "eph": b64(eph), "nonce": b64(nonce_v)}
    c1b = canon(c1)
    canal.enviar_crudo(c1b)
    h1 = cargar_json(canal.recibir_crudo(MAX_SALUDO))
    if h1.get("app") != APP:
        raise ErrorProtocolo("El otro equipo no es Puente Remoto")
    if h1.get("error"):
        raise ErrorProtocolo(str(h1["error"]))
    if h1.get("v") != VERSION_PROTOCOLO:
        raise ErrorProtocolo("Versión incompatible: instalá la misma versión en los dos equipos")
    firma = de_b64(h1.pop("firma", None))
    ident, eph_a, nonce_a, sal = (de_b64(h1.get(k)) for k in ("ident", "eph", "nonce", "sal"))
    id_a, nombre_a = str(h1.get("id", "")), str(h1.get("nombre", "Equipo"))[:64]
    if len(ident) != 32 or len(eph_a) != 32 or len(nonce_a) != 32 or len(sal) != 16:
        raise ErrorProtocolo("Saludo inválido")
    if not verificar_firma(ident, firma, b"PR2-saludo" + hashlib.sha256(c1b).digest() + canon(h1)):
        raise ErrorProtocolo("La firma del equipo remoto no es válida. Conexión cancelada.")
    if destino_id and id_a != destino_id:
        raise ErrorProtocolo("Respondió un equipo con otro ID. Conexión cancelada.")
    verificar_identidad(id_a, nombre_a, ident)
    th0 = hashlib.sha256(c1b + canon(h1) + firma).digest()
    k_va, k_av = _claves_canal(priv, eph_a, nonce_v, nonce_a, th0)
    canal.activar_cifrado(k_va, k_av)

    temporal = es_password_temporal(password)
    w = derivar_clave(password, sal, temporal)
    pake = SPAKE2_A(w, idA=_ids_pake(th0)[0], idB=_ids_pake(th0)[1])
    canal.enviar_json(T_AUTH, {"modo": "temporal" if temporal else "fija", "pake": b64(pake.start())})
    resp = canal.recibir_json(T_AUTH, MAX_SALUDO)
    try:
        kp = pake.finish(de_b64(resp.get("pake")))
    except Exception:
        raise ErrorProtocolo("Autenticación inválida del otro equipo")
    conf_v, conf_a, sesion = _confirmaciones(kp, th0)
    confirma = {"confirma": b64(_mac(conf_v, b"visor"))}
    if token_reconexion:
        confirma["reconexion"] = b64(token_reconexion)
    canal.enviar_json(T_AUTH, confirma)
    info = canal.recibir_json(T_INFO, MAX_SALUDO)
    if not info.get("ok"):
        raise ErrorProtocolo(str(info.get("motivo") or "Conexión rechazada"))
    if not hmac.compare_digest(de_b64(info.get("confirma")), _mac(conf_a, b"anfitrion")):
        raise ErrorProtocolo("El equipo remoto no pudo probar que conoce la contraseña. "
                             "Conexión cancelada.")
    canal.reclave(sesion, "visor")
    info["token_reconexion"] = _token(info.pop("reconexion", None))
    info.update({"id": id_a, "nombre": nombre_a, "ident": ident})
    return info


class SaludoAnfitrion:
    """Resultado del saludo del lado controlado."""

    def __init__(self, canal, nombre, id_visor, modo, conf_a, sesion, token_reconexion=None):
        self.canal = canal
        self.token_reconexion = token_reconexion   # el que presentó el visor (o None)
        self.nombre_visor = nombre
        self.id_visor = id_visor
        self.modo = modo
        self._conf_a = conf_a
        self._sesion = sesion

    def rechazar(self, motivo: str):
        try:
            self.canal.enviar_json(T_INFO, {"ok": False, "motivo": motivo})
        except (OSError, ErrorProtocolo):
            pass

    def aceptar(self, info: dict):
        datos = dict(info, ok=True, confirma=b64(_mac(self._conf_a, b"anfitrion")))
        self.canal.enviar_json(T_INFO, datos)
        self.canal.reclave(self._sesion, "anfitrion")


def saludo_anfitrion(canal: Canal, identidad, mi_id: str, mi_nombre: str, sal: bytes,
                     claves: dict) -> SaludoAnfitrion:
    """claves: {"temporal": bytes, "fija": bytes|None} (claves PBKDF2).
    Lanza ErrorAutenticacion si la contraseña no coincide."""
    c1b = canal.recibir_crudo(MAX_SALUDO)
    c1 = cargar_json(c1b)
    if c1.get("app") != APP or c1.get("rol") != "visor":
        raise ErrorProtocolo("Cliente desconocido")
    if c1.get("v") != VERSION_PROTOCOLO:
        canal.enviar_crudo(canon({"app": APP, "v": VERSION_PROTOCOLO,
                                  "error": "Versión incompatible: instalá la misma versión en los dos equipos"}))
        raise ErrorProtocolo("Versión incompatible del visor")
    eph_v, nonce_v = de_b64(c1.get("eph")), de_b64(c1.get("nonce"))
    if len(eph_v) != 32 or len(nonce_v) != 32:
        raise ErrorProtocolo("Saludo inválido")
    destino = str(c1.get("destino", ""))
    if destino and destino != mi_id:
        canal.enviar_crudo(canon({"app": APP, "v": VERSION_PROTOCOLO, "error": "ID equivocado"}))
        raise ErrorProtocolo("Pidieron otro ID")
    nombre_v = str(c1.get("nombre") or "Desconocido")[:64]
    id_v = str(c1.get("id", ""))[:12]
    priv, eph = _x25519()
    nonce_a = os.urandom(32)
    h1 = {"app": APP, "v": VERSION_PROTOCOLO, "id": mi_id, "nombre": mi_nombre[:64],
          "ident": b64(identidad.publica), "eph": b64(eph), "nonce": b64(nonce_a), "sal": b64(sal)}
    firma = identidad.firmar(b"PR2-saludo" + hashlib.sha256(c1b).digest() + canon(h1))
    canal.enviar_crudo(canon(dict(h1, firma=b64(firma))))
    th0 = hashlib.sha256(c1b + canon(h1) + firma).digest()
    k_va, k_av = _claves_canal(priv, eph_v, nonce_v, nonce_a, th0)
    canal.activar_cifrado(k_av, k_va)

    # hasta que se prueba la contraseña, mensajes chicos (nadie puede hacer reservar 16 MB)
    pedido = canal.recibir_json(T_AUTH, MAX_SALUDO)
    modo = "temporal" if pedido.get("modo") == "temporal" else "fija"
    w = claves.get(modo) or os.urandom(32)      # sin clave configurada: falla igual
    pake = SPAKE2_B(w, idA=_ids_pake(th0)[0], idB=_ids_pake(th0)[1])
    msg_b = pake.start()
    try:
        kp = pake.finish(de_b64(pedido.get("pake")))
    except Exception:
        raise ErrorProtocolo("Autenticación inválida")
    canal.enviar_json(T_AUTH, {"pake": b64(msg_b)})
    conf_v, conf_a, sesion = _confirmaciones(kp, th0)
    prueba = canal.recibir_json(T_AUTH, MAX_SALUDO)
    if not hmac.compare_digest(de_b64(prueba.get("confirma")), _mac(conf_v, b"visor")):
        try:
            canal.enviar_json(T_INFO, {"ok": False, "motivo": "Contraseña incorrecta"})
        except OSError:
            pass
        raise ErrorAutenticacion("Contraseña incorrecta")
    return SaludoAnfitrion(canal, nombre_v, id_v, modo, conf_a, sesion, _token(prueba.get("reconexion")))
