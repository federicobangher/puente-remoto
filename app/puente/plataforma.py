"""Funciones propias de Windows: mouse/teclado (SendInput), posición del
cursor, DPI, carpeta de descargas e inicio con Windows.
En otros sistemas hay versiones inofensivas para poder probar."""
import logging
import os
import socket
import sys

log = logging.getLogger("puente.plataforma")

ES_WINDOWS = sys.platform == "win32"

# Teclas que Windows trata como "extendidas"
VK_EXTENDIDAS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E,
                 0x5B, 0x5C, 0x5D, 0x6F, 0x90, 0xA3, 0xA5}
VK_MODIFICADORES = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
# Teclas de bloqueo: no se reenvían como teclas sino como "cómo tienen que estar las luces"
BLOQUEOS = {"mayus": 0x14, "num": 0x90, "despl": 0x91}


def estado_bloqueos():
    """Cómo están Bloq Mayús, Bloq Num y Bloq Despl en ESTE equipo (None si no se sabe)."""
    if not ES_WINDOWS:
        return None
    try:
        import ctypes
        u = ctypes.windll.user32
        return {nombre: bool(u.GetKeyState(vk) & 1) for nombre, vk in BLOQUEOS.items()}
    except Exception:
        return None


def activar_dpi():
    if not ES_WINDOWS:
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


_GUIDS = {"descargas": "{374DE290-123F-4565-9164-39C4925E467B}",
          "imagenes": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
          "escritorio": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
          "documentos": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"}


def _carpeta_conocida(clave: str, defecto: str) -> str:
    if ES_WINDOWS:
        try:
            import ctypes
            import uuid
            from ctypes import wintypes
            guid = uuid.UUID(_GUIDS[clave])

            class GUID(ctypes.Structure):
                _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD),
                            ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]
            g = GUID(guid.fields[0], guid.fields[1], guid.fields[2],
                     (ctypes.c_ubyte * 8).from_buffer_copy(guid.bytes[8:]))
            ruta = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None,
                                                          ctypes.byref(ruta)) == 0:
                valor = ruta.value
                ctypes.windll.ole32.CoTaskMemFree(ruta)
                return valor
        except Exception:
            log.debug("SHGetKnownFolderPath falló", exc_info=True)
    return os.path.join(os.path.expanduser("~"), defecto)


def carpeta_recibidos() -> str:
    carpeta = os.path.join(_carpeta_conocida("descargas", "Downloads"), "Puente Remoto")
    os.makedirs(carpeta, exist_ok=True)
    return carpeta


def carpeta_capturas() -> str:
    carpeta = os.path.join(_carpeta_conocida("imagenes", "Pictures"), "Puente Remoto")
    os.makedirs(carpeta, exist_ok=True)
    return carpeta


def puerto_exclusivo(sock: socket.socket):
    """Evita que otro programa se 'cuelgue' del mismo puerto."""
    if ES_WINDOWS:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def espacio_libre(carpeta: str) -> int:
    import shutil
    try:
        return shutil.disk_usage(carpeta).free
    except OSError:
        return 0


def abrir_carpeta(ruta: str):
    try:
        if ES_WINDOWS:
            os.startfile(ruta)  # noqa
    except OSError:
        log.warning("No se pudo abrir %s", ruta)


# ------------------------------------------------------------------ inicio
CLAVE_RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
NOMBRE_RUN = "PuenteRemoto"


def programa_y_argumentos(*extra):
    """(ejecutable, argumentos) para volver a abrir este mismo programa."""
    if getattr(sys, "frozen", False):
        return sys.executable, " ".join(extra)
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        alt = exe[:-10] + "pythonw.exe"
        if os.path.exists(alt):
            exe = alt
    script = os.path.abspath(sys.argv[0])
    return exe, " ".join([f'"{script}"', *extra])


def comando_inicio() -> str:
    exe, args = programa_y_argumentos("--minimizado")
    return f'"{exe}" {args}'


