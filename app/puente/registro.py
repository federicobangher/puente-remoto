"""Registro técnico (puente.log) y registro de auditoría (auditoria.log).

La auditoría se guarda en líneas JSON encadenadas con SHA-256: cada línea
incluye el hash de la anterior, así cualquier línea borrada o modificada
se detecta con verificar_auditoria().
"""
import hashlib
import json
import logging
import logging.handlers
import os
import threading
from datetime import datetime, timezone

log = logging.getLogger("puente")

_carpeta = None
_lock = threading.Lock()
_ultimo_hash = None
_equipo = ""
ARCHIVO_AUDITORIA = "auditoria.log"
MAX_AUDITORIA = 5 * 1024 * 1024
COPIAS_AUDITORIA = 10


def configurar(carpeta: str, equipo: str = "", nivel=logging.INFO, consola=False):
    """Configura los registros. Se puede llamar más de una vez."""
    global _carpeta, _equipo, _ultimo_hash
    _carpeta = os.path.join(carpeta, "registros")
    os.makedirs(_carpeta, exist_ok=True)
    _equipo = equipo
    raiz = logging.getLogger("puente")
    raiz.setLevel(nivel)
    for h in list(raiz.handlers):
        raiz.removeHandler(h)
        h.close()
    manejador = logging.handlers.RotatingFileHandler(
        os.path.join(_carpeta, "puente.log"), maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    manejador.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"))
    raiz.addHandler(manejador)
    if consola:
        raiz.addHandler(logging.StreamHandler())
    with _lock:
        _ultimo_hash = _leer_ultimo_hash()


def carpeta_registros() -> str:
    return _carpeta or ""


def _ruta_auditoria() -> str:
    return os.path.join(_carpeta, ARCHIVO_AUDITORIA)


def _leer_ultimo_hash():
    ruta = _ruta_auditoria()
    try:
        with open(ruta, "rb") as f:
            f.seek(0, os.SEEK_END)
            tam = f.tell()
            f.seek(max(0, tam - 8192))
            lineas = f.read().splitlines()
        for linea in reversed(lineas):
            try:
                return json.loads(linea.decode("utf-8"))["h"]
            except (ValueError, KeyError, UnicodeDecodeError):
                continue
    except OSError:
        pass
    return "0" * 64


def _hash_linea(anterior: str, cuerpo: dict) -> str:
    datos = json.dumps(cuerpo, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256((anterior + datos).encode("utf-8")).hexdigest()


def _rotar_si_hace_falta():
    ruta = _ruta_auditoria()
    try:
        if os.path.getsize(ruta) < MAX_AUDITORIA:
            return
    except OSError:
        return
    for i in range(COPIAS_AUDITORIA - 1, 0, -1):
        origen = f"{ruta}.{i}"
        if os.path.exists(origen):
            os.replace(origen, f"{ruta}.{i + 1}")
    os.replace(ruta, f"{ruta}.1")


def auditar(evento: str, **datos):
    """Agrega un evento al registro de auditoría (nunca lanza excepciones)."""
    global _ultimo_hash
    if not _carpeta:
        return
    try:
        with _lock:
            _rotar_si_hace_falta()
            cuerpo = {
                "t": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                "equipo": _equipo,
                "evento": evento,
                "datos": datos,
                "prev": _ultimo_hash,
            }
            h = _hash_linea(_ultimo_hash, cuerpo)
            cuerpo["h"] = h
            with open(_ruta_auditoria(), "a", encoding="utf-8") as f:
                f.write(json.dumps(cuerpo, ensure_ascii=False) + "\n")
            _ultimo_hash = h
        log.info("AUDITORÍA %s %s", evento, datos)
    except Exception:  # la auditoría nunca debe tumbar la aplicación
        log.exception("No se pudo escribir la auditoría")


def leer_auditoria(maximo: int = 500):
    """Devuelve los últimos eventos (más nuevos primero)."""
    try:
        with open(_ruta_auditoria(), "r", encoding="utf-8") as f:
            lineas = f.readlines()[-maximo:]
    except OSError:
        return []
    eventos = []
    for linea in reversed(lineas):
        try:
            eventos.append(json.loads(linea))
        except ValueError:
            continue
    return eventos


def verificar_auditoria(ruta: str = None):
    """Verifica la cadena de hashes del archivo actual.
    Devuelve (ok, cantidad_de_lineas, mensaje)."""
    ruta = ruta or _ruta_auditoria()
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            lineas = f.readlines()
    except OSError:
        return True, 0, "Sin registros"
    anterior = None
    for n, linea in enumerate(lineas, 1):
        try:
            obj = json.loads(linea)
            h = obj.pop("h")
        except (ValueError, KeyError):
            return False, n, f"Línea {n} dañada"
        if anterior is not None and obj.get("prev") != anterior:
            return False, n, f"Falta o se alteró una línea antes de la {n}"
        if _hash_linea(obj.get("prev", ""), obj) != h:
            return False, n, f"La línea {n} fue modificada"
        anterior = h
    return True, len(lineas), "Registro íntegro"
