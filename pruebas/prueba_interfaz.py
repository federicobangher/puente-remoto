"""Prueba de humo de la interfaz (Linux con Xvfb): puerto ocupado y Reintentar,
conexión a sí misma con permisos, aviso de bloqueo de Windows, corte de red con
reconexión automática, modo "sólo ver", ícono junto al reloj y diálogos.

Uso:  xvfb-run -s "-screen 0 1600x1000x24" python pruebas/prueba_interfaz.py
"""
import os
import socket
import threading
import time
import sys
import tempfile
import faulthandler
import tkinter as tk
from tkinter import ttk

AQUI = os.path.dirname(os.path.abspath(__file__))
# La consola de Windows usa cp1252: que nunca falle un print por un carácter raro
for _flujo in (sys.stdout, sys.stderr):
    if hasattr(_flujo, "reconfigure"):
        _flujo.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.join(AQUI, "..", "app"))
os.environ["PUENTE_DATOS"] = tempfile.mkdtemp(prefix="puente_gui_")
os.environ["PUENTE_POLITICA"] = os.path.join(AQUI, "no_existe.json")
os.environ["PUENTE_SIN_LISTA_SERVIDORES"] = "1"

import mss  # noqa: E402
from PIL import Image  # noqa: E402

from puente import config as _config  # noqa: E402
from puente.ui import dialogos, principal  # noqa: E402

# puerto fijo fuera de los que Linux asigna solo a las conexiones salientes (32768-60999)
_config.VALORES["puerto"] = 17600

SALIDA = os.environ.get("CAPTURAS", os.path.join(tempfile.gettempdir(), "capturas_puente"))
os.makedirs(SALIDA, exist_ok=True)
errores = []


def captura(nombre):
    with mss.MSS() as s:
        raw = s.grab(s.monitors[1])
        Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX").save(f"{SALIDA}/{nombre}.png")
    print("captura", nombre)


def falla(texto):
    print("FALLA:", texto)
    errores.append(texto)


original = dialogos.consentimiento


def consentimiento(app, sesion, cfg, segundos, al_responder):
    d = original(app, sesion, cfg, segundos, al_responder)

    def aceptar():
        captura("2_consentimiento")
        for w in d.winfo_children()[0].winfo_children():
            if w.winfo_class() == "TFrame":
                for b in w.winfo_children():
                    if b.cget("text") == "Aceptar":
                        b.invoke()
                        return
        falla("no encontré Aceptar")
    app.root.after(1200, aceptar)
    return d


# si algo se traba, deja el estado de todos los hilos (en vez de colgarse sin decir nada)
faulthandler.dump_traceback_later(240, exit=True)

dialogos.consentimiento = consentimiento
principal.dialogos.consentimiento = consentimiento
principal.puede_elevar = lambda: True          # simula Windows sin permisos de administrador

# Ocupamos los puertos 17600-17609 para probar el aviso y "Reintentar"
ocupantes = []
for _p in range(17600, 17610):
    _o = socket.socket()
    _o.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    _o.bind(("0.0.0.0", _p))
    _o.listen(1)
    ocupantes.append(_o)

app = principal.App()
app.root.report_callback_exception = lambda *a: (falla(repr(a[1])))
r = app.root
r.geometry("+20+20")
pasos = []


def despues(ms, f):
    r.after(ms, f)


def menu_bandeja():
    import time as _t
    for _ in range(100):                  # el ícono se crea en otro hilo al arrancar
        if app.bandeja.icono is not None:
            break
        _t.sleep(0.1)
    return [(i.text, bool(i.checked)) for i in app.bandeja.icono.menu.items if i.visible and i.text]


def esperar(cond, ms_max, siguiente, nombre):
    inicio = [0]

    def revisar():
        if cond():
            siguiente()
        elif inicio[0] >= ms_max:
            falla(f"tiempo agotado: {nombre}")
            fin()
        else:
            inicio[0] += 200
            r.after(200, revisar)
    revisar()


