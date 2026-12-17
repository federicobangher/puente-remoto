"""Actualización del programa desde GitHub (releases) y desinstalación.

Cómo se publica: cada versión que llega a la rama main la arma y publica
GitHub (Actions) con sus archivos y su SHA-256. Después Fede la FIRMA en su
PC con Firmar.cmd (clave RSA que nunca sale de su PC). El programa:

- busca la última versión publicada en GitHub;
- descarga el .zip, comprueba el SHA-256 publicado;
- si el programa trae claves de firma (claves_de_firma.txt), exige que la
  versión esté FIRMADA con una de ellas: así, aunque alguien entrara a la
  cuenta de GitHub, no podría hacer que los equipos instalen algo falso;
- instala en silencio con el instalador de esa versión y se vuelve a abrir.

El formato de la firma es el mismo del Actualizador (RSA PKCS#1 v1.5 SHA-256).
"""
import base64
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from . import VERSION
from .registro import auditar

log = logging.getLogger("puente.actualizacion")

REPO = "federicobangher/puente-remoto"
API = "https://api.github.com"            # las pruebas lo cambian por un servidor local
MAX_DESCARGA = 300 * 1024 * 1024
CABECERA_FIRMA = "Puente Remoto firma de versión 1"
_RE_VERSION = re.compile(r"^v?(\d{1,4})\.(\d{1,6})\.(\d{1,6})$")


class ErrorActualizacion(Exception):
    pass


