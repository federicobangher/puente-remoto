"""Identidad criptográfica del equipo (Ed25519) y equipos conocidos.

Cada instalación tiene un par de claves propio. La pública se resume en
una "huella" que se muestra en pantalla. El visor recuerda la huella de
cada ID al que se conectó (como SSH): si un día cambia, avisa.
"""
import base64
import hashlib
import json
import logging
import os
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey)

from . import secretos

log = logging.getLogger("puente.identidad")
_B32 = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def huella(pub: bytes) -> str:
    """Huella legible: 16 caracteres en 4 grupos (80 bits)."""
    d = hashlib.sha256(b"PuenteRemoto-huella" + pub).digest()
    n = int.from_bytes(d[:10], "big")
    letras = "".join(_B32[(n >> (5 * i)) & 31] for i in range(16))
    return "-".join(letras[i:i + 4] for i in range(0, 16, 4))


def verificar_firma(pub: bytes, firma: bytes, datos: bytes) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(pub).verify(firma, datos)
        return True
    except (InvalidSignature, ValueError):
        return False


class Identidad:
    def __init__(self, carpeta: str):
        os.makedirs(carpeta, exist_ok=True)
        self.ruta = os.path.join(carpeta, "identidad.json")
        self._priv = None
        self.cargar()

    def cargar(self):
        try:
            with open(self.ruta, "r", encoding="utf-8") as f:
                datos = json.load(f)
            crudo = secretos.desproteger(datos["clave"])
            self._priv = Ed25519PrivateKey.from_private_bytes(crudo)
            return
        except FileNotFoundError:
            pass
        except Exception:
            log.warning("Identidad ilegible: se genera una nueva", exc_info=True)
        self._priv = Ed25519PrivateKey.generate()
        crudo = self._priv.private_bytes(serialization.Encoding.Raw,
                                         serialization.PrivateFormat.Raw,
                                         serialization.NoEncryption())
        contenido = json.dumps({"clave": secretos.proteger(crudo),
                                "creada": time.strftime("%Y-%m-%d %H:%M:%S")})
        secretos.escribir_privado(self.ruta, contenido.encode("utf-8"))
        log.info("Identidad nueva creada: %s", self.huella)

    @property
    def publica(self) -> bytes:
        return self._priv.public_key().public_bytes(serialization.Encoding.Raw,
                                                    serialization.PublicFormat.Raw)

    @property
    def huella(self) -> str:
        return huella(self.publica)

    def firmar(self, datos: bytes) -> bytes:
        return self._priv.sign(datos)


class EquiposConocidos:
    """Huellas recordadas por ID (confianza en el primer uso)."""
    NUEVO, IGUAL, CAMBIO = "nuevo", "igual", "cambio"

    def __init__(self, carpeta: str):
        self.ruta = os.path.join(carpeta, "equipos_conocidos.json")
        self._lock = threading.Lock()
        self.datos = {}
        try:
            with open(self.ruta, "r", encoding="utf-8") as f:
                leido = json.load(f)
            if isinstance(leido, dict):
                self.datos = leido
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.warning("equipos_conocidos.json ilegible; se empieza vacío", exc_info=True)

    def estado(self, id_equipo: str, pub: bytes) -> str:
        with self._lock:
            reg = self.datos.get(id_equipo)
        if not reg:
            return self.NUEVO
        return self.IGUAL if reg.get("clave") == base64.b64encode(pub).decode() else self.CAMBIO

    def huella_guardada(self, id_equipo: str):
        reg = self.datos.get(id_equipo)
        if not reg:
            return None
        try:
            return huella(base64.b64decode(reg["clave"]))
        except (KeyError, ValueError):
            return None

    def recordar(self, id_equipo: str, pub: bytes, nombre: str):
        with self._lock:
            self.datos[id_equipo] = {"clave": base64.b64encode(pub).decode(),
                                     "nombre": nombre[:64],
                                     "visto": time.strftime("%Y-%m-%d %H:%M:%S")}
            contenido = json.dumps(self.datos, indent=1, ensure_ascii=False)
        try:
            secretos.escribir_privado(self.ruta, contenido.encode("utf-8"))
        except OSError:
            log.exception("No se pudo guardar equipos_conocidos.json")

    def olvidar(self, id_equipo: str):
        with self._lock:
            self.datos.pop(id_equipo, None)
            contenido = json.dumps(self.datos, indent=1, ensure_ascii=False)
        secretos.escribir_privado(self.ruta, contenido.encode("utf-8"))
