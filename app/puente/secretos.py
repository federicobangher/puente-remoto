"""Protección de secretos en disco.

En Windows usa DPAPI (CryptProtectData): el dato sólo se puede descifrar
con la misma cuenta de usuario en el mismo equipo. En otros sistemas se
guarda tal cual pero con permisos 0600 (sólo para desarrollo/pruebas).
"""
import base64
import logging
import os
import sys

log = logging.getLogger("puente.secretos")
ENTROPIA = b"PuenteRemoto/FB/v2"


class ErrorSecreto(Exception):
    pass


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _crypt32.CryptProtectData.argtypes = [ctypes.POINTER(_BLOB), wintypes.LPCWSTR,
                                          ctypes.POINTER(_BLOB), ctypes.c_void_p,
                                          ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _crypt32.CryptProtectData.restype = wintypes.BOOL
    _crypt32.CryptUnprotectData.argtypes = [ctypes.POINTER(_BLOB), ctypes.c_void_p,
                                            ctypes.POINTER(_BLOB), ctypes.c_void_p,
                                            ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_BLOB)]
    _crypt32.CryptUnprotectData.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _kernel32.LocalFree.restype = ctypes.c_void_p
    _UI_PROHIBIDA = 0x1

    def _blob(datos: bytes):
        buf = ctypes.create_string_buffer(datos, len(datos))
        return _BLOB(len(datos), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _dpapi(funcion, datos: bytes, *descripcion) -> bytes:
        entrada, b1 = _blob(datos)
        entropia, b2 = _blob(ENTROPIA)
        salida = _BLOB()
        args = [ctypes.byref(entrada)] + (list(descripcion) or [None]) + [
            ctypes.byref(entropia), None, None, _UI_PROHIBIDA, ctypes.byref(salida)]
        if not funcion(*args):
            raise ErrorSecreto(f"DPAPI falló (código {ctypes.get_last_error()})")
        try:
            return ctypes.string_at(salida.pbData, salida.cbData)
        finally:
            _kernel32.LocalFree(ctypes.cast(salida.pbData, ctypes.c_void_p))

    def _proteger(datos: bytes) -> bytes:
        return _dpapi(_crypt32.CryptProtectData, datos, "Puente Remoto")

    def _desproteger(datos: bytes) -> bytes:
        return _dpapi(_crypt32.CryptUnprotectData, datos)

    METODO = "dpapi"
else:
    def _proteger(datos: bytes) -> bytes:
        return datos

    def _desproteger(datos: bytes) -> bytes:
        return datos

    METODO = "plano"


def proteger(datos: bytes) -> str:
    """Devuelve texto "metodo:base64" apto para guardar en JSON."""
    try:
        return f"{METODO}:" + base64.b64encode(_proteger(datos)).decode("ascii")
    except ErrorSecreto:
        log.exception("No se pudo proteger un secreto con DPAPI")
        raise


def desproteger(texto: str) -> bytes:
    if not texto or ":" not in texto:
        raise ErrorSecreto("Secreto vacío")
    metodo, b64 = texto.split(":", 1)
    try:
        crudo = base64.b64decode(b64.encode("ascii"), validate=True)
    except ValueError:
        raise ErrorSecreto("Secreto dañado")
    if metodo == "dpapi":
        if sys.platform != "win32":
            raise ErrorSecreto("Secreto protegido por otro sistema")
        return _desproteger(crudo)
    if metodo == "plano":
        return crudo
    raise ErrorSecreto("Método desconocido")


def escribir_privado(ruta: str, datos: bytes):
    """Escritura atómica con permisos restringidos."""
    tmp = ruta + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(datos)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, ruta)
