"""Prueba en un Windows real: teclas apretadas de verdad (SendInput) sobre una
ventana de tkinter con el mismo teclado que usa el visor.
Herramienta creada por Federico Bangher"""
import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app"))
from puente import plataforma  # noqa: E402
from puente.ui.visor import Teclado  # noqa: E402

u = ctypes.windll.user32
ent = plataforma.crear_entrada()
fallas = []


def ok(cond, texto):
    print(("  ok    " if cond else "  FALLA ") + texto, flush=True)
    if not cond:
        fallas.append(texto)


r = tk.Tk()
r.geometry("500x300+100+100")
lienzo = tk.Canvas(r, bg="black", highlightthickness=0)
lienzo.pack(fill="both", expand=True)
enviadas, igualadas = [], []
teclado = Teclado(lambda vk, a: enviadas.append((vk, a)), plataforma.estado_bloqueos, igualadas.append)
lienzo.bind("<KeyPress>", lambda e: (teclado.evento(True, e.keysym, e.keycode), "break")[1])
lienzo.bind("<KeyRelease>", lambda e: (teclado.evento(False, e.keysym, e.keycode), "break")[1])
vivo = [time.monotonic()]


def latir():
    vivo[0] = time.monotonic()
    r.after(50, latir)


latir()
trabado = []


def guardian():                          # si la ventana se traba (modo menú), aprieta Esc
    while True:
        time.sleep(0.5)
        if time.monotonic() - vivo[0] > 3:
            trabado.append(True)
            ent.tecla(0x1B, True)
            ent.tecla(0x1B, False)
            vivo[0] = time.monotonic()


threading.Thread(target=guardian, daemon=True).start()
for _ in range(20):
    r.update()
    time.sleep(0.05)
r.focus_force()
lienzo.focus_set()


def esperar(seg=0.4):
    fin = time.monotonic() + seg
    while time.monotonic() < fin:
        r.update()
        time.sleep(0.01)


def tocar(*vks):
    for vk in vks:
        ent.tecla(vk, True)
        esperar(0.05)
    for vk in reversed(vks):
        ent.tecla(vk, False)
        esperar(0.05)
    esperar()


_pedidos = queue.Queue()


def _trabajador():
    while True:
        funcion, res, listo = _pedidos.get()
        res.append(funcion())
        listo.set()


threading.Thread(target=_trabajador, daemon=True).start()


def en_otro_hilo(funcion):
    """Como el equipo controlado: la entrada se maneja SIEMPRE desde el mismo hilo,
    que no tiene ventana (el de recepción)."""
    res, listo = [], threading.Event()
    _pedidos.put((funcion, res, listo))
    while not listo.is_set():
        r.update()
        time.sleep(0.01)
    return res[0] if res else None


mayus_inicial = plataforma.estado_bloqueos()["mayus"]

print("Shift derecho")
tocar(0xA1)
ok(enviadas == [(0xA1, True), (0xA1, False)], f"Shift derecho se suelta igual que se apretó: {enviadas}")
enviadas.clear()
tocar(0xA1, 0x41)
ok(enviadas[-1] == (0xA1, False) and not teclado.abajo, f"Shift derecho + A no deja nada apretado: {enviadas}")
enviadas.clear()

print("Bloq Mayús")
tocar(0x14)
ok(not enviadas and igualadas and igualadas[-1]["mayus"] != mayus_inicial,
   f"Bloq Mayús manda cómo quedó la luz, no la tecla: {igualadas[-1:]}")
ok(en_otro_hilo(lambda: ent.bloqueo(0x14)) == igualadas[-1]["mayus"],
   "desde otro hilo (como el equipo controlado) se lee bien la luz de Bloq Mayús")


def igualar(deseado):
    for nombre, vk in plataforma.BLOQUEOS.items():
        if nombre in deseado and bool(deseado[nombre]) != ent.bloqueo(vk):
            ent.tecla(vk, True)
            ent.tecla(vk, False)


# varias vueltas, cambiando la luz también desde "afuera" entre una y otra:
# el hilo de siempre tiene que leer bien el estado cada vez (no uno viejo)
bien = True
for vuelta in range(6):
    if vuelta % 2:
        tocar(0x14)                                  # alguien la cambia en el equipo
    actual = plataforma.estado_bloqueos()["mayus"]
    leido = en_otro_hilo(lambda: ent.bloqueo(0x14))
    objetivo = not actual
    en_otro_hilo(lambda: igualar({"mayus": objetivo}))
    esperar()
    queda = plataforma.estado_bloqueos()["mayus"]
    en_otro_hilo(lambda: igualar({"mayus": objetivo}))   # lo mismo otra vez: no cambia nada
    esperar()
    otra = plataforma.estado_bloqueos()["mayus"]
    print(f"    vuelta {vuelta}: luz={actual} leída={leido} objetivo={objetivo} quedó={queda} repetido={otra}")
    bien = bien and leido == actual and queda == objetivo and otra == objetivo
ok(bien, "el equipo controlado lee bien la luz y la prende o apaga para igualar, una y otra vez")

print("Bloq Num")
antes = plataforma.estado_bloqueos()["num"]
n = len(igualadas)
tocar(0x90)
ok(len(igualadas) > n and igualadas[-1]["num"] != antes and not enviadas, "Bloq Num: se igualan las luces")
tocar(0x90)

print("Alt sola y después una letra")
enviadas.clear()
tocar(0x12)
tocar(0x41)
ok(not trabado, "apretar Alt sola no traba la ventana")
ok((0x41, True) in enviadas and (0x41, False) in enviadas and not teclado.abajo,
   f"después de Alt las teclas siguen llegando y nada queda apretado: {enviadas}")

print("Fn / tecla sin código")
enviadas.clear()
tocar(0xFF)
ok(not enviadas, "la tecla Fn no se manda")

# dejar todo como estaba
igualar({"mayus": mayus_inicial})
esperar()
r.destroy()
print("RESULTADO:", "todo bien" if not fallas else f"FALLAS: {fallas}")
sys.exit(1 if fallas else 0)
