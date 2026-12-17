"""Carpetas y archivos para la ventana de transferencia (los dos lados la usan).

- listar(ruta): el contenido de una carpeta. Con ruta vacía devuelve "Este equipo":
  las unidades y los accesos rápidos (Escritorio, Documentos, Descargas).
- nombre_seguro / ruta_libre: nombres válidos en Windows y sin pisar archivos.

Herramienta creada por Federico Bangher.
"""
import os
import re
import string

from .plataforma import ES_WINDOWS, _carpeta_conocida

MAX_ENTRADAS = 10000


def nombre_seguro(nombre: str) -> str:
    nombre = str(nombre).replace("\\", "/").split("/")[-1]
    nombre = re.sub(r'[<>:"|?*\x00-\x1f]', "_", nombre).strip(" .")
    base = nombre.split(".")[0].upper()
    if not nombre or base in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(COM|LPT)\d", base):
        nombre = "archivo_" + nombre
    return nombre[:180]


# ------------------------------------------------------------------ lugares prohibidos
# El permiso "Transferir archivos" deja ver, traer y dejar archivos, pero NUNCA:
# - carpetas de red (\\servidor\...): Windows mandaría la identidad del usuario a
#   ese servidor (un atacante podría capturarla);
# - los datos de Puente Remoto (identidad, configuración, registros);
# - escribir en Windows, en las carpetas de Inicio (programas que arrancan solos),
#   ni en la carpeta del programa o de sus políticas: el programa corre como
#   administrador y eso equivaldría a darle el control total del equipo.
def _norm(ruta: str) -> str:
    return os.path.normcase(os.path.realpath(ruta))


def _dentro(ruta_norm: str, base: str) -> bool:
    b = _norm(base).rstrip("\\/")
    return ruta_norm == b or ruta_norm.startswith(b + os.sep)


def _zonas(escribir: bool):
    from .config import carpeta_datos
    zonas = [(carpeta_datos(), "la carpeta de datos de Puente Remoto")]
    if escribir:
        from .actualizacion import carpeta_instalacion
        inst = carpeta_instalacion()
        if inst:
            zonas.append((inst, "la carpeta del programa Puente Remoto"))
        if ES_WINDOWS:
            for var, sub, texto in (
                    ("SystemRoot", "", "la carpeta de Windows"),
                    ("APPDATA", r"Microsoft\Windows\Start Menu\Programs\Startup",
                     "la carpeta de Inicio (programas que arrancan solos)"),
                    ("ProgramData", r"Microsoft\Windows\Start Menu\Programs\StartUp",
                     "la carpeta de Inicio de todos los usuarios"),
                    ("ProgramData", "PuenteRemoto", "la carpeta de políticas de Puente Remoto")):
                base = os.environ.get(var)
                if base:
                    zonas.append((os.path.join(base, sub) if sub else base, texto))
    return zonas


def es_ruta_de_red(ruta: str) -> bool:
    return str(ruta).replace("/", "\\").startswith("\\\\")


def motivo_prohibido(ruta: str, escribir: bool = False) -> str:
    """'' si el que controla puede usar esa ruta; si no, el motivo (para mostrárselo)."""
    texto = str(ruta or "")
    if not texto:
        return ""
    if "\x00" in texto or len(texto) > 32767:
        return "Ruta inválida"
    if es_ruta_de_red(texto):
        return "Por seguridad no se permiten carpetas de red (\\\\servidor\\...)"
    try:
        real = _norm(texto)
    except (OSError, ValueError):
        return "Ruta inválida"
    for base, nombre in _zonas(escribir):
        if _dentro(real, base):
            return f"Por seguridad no se permite {'dejar archivos en' if escribir else 'abrir'} {nombre}"
    return ""


def ruta_libre(carpeta: str, nombre: str) -> str:
    """Ruta para guardar sin pisar nada: 'foto.jpg', 'foto (1).jpg', ..."""
    base, ext = os.path.splitext(nombre)
    ruta, n = os.path.join(carpeta, nombre), 1
    while os.path.exists(ruta) or os.path.exists(ruta + ".parte"):
        ruta = os.path.join(carpeta, f"{base} ({n}){ext}")
        n += 1
    return ruta


def _unidades():
    if not ES_WINDOWS:
        return ["/"]
    try:
        return list(os.listdrives())                     # Python 3.12+
    except (AttributeError, OSError):
        return [f"{l}:\\" for l in string.ascii_uppercase if os.path.exists(f"{l}:\\")]


def raices():
    entradas = []
    for nombre, clave, defecto in (("Escritorio", "escritorio", "Desktop"),
                                   ("Documentos", "documentos", "Documents"),
                                   ("Descargas", "descargas", "Downloads")):
        ruta = _carpeta_conocida(clave, defecto)
        if os.path.isdir(ruta):
            entradas.append({"n": nombre, "d": True, "r": ruta, "t": 0, "m": 0})
    for u in _unidades():
        entradas.append({"n": u, "d": True, "r": u, "t": 0, "m": 0})
    if not ES_WINDOWS:
        casa = os.path.expanduser("~")
        if os.path.isdir(casa):
            entradas.insert(0, {"n": "Carpeta personal", "d": True, "r": casa, "t": 0, "m": 0})
    return entradas


def es_raiz(ruta: str) -> bool:
    ruta = os.path.abspath(ruta)
    return os.path.dirname(ruta) == ruta


def padre(ruta: str) -> str:
    """Carpeta de arriba; '' cuando ya es una unidad (se vuelve a 'Este equipo')."""
    if not ruta or es_raiz(ruta):
        return ""
    return os.path.dirname(os.path.abspath(ruta))


def listar(ruta: str) -> dict:
    """{"ruta", "padre", "entradas": [{n, d, t, m}], "error"?, "truncado"?}.
    Carpetas primero, después archivos, por nombre."""
    ruta = str(ruta or "")
    if not ruta:
        return {"ruta": "", "padre": None, "entradas": raices()}
    try:
        ruta = os.path.abspath(ruta)
        entradas = []
        truncado = False
        with os.scandir(ruta) as it:
            for e in it:
                if len(entradas) >= MAX_ENTRADAS:
                    truncado = True
                    break
                try:
                    es_dir = e.is_dir()
                    st = e.stat()
                    entradas.append({"n": e.name, "d": es_dir, "t": 0 if es_dir else st.st_size,
                                     "m": int(st.st_mtime)})
                except OSError:
                    continue                    # archivos del sistema sin permiso: se saltean
        entradas.sort(key=lambda x: (not x["d"], x["n"].casefold()))
        r = {"ruta": ruta, "padre": padre(ruta), "entradas": entradas}
        if truncado:
            r["truncado"] = True
        return r
    except OSError as e:
        return {"ruta": ruta, "padre": padre(ruta), "entradas": [],
                "error": f"No se puede abrir la carpeta: {e.strerror or e}"}


def crear_carpeta(ruta: str, nombre: str) -> str:
    """Crea la carpeta y devuelve '' si salió bien, o el motivo."""
    nombre = nombre_seguro(nombre)
    if not ruta or not os.path.isdir(ruta):
        return "Elegí primero una carpeta"
    try:
        os.mkdir(os.path.join(ruta, nombre))
        return ""
    except FileExistsError:
        return f"Ya existe «{nombre}»"
    except OSError as e:
        return f"No se pudo crear la carpeta: {e.strerror or e}"


def tamano_legible(n: int) -> str:
    n = float(n)
    for unidad in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unidad == "GB":
            return f"{int(n)} bytes" if unidad == "bytes" else f"{n:.2f} {unidad}".replace(".", ",")
        n /= 1024
    return ""