def p_puerto():
    app._texto_renovacion()
    if "a las 00:00" not in app.lbl_pw_titulo.cget("text"):
        falla(f"no muestra cuándo cambia la contraseña: {app.lbl_pw_titulo.cget('text')}")
    if app.servicio.escucha is not None:
        falla("no detectó el puerto ocupado")
    if not app.btn_reintentar.winfo_ismapped():
        falla("no aparece el botón Reintentar")
    if not app.btn_admin.winfo_ismapped():
        falla("no aparece el botón Reiniciar como administrador")
    print("estado LAN:", app.lbl_lan.cget("text"))
    app.servicio.puerto_ocupado_por = (99999, "PuenteRemoto.exe", True)
    app.refrescar_estado()
    app.root.update_idletasks()
    if not app.btn_cerrar_otro.winfo_ismapped():
        falla("no aparece el botón para cerrar el programa que ocupa el puerto")
    if int(app.lbl_lan.cget("wraplength")) > app.lbl_lan.winfo_width():
        falla("el texto del estado puede quedar cortado")
    captura("0_puerto_ocupado")
    app.servicio.puerto_ocupado_por = None
    for o in ocupantes:
        o.close()
    app.reintentar_red()
    esperar(lambda: app.servicio.escucha is not None and not app.btn_reintentar.winfo_ismapped(),
            8000, p_conectar, "recuperar el puerto con Reintentar")


def p_conectar():
    print("estado LAN tras reintentar:", app.lbl_lan.cget("text"))
    captura("1_principal")
    textos = [t for t, _ in menu_bandeja()]
    if "Reiniciar como administrador" not in textos:
        falla("el ícono no ofrece reiniciar como administrador")
    app.var_destino.set("127.0.0.1")
    app.var_pw.set(app.servicio.password)
    app.conectar()
    esperar(lambda: app.visores and app.visores[0].sesion.cuadros > 3, 15000, p_bloqueo, "abrir el visor")


def p_bloqueo():
    v = app.visores[0]
    v.geometry("1150x700+420+240")
    app.servicio.sesion.entrada.bloqueada = True
    esperar(lambda: v.marco_bloqueo.winfo_ismapped() and app.banner_bloqueo.winfo_ismapped(),
            5000, p_bloqueo2, "mostrar el aviso de bloqueo")


def p_bloqueo2():
    captura("3_bloqueo_windows")
    app.servicio.sesion.entrada.bloqueada = False
    esperar(lambda: not app.visores[0].marco_bloqueo.winfo_ismapped(), 5000, p_corte, "levantar el aviso")


def p_corte():
    pasos.append(app.visores[0].sesion)
    app.servicio.sesion.canal.cerrar()            # corte brusco de red
    esperar(lambda: any(isinstance(w, dialogos.VentanaReconexion) for w in r.winfo_children()),
            40000, p_corte2, "abrir la ventana de reconexión")


def p_corte2():
    captura("4_reconectando")
    esperar(lambda: app.visores and app.visores[0].sesion is not pasos[0]
            and app.visores[0].sesion.cuadros > 2, 20000, p_solo_ver, "reconectar solo")


def p_diagnostico():
    v = app.visores[0]
    fin = time.monotonic() + 5
    while not v.sesion.estad_remota and time.monotonic() < fin:
        r.update()
        time.sleep(0.05)
    v._abrir_diagnostico()
    r.update()
    texto = v._diag_txt.get("1.0", "end")
    if "EL OTRO EQUIPO" not in texto or "Demora de la red" not in texto:
        falla("el diagnóstico no muestra los datos del otro equipo")
    captura("4b_diagnostico")
    v._diag.destroy()


def p_transferencia():
    v = app.visores[0]
    v._abrir_transferencia()
    t = v.transferencia
    if t is None:
        falla("no se abrió la ventana de transferencia de archivos")
        return
    t.geometry("1100x620+300+200")
    fin = time.monotonic() + 8
    while time.monotonic() < fin and ((not t.remoto.entradas and t.remoto.lbl_aviso.cget("text") in ("", "Cargando…"))
                                      or not t.local.entradas):
        r.update()
        time.sleep(0.05)
    if str(t.transient()) != str(v):
        falla("la ventana de archivos no está atada al visor (puede quedar escondida detrás)")
    v._abrir_transferencia()
    if v.transferencia is not t:
        falla("tocar «Archivos» con la ventana abierta abrió otra en vez de traer la que estaba")
    # un archivo con fecha rara o tamaño inválido no rompe la lista
    t.remoto.mostrar({"ruta": "C:\\Prueba", "padre": None, "entradas": [
        {"n": "viejo.txt", "t": 10, "m": -99999999999}, {"n": "raro.bin", "t": "x", "m": "y"},
        {"n": "bien.txt", "t": 2048, "m": 1766000000}]})
    if len(t.remoto.lista.get_children()) != 4:
        falla("una fecha rara rompió la lista de archivos")
    if not t.remoto.entradas and not t.remoto.lbl_aviso.cget("text"):
        falla("la ventana de archivos no mostró las carpetas del otro equipo")
    if not t.local.entradas:
        falla("la ventana de archivos no mostró las carpetas de este equipo")
    print("transferencia: remoto", len(t.remoto.entradas), "lugares; aviso:", t.remoto.lbl_aviso.cget("text"))
    captura("4c_transferencia")
    t.abrir_remoto("")
    fin = time.monotonic() + 8
    while time.monotonic() < fin and t.remoto.ruta:
        r.update()
        time.sleep(0.05)
    t.cerrar()
    if v.transferencia is not None:
        falla("la ventana de archivos no se cerró bien")


