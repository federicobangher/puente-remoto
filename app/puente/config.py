"""Configuración del usuario y política administrada por la empresa.

- Configuración: %APPDATA%\\PuenteRemoto\\config.json (secretos con DPAPI).
- Política (opcional, la escribe un administrador):
  %ProgramData%\\PuenteRemoto\\politica.json. Lo que fija la política no se
  puede cambiar desde el programa.
"""
import copy
import json
import logging
import os
import secrets
import socket
import sys
import threading

from . import secretos
from .protocolo import ALFABETO_TEMPORAL, b64, de_b64, derivar_clave, ErrorProtocolo

log = logging.getLogger("puente.config")


def carpeta_datos() -> str:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    carpeta = os.environ.get("PUENTE_DATOS") or os.path.join(base, "PuenteRemoto")
    os.makedirs(carpeta, exist_ok=True)
    return carpeta


def ruta_politica() -> str:
    if os.environ.get("PUENTE_POLITICA"):
        return os.environ["PUENTE_POLITICA"]
    if sys.platform == "win32":
        return os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                            "PuenteRemoto", "politica.json")
    return "/etc/puente-remoto/politica.json"


def nuevo_id() -> str:
    return str(secrets.randbelow(900_000_000) + 100_000_000)


def nueva_password_temporal() -> str:
    crudo = "".join(secrets.choice(ALFABETO_TEMPORAL) for _ in range(8))
    return crudo[:4] + "-" + crudo[4:]


def formatear_id(id_equipo: str) -> str:
    s = "".join(c for c in str(id_equipo) if c.isdigit())
    return " ".join(s[i:i + 3] for i in range(0, len(s), 3))


def limpiar_id(texto: str) -> str:
    return "".join(c for c in texto if c.isdigit())


VALORES = {
    "version_config": 3,
    "id": "",
    "nombre": "",
    "sal": "",
    "pedir_confirmacion": True,
    "desatendido_activo": False,
    "desatendido_clave": "",          # protegida (DPAPI)
    "renovar_tras_sesion": True,
    "renovar_password_cada": "diaria",  # contraseña temporal: nunca, diaria (00:00), 12h, 6h, 1h
    "escucha_lan": True,
    "puerto": 47070,              # 7070 lo usa AnyDesk
    "relay_automatico": True,         # sin servidor propio: usar los de Puente Remoto (como AnyDesk)
    "relay_host": "",
    "relay_puerto": 7075,
    "relay_clave": "",                # protegida (DPAPI)
    "relay_tls": False,
    "relay_huella_tls": "",
    "permiso_control": True,
    "permiso_portapapeles": True,
    "permiso_archivos": True,
    "max_archivo_mb": 4096,
    "inactividad_min": 0,
    "calidad": "auto",
    "segundo_plano": True,            # al cerrar la ventana sigue junto al reloj
    "actualizacion_automatica": True,  # se actualiza solo con versiones firmadas
    "ultima_busqueda_actualizacion": "",
    "aviso_bandeja_visto": False,
    "libreta": [],                    # [{"destino","nombre","favorito","ultima"}]
}

# Claves que una política puede fijar, con su tipo
# cada cuánto se cambia sola la contraseña TEMPORAL (la fija del acceso desatendido nunca)
RENOVACIONES = {"nunca": "Nunca", "diaria": "Todos los días a las 00:00", "12h": "Cada 12 horas",
                "6h": "Cada 6 horas", "1h": "Cada hora"}

CLAVES_POLITICA = {
    "relay_automatico": bool, "relay_host": str, "relay_puerto": int, "relay_clave": str, "relay_tls": bool,
    "relay_huella_tls": str, "escucha_lan": bool, "puerto": int,
    "pedir_confirmacion": bool, "permitir_desatendido": bool, "permitir_archivos": bool,
    "permitir_portapapeles": bool, "permitir_control_saliente": bool,
    "inactividad_min": int, "max_archivo_mb": int, "min_largo_clave_fija": int,
    "renovar_tras_sesion": bool, "renovar_password_cada": str, "organizacion": str,
    "actualizacion_automatica": bool, "permitir_actualizar": bool, "permitir_desinstalar": bool,
}


