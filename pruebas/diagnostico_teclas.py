"""Diagnóstico: qué eventos da tkinter en Windows para Bloq Mayús, Bloq Num, Shift, etc."""
import ctypes, sys, time, tkinter as tk
from ctypes import wintypes
sys.path.insert(0, "app")
from puente import plataforma
u = ctypes.windll.user32
ent = plataforma.crear_entrada()
r = tk.Tk(); r.geometry("400x200+100+100"); r.title("diag")
ev = []
r.bind("<KeyPress>", lambda e: ev.append(("abajo", e.keysym, e.keycode, e.state)))
r.bind("<KeyRelease>", lambda e: ev.append(("arriba", e.keysym, e.keycode, e.state)))
for _ in range(20): r.update(); time.sleep(0.05)
r.focus_force(); r.update()
def estado(vk): return u.GetKeyState(vk) & 1
def tocar(nombre, vks, mantener=0.0):
    ev.clear()
    for vk in vks: ent.tecla(vk, True)
    t = time.monotonic()
    while time.monotonic() - t < max(0.2, mantener): r.update(); time.sleep(0.01)
    for vk in reversed(vks): ent.tecla(vk, False)
    for _ in range(20): r.update(); time.sleep(0.02)
    print(f"{nombre:28s} caps={estado(0x14)} num={estado(0x90)} shiftabajo={bool(u.GetAsyncKeyState(0x10) & 0x8000)} eventos={ev}")
print("foco:", r.focus_get())
tocar("Bloq Mayus", [0x14]); tocar("Bloq Mayus otra vez", [0x14])
tocar("Bloq Mayus mantenida 1s", [0x14], 1.0); tocar("Bloq Mayus otra vez", [0x14])
tocar("Bloq Num", [0x90]); tocar("Bloq Num otra vez", [0x90])
tocar("Shift izq (0x10)", [0x10]); tocar("Shift izq (0xA0)", [0xA0]); tocar("Shift der (0xA1)", [0xA1])
tocar("Shift der mantenida 1s", [0xA1], 1.0)
tocar("Shift + a", [0x10, 0x41]); tocar("Ctrl der", [0xA3]); tocar("Alt izq", [0x12])
tocar("Bloq Despl", [0x91]); tocar("Bloq Despl otra vez", [0x91])
tocar("vk 0xFF (Fn en notebooks)", [0xFF])