def p_banner_e_inicio():
    # el cartel "Controlado por" se achica solo y se despliega con un clic
    b = app.banner
    fin = time.monotonic() + app.ESPERA_ACHICAR_MS / 1000 + 3
    while time.monotonic() < fin and b._desplegado:
        r.update()
        time.sleep(0.05)
    r.update()
    if b._desplegado or not app._banner_chico.winfo_ismapped() or app._banner_grande.winfo_ismapped():
        falla("el cartel no se achicó solo")
    if b.winfo_height() > 30:
        falla(f"el cartel achicado es muy alto ({b.winfo_height()} px)")
    captura("4d_cartel_achicado")
    app._banner_chico.event_generate("<Button-1>")
    r.update()
    if not app._banner_grande.winfo_ismapped():
        falla("el cartel no se desplegó con un clic")
    app._desplegar_banner(False)
    r.update()
    # botón del menú Inicio: manda la tecla Windows (apretar y soltar)
    v = app.visores[0]
    enviadas = []
    real = v.sesion.tecla
    v.sesion.tecla = lambda vk, abajo: (enviadas.append((vk, abajo)), real(vk, abajo))
    v.btn_inicio.invoke()
    v.sesion.tecla = real
    if enviadas != [(0x5B, True), (0x5B, False)]:
        falla(f"el botón del menú Inicio mandó {enviadas}")
    if str(v.btn_inicio.winfo_manager()) != "pack" or v.btn_inicio.winfo_x() <= v.btn_pc.winfo_x():
        falla("el botón del menú Inicio no está al lado de «Completa»")


def p_solo_ver():
    p_diagnostico()
    p_transferencia()
    p_banner_e_inicio()
    print("reconectado: cuadros", app.visores[0].sesion.cuadros)
    if sum(1 for t in threading.enumerate() if t.name == "video" and t.is_alive()) != 1:
        falla("quedó más de un hilo de video")
    if any(isinstance(w, dialogos.VentanaReconexion) and w.winfo_exists() for w in r.winfo_children()):
        falla("quedó abierta la ventana de reconexión")
    app.alternar_control()
    esperar(lambda: app.visores[0].lbl_modo.winfo_ismapped(), 5000, p_cerrar, "modo sólo ver")


def p_cerrar():
    captura("5_solo_ver")
    v = app.visores[0]
    v._guardar_captura()
    v.cerrar()
    esperar(lambda: app.banner is None and not app.visores, 5000, p_dialogos, "cerrar la sesión")


def p_dialogos():
    if any(isinstance(w, dialogos.VentanaReconexion) and w.winfo_exists() for w in r.winfo_children()):
        falla("cerrar a propósito no debe reconectar")
    dialogos.VentanaHistorial(app)
    despues(800, p_dialogos2)


def p_dialogos2():
    captura("6_historial")
    for w in r.winfo_children():
        if isinstance(w, tk.Toplevel):
            w.destroy()
    app.abrir_configuracion()
    despues(800, p_fin)


def p_fin():
    captura("7_configuracion")
    for w in r.winfo_children():
        if isinstance(w, dialogos.VentanaConfiguracion):
            nb = next(c for c in w.winfo_children() if isinstance(c, ttk.Notebook))
            nb.select(1)                                   # pestaña Seguridad
            r.update()
            captura("7b_seguridad")
            if w.v["renovar_password_cada"].get() != "diaria":
                falla("la opción de cambio de contraseña no muestra el valor guardado")
    fin()


def fin():
    app.servicio.detener()
    app.bandeja.detener()
    r.destroy()


despues(1500, p_puerto)
app.ejecutar()
print("ERRORES:", errores if errores else "ninguno")
sys.exit(1 if errores else 0)