def _quitar_run_viejo():
    """Versiones anteriores usaban la clave Run (sin permisos de administrador)."""
    if not ES_WINDOWS:
        return
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLAVE_RUN, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, NOMBRE_RUN)
    except OSError:
        pass


def _run_viejo_activo() -> bool:
    if not ES_WINDOWS:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLAVE_RUN) as k:
            winreg.QueryValueEx(k, NOMBRE_RUN)
            return True
    except OSError:
        return False


def inicio_con_windows() -> bool:
    if not ES_WINDOWS:
        return False
    if tarea_existe(TAREA_INICIO):
        return tarea_habilitada(TAREA_INICIO)
    return _run_viejo_activo()


def fijar_inicio_con_windows(activo: bool):
    """Con permisos de administrador usa la tarea programada (arranca como
    administrador sin preguntar); si no, la clave Run de siempre."""
    if not ES_WINDOWS:
        return
    if tarea_existe(TAREA_INICIO) or (es_administrador() and instalar_tareas(inicio=activo)):
        _schtasks("/Change", "/TN", TAREA_INICIO, "/ENABLE" if activo else "/DISABLE")
        _quitar_run_viejo()
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLAVE_RUN, 0, winreg.KEY_SET_VALUE) as k:
        if activo:
            winreg.SetValueEx(k, NOMBRE_RUN, 0, winreg.REG_SZ, comando_inicio())
        else:
            try:
                winreg.DeleteValue(k, NOMBRE_RUN)
            except OSError:
                pass


# ------------------------------------------------------------------ tareas programadas
# Abrir siempre con permisos de administrador SIN que Windows pregunte cada vez:
# tareas programadas con «máximos privilegios» (las crea el instalador, que ya
# corre como administrador). El programa, si se abre sin permisos, lanza la
# tarea y se cierra.
TAREA = "Puente Remoto"
TAREA_SEGUNDO_PLANO = "Puente Remoto (segundo plano)"
TAREA_INICIO = "Puente Remoto (inicio con Windows)"
SIN_VENTANA = 0x08000000


def _schtasks(*args, timeout=20):
    import subprocess
    try:
        r = subprocess.run(["schtasks.exe", *args], capture_output=True, timeout=timeout,
                           creationflags=SIN_VENTANA if ES_WINDOWS else 0)
        salida = (r.stdout or b"") + (r.stderr or b"")
        if salida[:2] in (b"\xff\xfe", b"\xfe\xff"):
            texto = salida.decode("utf-16", "replace")
        elif b"\x00" in salida[:200]:
            texto = salida.decode("utf-16-le", "replace")
        else:
            texto = salida.decode("mbcs" if ES_WINDOWS else "utf-8", "replace")
        return r.returncode, texto
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def tarea_existe(nombre: str = TAREA) -> bool:
    return ES_WINDOWS and _schtasks("/Query", "/TN", nombre)[0] == 0


def tarea_habilitada(nombre: str) -> bool:
    codigo, xml = _schtasks("/Query", "/TN", nombre, "/XML")
    if codigo != 0:
        return False
    import re
    m = re.search(r"<Settings>.*?<Enabled>(true|false)</Enabled>", xml, re.S)
    return not (m and m.group(1) == "false")


def lanzar_tarea(nombre: str) -> bool:
    return _schtasks("/Run", "/TN", nombre)[0] == 0


def _xml(texto: str) -> str:
    from xml.sax.saxutils import escape
    return escape(texto, {'"': "&quot;"})