# ------------------------------------------------------------------ versiones
def tupla_version(texto: str):
    m = _RE_VERSION.match((texto or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def es_mas_nueva(remota: str, local: str = VERSION) -> bool:
    a, b = tupla_version(remota), tupla_version(local)
    return bool(a and b and a > b)


# ------------------------------------------------------------------ dónde está instalado
def carpeta_instalacion():
    if sys.platform == "win32":
        return os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "PuenteRemoto")
    return os.environ.get("PUENTE_INSTALACION", "")


def modo_de_ejecucion() -> str:
    """'instalado' (se puede actualizar solo), 'portable' (.exe) o 'codigo'."""
    if getattr(sys, "frozen", False):
        return "portable"
    inst = carpeta_instalacion()
    aqui = os.path.normcase(os.path.abspath(os.path.dirname(os.path.dirname(__file__))))
    if inst and aqui.startswith(os.path.normcase(os.path.abspath(inst))):
        return "instalado"
    return "codigo"


# ------------------------------------------------------------------ firmas
def _id_clave(modulo: bytes) -> str:
    return hashlib.sha256(modulo).hexdigest()[:16]


def claves_de_firma(ruta: str = None):
    """Lee claves_de_firma.txt: «id módulo-base64 exponente-base64 comentario»."""
    ruta = ruta or os.path.join(os.path.dirname(os.path.abspath(__file__)), "claves_de_firma.txt")
    claves = {}
    try:
        with open(ruta, "r", encoding="utf-8-sig") as f:
            lineas = f.read().splitlines()
    except OSError:
        return claves
    for linea in lineas:
        t = linea.strip()
        if not t or t.startswith("#"):
            continue
        m = re.match(r"^([0-9a-f]{16})\s+([A-Za-z0-9+/=]{300,1100})\s+([A-Za-z0-9+/=]{2,12})(\s|$)", t)
        if not m:
            continue
        modulo, exponente = base64.b64decode(m.group(2)), base64.b64decode(m.group(3))
        if len(modulo) < 384 or _id_clave(modulo) != m.group(1):
            continue
        clave = rsa.RSAPublicNumbers(int.from_bytes(exponente, "big"),
                                     int.from_bytes(modulo, "big")).public_key()
        claves[m.group(1)] = (clave, len(modulo))
    return claves


def mensaje_firma(archivo: str, version: str, sha256: str) -> bytes:
    return f"PuenteRemoto|1|{archivo.strip()}|{version.strip()}|{sha256.strip().lower()}".encode("utf-8")


def verificar_firma(texto: str, archivo: str, version: str, sha256: str, claves: dict):
    """None si la firma es válida (de una clave conocida, de ESE archivo, versión
    y SHA-256); si no, el motivo."""
    if not claves:
        return "no hay claves de firma"
    if not texto or len(texto) > 8192:
        return "la firma está vacía o no tiene el formato"
    lineas = texto.lstrip("﻿").replace("\r", "").split("\n")
    if lineas[0].strip() != CABECERA_FIRMA:
        return "la firma no tiene el formato de Puente Remoto"
    campos = {}
    for l in lineas[1:]:
        l = l.strip()
        if not l:
            continue
        if ":" not in l:
            return "la firma no tiene el formato de Puente Remoto"
        k, v = l.split(":", 1)
        if k.strip() in campos:
            return f"la firma repite «{k.strip()}»"
        campos[k.strip()] = v.strip()
    for k in ("archivo", "version", "sha256", "clave", "firma"):
        if k not in campos:
            return "a la firma le faltan datos"
    sha = sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or campos["sha256"].lower() != sha:
        return "la firma es de otro archivo (otro SHA-256)"
    if campos["archivo"] != archivo.strip():
        return f"la firma es de otro archivo («{campos['archivo']}»)"
    if campos["version"] != version.strip():
        return f"la firma es de otra versión ({campos['version']})"
    entrada = claves.get(campos["clave"].lower())
    if not entrada:
        return f"la firma es de una clave que no se reconoce ({campos['clave']})"
    clave, largo = entrada
    try:
        firma = base64.b64decode(campos["firma"], validate=True)
    except ValueError:
        return "la firma no es base64 válido"
    if len(firma) != largo:
        return "la firma no corresponde a la clave"
    try:
        clave.verify(firma, mensaje_firma(archivo, version, sha), padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        return "la firma NO es válida (el archivo o la firma fueron alterados)"
    return None


# ------------------------------------------------------------------ GitHub
# Se busca primero por la página web de GitHub (no tiene el límite de 60
# consultas por hora de la API, que comparten todas las PCs de la casa y el
# Actualizador) y, si falla, por la API.
WEB = "https://github.com"
RAW = "https://raw.githubusercontent.com"


class _SinArchivo(ErrorActualizacion):
    pass


def _url_permitida(url: str) -> bool:
    if url.startswith("https://"):
        return True
    # sólo las pruebas usan un servidor local
    return any(b.startswith("http://127.0.0.1") and url.startswith(b) for b in (API, WEB, RAW))


def _abrir(url: str, maximo: int, timeout: float, aceptar: str = "*/*"):
    if not _url_permitida(url):
        raise ErrorActualizacion("Dirección de descarga no segura")
    pedido = urllib.request.Request(url, headers={"User-Agent": f"PuenteRemoto/{VERSION}", "Accept": aceptar})
    try:
        with urllib.request.urlopen(pedido, timeout=timeout) as r:
            final = r.geturl()
            datos = r.read(maximo + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise _SinArchivo("No existe")
        if e.code in (403, 429):
            raise ErrorActualizacion("GitHub limitó las consultas por un rato (demasiadas búsquedas "
                                     "desde esta conexión). Probá de nuevo en una hora.")
        raise ErrorActualizacion(f"GitHub respondió con un error ({e.code})")
    except OSError as e:
        raise ErrorActualizacion(f"No se pudo conectar con GitHub ({getattr(e, 'reason', e)})")
    if not _url_permitida(final):
        raise ErrorActualizacion("GitHub redirigió a una dirección no segura")
    if len(datos) > maximo:
        raise ErrorActualizacion("La respuesta es demasiado grande")
    return datos, final


def _get(url: str, maximo: int = 2 * 1024 * 1024, timeout: float = 20) -> bytes:
    return _abrir(url, maximo, timeout, "application/vnd.github+json")[0]


def _info(version, notas, pagina, url_zip, url_sha, url_firma):
    info = {"version": version, "nueva": es_mas_nueva(version), "notas": (notas or "")[:4000],
            "pagina": pagina, "archivo": f"PuenteRemoto-{version}.zip",
            "url_zip": url_zip, "url_sha": url_sha, "url_firma": url_firma}
    info["firmada"] = bool(url_firma)
    return info


def notas_de_cambios(texto: str, version: str) -> str:
    """La sección de esa versión en CAMBIOS.txt."""
    salida, dentro = [], False
    for linea in texto.lstrip("\ufeff").replace("\r\n", "\n").split("\n"):
        if re.match(r"^\d+\.\d+\.\d+\s", linea):
            if dentro:
                break
            dentro = linea.startswith(version + " ")
        if dentro:
            salida.append(linea)
    return "\n".join(salida).strip()


def _buscar_web():
    _datos, final = _abrir(f"{WEB}/{REPO}/releases/latest", 4 * 1024 * 1024, 20, "text/html")
    m = re.search(r"/releases/tag/v?([0-9.]+)/?$", final.split("?")[0])
    version = m.group(1) if m else ""
    if not tupla_version(version):
        raise ErrorActualizacion("No se encontró la última versión en GitHub")
    base = f"{WEB}/{REPO}/releases/download/v{version}"
    nombre = f"PuenteRemoto-{version}.zip"
    url_firma = f"{base}/{nombre}.firma"
    try:
        _abrir(url_firma, 8192, 20)
    except _SinArchivo:
        url_firma = None
    try:
        notas = notas_de_cambios(_abrir(f"{RAW}/{REPO}/v{version}/CAMBIOS.txt", 512 * 1024, 20)[0]
                                 .decode("utf-8", "replace"), version)
    except ErrorActualizacion:
        notas = ""
    return _info(version, notas or f"Puente Remoto {version}", f"{WEB}/{REPO}/releases/tag/v{version}",
                 f"{base}/{nombre}", f"{base}/{nombre}.sha256", url_firma)


def _buscar_api():
    try:
        rel = json.loads(_get(f"{API}/repos/{REPO}/releases/latest").decode("utf-8"))
    except ValueError:
        raise ErrorActualizacion("Respuesta inválida de GitHub")
    version = str(rel.get("tag_name", "")).lstrip("v")
    if not tupla_version(version):
        raise ErrorActualizacion("La última versión publicada tiene un número inválido")
    archivos = {a.get("name"): a.get("browser_download_url") for a in rel.get("assets", [])
                if isinstance(a, dict)}
    nombre = f"PuenteRemoto-{version}.zip"
    return _info(version, str(rel.get("body") or ""),
                 str(rel.get("html_url") or f"https://github.com/{REPO}/releases"),
                 archivos.get(nombre), archivos.get(nombre + ".sha256"), archivos.get(nombre + ".firma"))


def buscar():
    """Devuelve la info de la última versión publicada (con 'nueva' True/False)."""
    try:
        return _buscar_web()
    except ErrorActualizacion as e:
        log.info("Búsqueda por la página de GitHub falló (%s); se usa la API", e)
        primero = e
    try:
        return _buscar_api()
    except ErrorActualizacion as e:
        if "No se pudo conectar" in str(primero):
            raise primero                   # sin internet: ese es el motivo real
        raise e


def puede_instalarse_sola(info) -> (bool, str):
    """¿Se puede instalar sin intervención? Con claves en el programa, sólo si está firmada."""
    if not info.get("url_zip") or not info.get("url_sha"):
        return False, "la versión publicada no tiene los archivos de instalación"
    if claves_de_firma() and not info.get("url_firma"):
        return False, "la versión todavía no está firmada (falta ejecutar Firmar.cmd)"
    return True, ""


def firma_comprobable(info) -> bool:
    """¿Esta versión se puede verificar con una firma de su autor? Sólo así se instala
    sola (sin preguntar): si alguien entrara a la cuenta de GitHub, sin la clave
    privada de Fede no podría hacer que los equipos se instalen algo solos."""
    return bool(info.get("url_firma")) and bool(claves_de_firma())


def descargar_y_verificar(info, progreso=lambda hecho, total: None) -> str:
    """Descarga el .zip, comprueba SHA-256 y firma. Devuelve la ruta del .zip."""
    sha_publicado = _get(info["url_sha"], 4096).decode("ascii", "replace").split()[0].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", sha_publicado):
        raise ErrorActualizacion("El SHA-256 publicado no es válido")
    claves = claves_de_firma()
    texto_firma = None
    if info.get("url_firma"):
        texto_firma = _get(info["url_firma"], 8192).decode("utf-8", "replace")
    if claves and not texto_firma:
        raise ErrorActualizacion("La versión no está firmada: no se instala")
    destino = os.path.join(tempfile.gettempdir(), f"PuenteRemoto-actualizacion-{info['version']}")
    shutil.rmtree(destino, ignore_errors=True)
    os.makedirs(destino, exist_ok=True)
    ruta = os.path.join(destino, info["archivo"])
    sha = hashlib.sha256()
    pedido = urllib.request.Request(info["url_zip"], headers={"User-Agent": f"PuenteRemoto/{VERSION}"})
    if not _url_permitida(info["url_zip"]):
        raise ErrorActualizacion("Dirección de descarga no segura")
    try:
        with urllib.request.urlopen(pedido, timeout=60) as r, open(ruta, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            hecho = 0
            while True:
                trozo = r.read(256 * 1024)
                if not trozo:
                    break
                hecho += len(trozo)
                if hecho > MAX_DESCARGA:
                    raise ErrorActualizacion("La descarga es demasiado grande")
                sha.update(trozo)
                f.write(trozo)
                progreso(hecho, total)
    except OSError as e:
        raise ErrorActualizacion(f"Falló la descarga ({getattr(e, 'reason', e)})")
    real = sha.hexdigest()
    if real != sha_publicado:
        raise ErrorActualizacion("El archivo descargado no coincide con su SHA-256: se descartó")
    if texto_firma:
        problema = verificar_firma(texto_firma, info["archivo"], info["version"], real, claves) if claves \
            else None
        if problema:
            auditar("actualizacion_rechazada", version=info["version"], motivo=problema)
            raise ErrorActualizacion(f"No se instala: {problema}")
    return ruta


def preparar_instalador(ruta_zip: str) -> str:
    """Descomprime con controles (sin rutas peligrosas) y devuelve la ruta de instalar.ps1."""
    destino = os.path.join(os.path.dirname(ruta_zip), "contenido")
    shutil.rmtree(destino, ignore_errors=True)
    os.makedirs(destino)
    base = os.path.realpath(destino)
    with zipfile.ZipFile(ruta_zip) as z:
        if sum(i.file_size for i in z.infolist()) > 4 * MAX_DESCARGA or len(z.infolist()) > 5000:
            raise ErrorActualizacion("El paquete es demasiado grande")
        for i in z.infolist():
            final = os.path.realpath(os.path.join(destino, i.filename))
            if not (final == base or final.startswith(base + os.sep)):
                raise ErrorActualizacion("El paquete tiene rutas inválidas")
        z.extractall(destino)
    for raiz, _dirs, archivos in os.walk(destino):
        if "instalar.ps1" in archivos and os.path.basename(raiz) == "instalador":
            return os.path.join(raiz, "instalar.ps1")
    raise ErrorActualizacion("El paquete no trae el instalador")


def ruta_estado() -> str:
    from .config import carpeta_datos
    return os.path.join(carpeta_datos(), "actualizacion.json")


def marcar_en_curso(version: str):
    try:
        with open(ruta_estado(), "w", encoding="utf-8") as f:
            json.dump({"version": version, "resultado": "en_curso", "inicio": time.time()}, f)
    except OSError:
        pass


def leer_estado():
    """Cómo terminó (o si sigue) la última actualización: dict o None."""
    try:
        with open(ruta_estado(), "r", encoding="utf-8-sig") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def borrar_estado():
    try:
        os.remove(ruta_estado())
    except OSError:
        pass


def lanzar_instalador(ruta_ps1: str, minimizado: bool, visible: bool = False):
    """Ejecuta el instalador en otro proceso (sobrevive a este). Visible: en una
    ventana que muestra el avance y, si algo falla, el motivo."""
    args = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ruta_ps1,
            "-Abrir", "-ArchivoEstado", ruta_estado()]
    if not visible:
        args.append("-Silencioso")
    if minimizado:
        args.append("-Minimizado")
    banderas = 0
    if sys.platform == "win32":
        banderas = (0x00000010 | 0x00000200) if visible else (0x00000008 | 0x00000200 | 0x08000000)
    subprocess.Popen(args, creationflags=banderas, close_fds=True, stdin=None if visible else subprocess.DEVNULL,
                     stdout=None if visible else subprocess.DEVNULL, stderr=None if visible else subprocess.DEVNULL)


def lanzar_desinstalador(borrar_configuracion: bool) -> bool:
    """Pide permiso de administrador (para borrar las reglas del firewall); si no se
    da, desinstala igual sin él. Devuelve True si se lanzó."""
    ruta = os.path.join(carpeta_instalacion(), "desinstalar.ps1")
    if not os.path.exists(ruta):
        return False
    extra = " -BorrarConfiguracion" if borrar_configuracion else ""
    parametros = f'-NoProfile -ExecutionPolicy Bypass -File "{ruta}" -Silencioso{extra}'
    if sys.platform == "win32":
        import ctypes
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        if (shell32.ShellExecuteW(None, "runas", "powershell.exe", parametros, None, 0) or 0) > 32:
            return True
        lista = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ruta, "-Silencioso"]
        if borrar_configuracion:
            lista.append("-BorrarConfiguracion")
        subprocess.Popen(lista, creationflags=0x00000008 | 0x08000000, close_fds=True)
        return True
    return False


def marcar_busqueda(cfg):
    cfg["ultima_busqueda_actualizacion"] = time.strftime("%Y-%m-%d %H:%M")