class Politica:
    def __init__(self, ruta: str = None):
        self.ruta = ruta or ruta_politica()
        self.datos = {}
        try:
            with open(self.ruta, "r", encoding="utf-8-sig") as f:
                leido = json.load(f)
            for k, v in (leido.items() if isinstance(leido, dict) else []):
                tipo = CLAVES_POLITICA.get(k)
                if tipo and isinstance(v, tipo) and not (tipo is int and isinstance(v, bool)):
                    self.datos[k] = v
                else:
                    log.warning("Política: clave ignorada %r", k)
            log.info("Política administrada cargada de %s: %s", self.ruta, sorted(self.datos))
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("No se pudo leer la política %s", self.ruta)

    @property
    def activa(self) -> bool:
        return bool(self.datos)

    def fija(self, clave: str) -> bool:
        return clave in self.datos

    def get(self, clave, defecto=None):
        return self.datos.get(clave, defecto)


class Configuracion:
    def __init__(self, carpeta: str = None, politica: Politica = None):
        self.carpeta = carpeta or carpeta_datos()
        self.ruta = os.path.join(self.carpeta, "config.json")
        self.politica = politica or Politica()
        self._lock = threading.RLock()
        self.datos = copy.deepcopy(VALORES)
        self._cargar()

    # ---------------------------------------------------------- carga/guardado
    def _cargar(self):
        try:
            with open(self.ruta, "r", encoding="utf-8") as f:
                leidos = json.load(f)
            if isinstance(leidos, dict):
                for k, v in leidos.items():
                    defecto = VALORES.get(k)
                    if defecto is not None and type(v) is type(defecto):
                        self.datos[k] = v
            if isinstance(leidos, dict) and leidos.get("version_config", 1) < 2:
                self._migrar_v1(leidos)
            if isinstance(leidos, dict) and leidos.get("version_config", 1) < 3:
                # hasta la 2.4 el puerto era 7070, el mismo de AnyDesk: se cambia
                if self.datos["puerto"] == 7070:
                    self.datos["puerto"] = VALORES["puerto"]
                self.datos["version_config"] = 3
                self._migrada = True
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("config.json ilegible: se usan valores por defecto")
        d, cambio = self.datos, False
        if not (d["id"].isdigit() and len(d["id"]) == 9):
            d["id"], cambio = nuevo_id(), True
        if not d["nombre"]:
            d["nombre"], cambio = (socket.gethostname() or "Mi PC")[:40], True
        try:
            if len(de_b64(d["sal"])) != 16:
                raise ErrorProtocolo("sal")
        except ErrorProtocolo:
            d["sal"] = b64(secrets.token_bytes(16))
            d["desatendido_clave"], d["desatendido_activo"], cambio = "", False, True
        for k, lo, hi in (("puerto", 1, 65535), ("relay_puerto", 1, 65535),
                          ("max_archivo_mb", 1, 1_000_000), ("inactividad_min", 0, 24 * 60)):
            if not lo <= d[k] <= hi:
                d[k], cambio = VALORES[k], True
        if d["renovar_password_cada"] not in RENOVACIONES:
            d["renovar_password_cada"] = VALORES["renovar_password_cada"]
        if d["calidad"] not in ("auto", "alta", "media", "baja"):
            d["calidad"] = "auto"
        d["libreta"] = [e for e in d["libreta"] if isinstance(e, dict) and e.get("destino")][:200]
        if cambio or getattr(self, "_migrada", False):
            self.guardar()

    def _migrar_v1(self, viejos: dict):
        """Configuración de la versión 1: los secretos estaban en texto plano."""
        d = self.datos
        d["version_config"] = 2
        clave = viejos.get("relay_clave")
        if isinstance(clave, str) and clave and not clave.startswith(("dpapi:", "plano:")):
            try:
                d["relay_clave"] = secretos.proteger(clave.encode("utf-8"))
            except secretos.ErrorSecreto:
                d["relay_clave"] = ""
        # la clave fija de la v1 usaba otro cálculo: hay que volver a cargarla
        d["desatendido_clave"], d["desatendido_activo"] = "", False
        rec = viejos.get("recientes")
        if isinstance(rec, list) and not d["libreta"]:
            d["libreta"] = [{"destino": str(x), "nombre": str(x), "favorito": False, "ultima": ""}
                            for x in rec if isinstance(x, str) and x][:30]
        log.warning("Configuración de la versión 1 migrada (la contraseña fija debe cargarse de nuevo)")
        self._migrada = True

    def guardar(self):
        with self._lock:
            contenido = json.dumps(self.datos, indent=2, ensure_ascii=False)
            secretos.escribir_privado(self.ruta, contenido.encode("utf-8"))

    # ---------------------------------------------------------- acceso
    def __getitem__(self, k):
        """Valor efectivo: la política manda sobre el usuario."""
        if k in self.politica.datos:
            return self.politica.datos[k]
        if self._prohibido_por_politica(k):
            return False
        return self.datos[k]

    _PROHIBICIONES = {"desatendido_activo": "permitir_desatendido",
                      "permiso_archivos": "permitir_archivos",
                      "permiso_portapapeles": "permitir_portapapeles"}

    def _prohibido_por_politica(self, k) -> bool:
        regla = self._PROHIBICIONES.get(k)
        return bool(regla) and self.politica.get(regla) is False

    def __setitem__(self, k, v):
        with self._lock:
            self.datos[k] = v

    def bloqueado(self, k) -> bool:
        return self.politica.fija(k) or self._prohibido_por_politica(k)

    @property
    def sal(self) -> bytes:
        return de_b64(self.datos["sal"])

    @property
    def min_largo_clave(self) -> int:
        return max(10, int(self.politica.get("min_largo_clave_fija", 10)))

    @property
    def organizacion(self) -> str:
        return str(self.politica.get("organizacion", ""))

    # ---------------------------------------------------------- secretos
    def fijar_desatendido(self, password: str):
        self.datos["desatendido_clave"] = secretos.proteger(derivar_clave(password, self.sal, False))

    def clave_desatendido(self):
        if not self["desatendido_activo"] or not self.datos["desatendido_clave"]:
            return None
        try:
            return secretos.desproteger(self.datos["desatendido_clave"])
        except secretos.ErrorSecreto:
            log.warning("No se pudo leer la clave fija (¿se copió la configuración de otro usuario?)")
            return None

    def relay_clave(self) -> str:
        if self.politica.fija("relay_clave"):
            return self.politica.get("relay_clave")
        valor = self.datos["relay_clave"]
        if not valor:
            return ""
        try:
            return secretos.desproteger(valor).decode("utf-8")
        except (secretos.ErrorSecreto, UnicodeDecodeError):
            log.warning("No se pudo leer la clave del servidor intermediario")
            return ""

    def fijar_relay_clave(self, clave: str):
        self.datos["relay_clave"] = secretos.proteger(clave.encode("utf-8")) if clave else ""

    # ---------------------------------------------------------- libreta
    def registrar_en_libreta(self, destino: str, nombre: str):
        import time
        with self._lock:
            lib = self.datos["libreta"]
            previo = next((e for e in lib if e.get("destino") == destino), None)
            entrada = previo or {"destino": destino, "favorito": False}
            entrada["nombre"] = nombre[:64]
            entrada["ultima"] = time.strftime("%Y-%m-%d %H:%M")
            if previo:
                lib.remove(previo)
            lib.insert(0, entrada)
            favs = [e for e in lib if e.get("favorito")]
            resto = [e for e in lib if not e.get("favorito")][:30]
            self.datos["libreta"] = favs + resto

    def libreta_ordenada(self):
        lib = list(self.datos["libreta"])
        return [e for e in lib if e.get("favorito")] + [e for e in lib if not e.get("favorito")]