def _xml_tarea(comando, argumentos, carpeta, usuario, al_iniciar_sesion, habilitada):
    disparador = (f"<LogonTrigger><Enabled>true</Enabled><UserId>{_xml(usuario)}</UserId>"
                  f"<Delay>PT15S</Delay></LogonTrigger>") if al_iniciar_sesion else ""
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Author>Federico Bangher</Author><Description>Abre Puente Remoto con permisos de administrador (para poder manejar todas las ventanas del equipo).</Description></RegistrationInfo>
  <Triggers>{disparador}</Triggers>
  <Principals><Principal id="Author"><UserId>{_xml(usuario)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>Parallel</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><AllowHardTerminate>false</AllowHardTerminate><StartWhenAvailable>false</StartWhenAvailable><RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable><IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings><AllowStartOnDemand>true</AllowStartOnDemand><Enabled>{"true" if habilitada else "false"}</Enabled><Hidden>false</Hidden><RunOnlyIfIdle>false</RunOnlyIfIdle><WakeToRun>false</WakeToRun><ExecutionTimeLimit>PT0S</ExecutionTimeLimit><Priority>7</Priority></Settings>
  <Actions Context="Author"><Exec><Command>{_xml(comando)}</Command><Arguments>{_xml(argumentos)}</Arguments><WorkingDirectory>{_xml(carpeta)}</WorkingDirectory></Exec></Actions>
</Task>
"""


def instalar_tareas(inicio: bool = False) -> bool:
    """Crea (o actualiza) las tres tareas. Hace falta ser administrador."""
    if not ES_WINDOWS or not es_administrador():
        return False
    import tempfile
    usuario = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    exe, base = programa_y_argumentos("--desde-tarea")
    carpeta = os.path.dirname(os.path.abspath(sys.argv[0])) if not getattr(sys, "frozen", False) \
        else os.path.dirname(sys.executable)
    tareas = ((TAREA, base, False, True),
              (TAREA_SEGUNDO_PLANO, base + " --minimizado", False, True),
              (TAREA_INICIO, base + " --minimizado", True, inicio))
    todo_bien = True
    for nombre, args, al_iniciar, habilitada in tareas:
        ruta = os.path.join(tempfile.gettempdir(), f"puente_tarea_{os.getpid()}.xml")
        try:
            with open(ruta, "w", encoding="utf-16") as f:
                f.write(_xml_tarea(exe, args, carpeta, usuario, al_iniciar, habilitada))
            codigo, texto = _schtasks("/Create", "/TN", nombre, "/XML", ruta, "/F")
            if codigo != 0:
                todo_bien = False
                log.warning("No se pudo crear la tarea %s: %s", nombre, texto.strip())
        finally:
            try:
                os.remove(ruta)
            except OSError:
                pass
    if todo_bien:
        _quitar_run_viejo()
    return todo_bien


def quitar_tareas():
    for nombre in (TAREA, TAREA_SEGUNDO_PLANO, TAREA_INICIO):
        _schtasks("/Delete", "/TN", nombre, "/F")


GUARDAS_ELEVACION = ("--desde-tarea", "--elevado", "--sin-admin")


def abrir_como_administrador(minimizado: bool) -> bool:
    """Si este proceso no es administrador, abre el programa como administrador
    (por la tarea programada, sin preguntar; si no existe, con el aviso de Windows).
    Devuelve True si lo lanzó (entonces este proceso debe cerrarse)."""
    if not ES_WINDOWS or es_administrador():
        return False
    nombre = TAREA_SEGUNDO_PLANO if minimizado else TAREA
    if tarea_existe(nombre) and lanzar_tarea(nombre):
        return True
    extra = ("--minimizado",) if minimizado else ()
    return reiniciar_como_administrador(*extra)


# ------------------------------------------------------------------ energía
def mantener_despierto(activo: bool):
    """Durante una sesión, que Windows no suspenda el equipo ni apague la
    pantalla (si se apaga, no hay imagen que mandar). Vale para el hilo que lo
    llama: se activa y se desactiva desde el mismo hilo."""
    if not ES_WINDOWS:
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED, ES_DISPLAY_REQUIRED = 0x80000000, 0x1, 0x2
        k32 = ctypes.windll.kernel32
        k32.SetThreadExecutionState.restype = ctypes.c_uint
        k32.SetThreadExecutionState.argtypes = [ctypes.c_uint]
        k32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED if activo else 0))
    except Exception:
        log.debug("No se pudo cambiar el estado de energía", exc_info=True)


# ------------------------------------------------------------------ instancias
def carpeta_instancias() -> str:
    base = os.environ.get("APPDATA") if ES_WINDOWS else os.path.expanduser("~/.config")
    carpeta = os.path.join(os.environ.get("PUENTE_DATOS") or os.path.join(base or "", "PuenteRemoto"),
                           "instancias")
    os.makedirs(carpeta, exist_ok=True)
    return carpeta


def registrar_instancia():
    ruta = os.path.join(carpeta_instancias(), f"{os.getpid()}.pid")
    try:
        with open(ruta, "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass
    return ruta


def es_otra_instancia(pid) -> bool:
    return bool(pid) and pid != os.getpid() and os.path.exists(os.path.join(carpeta_instancias(), f"{pid}.pid"))


def cerrar_proceso(pid: int) -> bool:
    if not ES_WINDOWS:
        try:
            os.kill(pid, 15)
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x0001 | 0x00100000, False, pid)        # TERMINATE | SYNCHRONIZE
    if not h:
        return False
    try:
        ok = bool(k32.TerminateProcess(h, 1))
        k32.WaitForSingleObject(h, 3000)
    finally:
        k32.CloseHandle(h)
    if ok:
        try:
            os.remove(os.path.join(carpeta_instancias(), f"{pid}.pid"))
        except OSError:
            pass
    return ok


# ------------------------------------------------------------------ fuera de la captura
WDA_EXCLUDEFROMCAPTURE = 0x11


def excluir_de_captura(ventana) -> bool:
    """Hace que una ventana de tkinter se vea en el monitor pero NO en las capturas
    de pantalla (Windows 10 2004 o más nuevo): así el cartel «Controlado por» no
    tapa la imagen que ve el que controla. Devuelve False si Windows no lo permite."""
    if not ES_WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        ventana.update_idletasks()
        hwnd = int(ventana.wm_frame(), 16)
        if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
            log.info("Windows no deja excluir la ventana de la captura (error %s)", ctypes.get_last_error())
            return False
        return True
    except Exception:
        log.debug("excluir_de_captura falló", exc_info=True)
        return False


GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x20
WS_EX_LAYERED = 0x80000


def atravesable(ventana, activo: bool) -> bool:
    """Con activo=True los clics atraviesan la ventana (van a lo que hay abajo).
    Se usa para la pastilla «Controlado por»: el que controla no la ve, así que
    sus clics no tienen que quedar atrapados en ella."""
    if not ES_WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        if activo:
            ventana.attributes("-alpha", 0.97)       # ventana "en capas": requisito para atravesarla
        ventana.update_idletasks()
        hwnd = int(ventana.wm_frame(), 16)
        estilo = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        nuevo = (estilo | WS_EX_TRANSPARENT | WS_EX_LAYERED) if activo else (estilo & ~WS_EX_TRANSPARENT)
        if nuevo != estilo:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, nuevo)
        return bool(user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TRANSPARENT) == activo
    except Exception:
        log.debug("atravesable falló", exc_info=True)
        return False


def marcar_como_de_otro_equipo(ruta: str):
    """Marca el archivo como descargado (Zone.Identifier), igual que un navegador:
    si es un programa, Windows avisa antes de abrirlo."""
    if not ES_WINDOWS:
        return
    try:
        with open(ruta + ":Zone.Identifier", "w", encoding="ascii", newline="") as f:
            f.write("[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=about:internet\r\n")
    except OSError:
        pass                    # disco que no es NTFS (por ejemplo un pendrive FAT32)


# ------------------------------------------------------------------ administrador
def es_administrador() -> bool:
    """¿Este proceso corre con permisos de administrador (elevado)?"""
    if not ES_WINDOWS:
        return hasattr(os, "geteuid") and os.geteuid() == 0
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def ventana_activa_elevada() -> bool:
    """True si la ventana que tiene el foco es de un programa abierto como
    administrador y este proceso NO lo es: en ese caso Windows (UIPI)
    descarta el mouse y el teclado que mandamos."""
    if not ES_WINDOWS or es_administrador():
        return False
    try:
        import ctypes
        from ctypes import wintypes
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        adv = ctypes.windll.advapi32
        u32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        k32.OpenProcess.restype = wintypes.HANDLE
        proc = k32.OpenProcess(0x1000, False, pid.value)       # QUERY_LIMITED_INFORMATION
        if not proc:
            return ctypes.GetLastError() == 5                   # acceso denegado: proceso superior
        try:
            token = wintypes.HANDLE()
            if not adv.OpenProcessToken(proc, 0x0008, ctypes.byref(token)):   # TOKEN_QUERY
                return True
            try:
                elevado, largo = wintypes.DWORD(), wintypes.DWORD()
                if adv.GetTokenInformation(token, 20, ctypes.byref(elevado), 4, ctypes.byref(largo)):
                    return bool(elevado.value)
                return False
            finally:
                k32.CloseHandle(token)
        finally:
            k32.CloseHandle(proc)
    except Exception:
        log.debug("No se pudo revisar la ventana activa", exc_info=True)
        return False


def reiniciar_como_administrador(*extra) -> bool:
    """Abre otra copia del programa pidiendo permisos de administrador (UAC).
    Devuelve True si Windows la lanzó (el usuario aceptó)."""
    if not ES_WINDOWS:
        return False
    import ctypes
    exe, args = programa_y_argumentos("--elevado", *extra)
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    r = shell32.ShellExecuteW(None, "runas", exe, args, None, 1)
    return (r or 0) > 32


def proceso_en_puerto(puerto: int):
    """Quién usa un puerto TCP local: ('escuchando', nombre, pid),
    ('cerrandose', None, None) o None."""
    if not ES_WINDOWS:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class FILA(ctypes.Structure):
            _fields_ = [("estado", wintypes.DWORD), ("dir_local", wintypes.DWORD),
                        ("puerto_local", wintypes.DWORD), ("dir_remota", wintypes.DWORD),
                        ("puerto_remoto", wintypes.DWORD), ("pid", wintypes.DWORD)]
        ip = ctypes.windll.iphlpapi
        tam = wintypes.DWORD(0)
        ip.GetExtendedTcpTable(None, ctypes.byref(tam), False, 2, 5, 0)
        buf = ctypes.create_string_buffer(tam.value + 4096)
        tam = wintypes.DWORD(len(buf))
        if ip.GetExtendedTcpTable(buf, ctypes.byref(tam), False, 2, 5, 0) != 0:
            return None
        n = wintypes.DWORD.from_buffer(buf).value
        filas = (FILA * n).from_buffer(buf, 4)
        cerrandose = False
        for f in filas:
            if socket.ntohs(f.puerto_local & 0xFFFF) != puerto:
                continue
            if f.estado == 2:                                   # LISTEN
                return "escuchando", _nombre_proceso(f.pid), f.pid
            cerrandose = True
        return ("cerrandose", None, None) if cerrandose else None
    except Exception:
        log.debug("No se pudo leer la tabla TCP", exc_info=True)
        return None


def _nombre_proceso(pid: int) -> str:
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = wintypes.HANDLE
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return f"PID {pid}"
        try:
            buf = ctypes.create_unicode_buffer(1024)
            tam = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(tam)):
                return os.path.basename(buf.value)
        finally:
            k32.CloseHandle(h)
    except Exception:
        pass
    return f"PID {pid}"


# ------------------------------------------------------------------ entrada
class EntradaNula:
    """Para pruebas fuera de Windows: registra lo que haría."""

    def __init__(self):
        self.registro = []
        self.bloqueada = False          # para pruebas: simula UIPI
        self.bloqueos = {}              # para pruebas: luces de Bloq Mayús / Num / Despl

    def ventana_elevada(self):
        return self.bloqueada

    def mover(self, x, y):
        self.registro.append(("mover", x, y))

    def boton(self, boton, abajo, x, y):
        self.registro.append(("boton", boton, abajo, x, y))

    def rueda(self, delta, x, y):
        self.registro.append(("rueda", delta, x, y))

    def tecla(self, vk, abajo):
        self.registro.append(("tecla", vk, abajo))
        if abajo and vk in BLOQUEOS.values():
            self.bloqueos[vk] = not self.bloqueos.get(vk, False)

    def bloqueo(self, vk):
        return self.bloqueos.get(vk, False)

    def cursor(self):
        return None

    def escritorio_virtual(self):
        return (0, 0, 1920, 1080)


if ES_WINDOWS:
    import ctypes
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_size_t

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                    ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                    ("wParamH", wintypes.WORD)]

    class _UNION(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

    class INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    _user32.SendInput.restype = wintypes.UINT
    _user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
    _user32.MapVirtualKeyW.restype = wintypes.UINT
    _user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
    _user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)

    M_MOVE, M_LDOWN, M_LUP, M_RDOWN, M_RUP = 0x1, 0x2, 0x4, 0x8, 0x10
    M_MDOWN, M_MUP, M_WHEEL, M_VDESK, M_ABS = 0x20, 0x40, 0x800, 0x4000, 0x8000
    K_EXT, K_UP = 0x1, 0x2

    class EntradaWindows:
        fallos = 0

        def ventana_elevada(self):
            return ventana_activa_elevada()

        def escritorio_virtual(self):
            g = _user32.GetSystemMetrics
            return (g(76), g(77), max(1, g(78)), max(1, g(79)))

        def _abs(self, x, y):
            vx, vy, vw, vh = self.escritorio_virtual()
            ax = int(round((x - vx) * 65535 / max(1, vw - 1)))
            ay = int(round((y - vy) * 65535 / max(1, vh - 1)))
            return max(0, min(65535, ax)), max(0, min(65535, ay))

        def _mouse(self, flags, x, y, data=0):
            ax, ay = self._abs(x, y)
            inp = INPUT(type=0)
            inp.mi = MOUSEINPUT(ax, ay, data & 0xFFFFFFFF, flags | M_ABS | M_VDESK | M_MOVE, 0, 0)
            self._enviar(inp)

        def _enviar(self, inp):
            if _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)) != 1:
                self.fallos += 1
                log.debug("SendInput rechazado (error %s)", ctypes.get_last_error())

        def mover(self, x, y):
            self._mouse(0, x, y)

        def boton(self, boton, abajo, x, y):
            flags = {(1, True): M_LDOWN, (1, False): M_LUP,
                     (2, True): M_MDOWN, (2, False): M_MUP,
                     (3, True): M_RDOWN, (3, False): M_RUP}.get((boton, abajo))
            if flags:
                self._mouse(flags, x, y)

        def rueda(self, delta, x, y):
            self._mouse(M_WHEEL, x, y, delta)

        def tecla(self, vk, abajo):
            if not 0 < vk < 256:
                return
            flags = 0 if abajo else K_UP
            if vk in VK_EXTENDIDAS:
                flags |= K_EXT
            scan = _user32.MapVirtualKeyW(vk, 0) & 0xFFFF
            inp = INPUT(type=1)
            inp.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
            self._enviar(inp)

        def bloqueo(self, vk):
            """¿Está prendida esa luz (Bloq Mayús, Num o Despl) en este equipo?"""
            return bool(_user32.GetKeyState(vk) & 1)

        def cursor(self):
            p = wintypes.POINT()
            if _user32.GetCursorPos(ctypes.byref(p)):
                return p.x, p.y
            return None

    def crear_entrada():
        return EntradaWindows()
else:
    def crear_entrada():
        return EntradaNula()
