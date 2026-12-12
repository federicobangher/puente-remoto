"""Servidores intermediarios: para conectarse sólo con el ID entre redes distintas.

- Si en Configuración se cargó un servidor propio, se usa ese.
- Si no, se usan los servidores de Puente Remoto (modo automático, como AnyDesk):
  la lista se lee de GitHub (servidores.json en el repositorio), así se puede
  cambiar o sumar un servidor de respaldo sin sacar una versión nueva. Se guarda
  una copia para cuando no hay internet al arrancar.

La seguridad no depende del servidor: todo va cifrado de punta a punta y la
huella TLS de cada servidor viene fijada en la lista.

Herramienta creada por Federico Bangher.
"""
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import VERSION

log = logging.getLogger(__name__)

REPO = "federicobangher/puente-remoto"
URL_LISTA = f"https://raw.githubusercontent.com/{REPO}/main/servidores.json"
MAX_SERVIDORES = 4

# Respaldo dentro del programa por si nunca se pudo leer la lista (se completa al final del archivo)
EMBEBIDOS = []

_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
_HUELLA = re.compile(r"^[0-9a-f]{64}$")


_RUTA = re.compile(r"^/[A-Za-z0-9._~/-]{0,64}$")


@dataclass(frozen=True)
class ServidorRelay:
    host: str
    puerto: int = 7075
    tls: bool = True
    huella: str = ""
    clave: str = ""
    nombre: str = ""
    transporte: str = "tcp"         # "tcp" (directo) o "ws" (WebSocket seguro, p. ej. Cloudflare Tunnel)
    ruta: str = "/puente"

    @property
    def texto(self) -> str:
        return self.nombre or self.host


def desde_url(url: str, clave: str = "", nombre: str = "") -> "ServidorRelay | None":
    """wss://host[:puerto][/ruta] -> servidor por WebSocket seguro (certificado público
    verificado de la forma normal; el contenido igual va cifrado de punta a punta)."""
    try:
        u = urllib.parse.urlsplit(str(url).strip())
        puerto = u.port or 443
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    ruta = u.path or "/puente"
    if (u.scheme != "wss" or not _HOST.match(host) or ".." in host
            or not _RUTA.match(ruta) or u.query or u.fragment or u.username or not 1 <= puerto <= 65535):
        return None
    return ServidorRelay(host, puerto, True, "", str(clave)[:200], str(nombre)[:60], "ws", ruta)


def validar(d) -> "ServidorRelay | None":
    """Un servidor de la lista pública: TLS con huella fijada, o wss:// (WebSocket seguro)."""
    if not isinstance(d, dict):
        return None
    if "url" in d:
        return desde_url(d.get("url", ""), d.get("clave", ""), d.get("nombre", ""))
    host = str(d.get("host", "")).strip().lower()
    huella = "".join(c for c in str(d.get("huella_tls", "")).lower() if c in "0123456789abcdef")
    try:
        puerto = int(d.get("puerto", 7075))
    except (TypeError, ValueError):
        return None
    if not _HOST.match(host) or ".." in host or not _HUELLA.match(huella) or not 1 <= puerto <= 65535:
        return None
    clave = str(d.get("clave", ""))[:200]
    nombre = str(d.get("nombre", ""))[:60]
    return ServidorRelay(host, puerto, True, huella, clave, nombre)


def interpretar(datos: bytes):
    lista = json.loads(datos.decode("utf-8-sig"))
    if not isinstance(lista, dict) or not isinstance(lista.get("servidores"), list):
        raise ValueError("formato inválido")
    validos = [s for s in (validar(x) for x in lista["servidores"][:50]) if s]
    return validos[:MAX_SERVIDORES]


def _ruta_cache():
    from .config import carpeta_datos
    return os.path.join(carpeta_datos(), "servidores.json")


def lista_guardada():
    try:
        with open(_ruta_cache(), "rb") as f:
            return interpretar(f.read())
    except (OSError, ValueError):
        return []


def actualizar_lista(url: str = None, timeout: float = 15):
    """Lee la lista de GitHub y la guarda. Devuelve la lista (o None si falló)."""
    url = url or URL_LISTA
    if not (url.startswith("https://") or url.startswith("http://127.0.0.1")):
        return None
    pedido = urllib.request.Request(url, headers={"User-Agent": f"PuenteRemoto/{VERSION}"})
    try:
        with urllib.request.urlopen(pedido, timeout=timeout) as r:
            datos = r.read(65537)
        if len(datos) > 65536:
            raise ValueError("demasiado grande")
        lista = interpretar(datos)
    except (OSError, ValueError) as e:
        log.info("No se pudo leer la lista de servidores (%s); se usa la guardada", e)
        return None
    try:
        ruta = _ruta_cache()
        tmp = ruta + ".tmp"
        with open(tmp, "wb") as f:
            f.write(datos)
        os.replace(tmp, ruta)
    except OSError:
        pass
    return lista


def servidores(cfg):
    """Los servidores a usar, en orden de preferencia."""
    if cfg["relay_host"].strip().lower().startswith("wss://"):
        srv = desde_url(cfg["relay_host"], cfg.relay_clave(), "servidor propio")
        return [srv] if srv else []
    if cfg["relay_host"]:
        return [ServidorRelay(cfg["relay_host"].strip(), int(cfg["relay_puerto"]), bool(cfg["relay_tls"]),
                              cfg["relay_huella_tls"], cfg.relay_clave(), "servidor propio")]
    if not cfg["relay_automatico"]:
        return []
    if os.environ.get("PUENTE_SIN_LISTA_SERVIDORES"):      # pruebas sin internet
        return lista_guardada()
    return lista_guardada() or list(EMBEBIDOS)


# Servidor de Puente Remoto (Cloudflare Tunnel; entrada pública, todo va cifrado de punta a punta)
EMBEBIDOS = [s for s in (desde_url("wss://remoto.elclubdefacu.com.ar/puente", "", "Servidor de Puente Remoto"),) if s]
