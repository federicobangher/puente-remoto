"""Prueba real contra el servidor público de Puente Remoto (el de servidores.json):
un equipo se registra con un ID nuevo, otro se conecta sólo con ese ID y se
mandan datos por el túnel en las dos direcciones.

Uso: python pruebas/prueba_servidor_publico.py
Herramienta creada por Federico Bangher.
"""
import os
import secrets
import sys
import tempfile
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(AQUI, "..", "app"))

from puente import red, servidores as S  # noqa: E402
from puente.identidad import Identidad  # noqa: E402

lista = S.interpretar(open(os.path.join(AQUI, "..", "servidores.json"), "rb").read())
assert lista, "servidores.json sin servidores válidos"
srv = lista[0]
print("Servidor:", srv.nombre, "->", srv.transporte, srv.host, srv.puerto, srv.ruta)

carpeta = tempfile.mkdtemp()
ident = Identidad(carpeta)
cfg = {"id": "9" + "".join(secrets.choice("0123456789") for _ in range(8))}
estados, recibido = [], {}


def al_conectar(sock, origen):
    sock.settimeout(20)
    datos = b""
    while len(datos) < 300000:
        trozo = sock.recv(65536)
        if not trozo:
            break
        datos += trozo
    recibido["n"] = len(datos)
    sock.sendall(b"eco:" + datos[:1000])
    time.sleep(1)
    sock.close()


anfitrion = red.ClienteRelay(srv, cfg, ident, al_conectar, lambda e, d: estados.append((e, d)))
anfitrion.start()
fin = time.monotonic() + 30
while time.monotonic() < fin and not any(e == "conectado" for e, _ in estados):
    time.sleep(0.2)
print("Registro del equipo:", estados[-3:])
assert any(e == "conectado" for e, _ in estados), "el equipo no se pudo registrar"

t0 = time.monotonic()
sock = red.conectar_por_relay([srv], cfg["id"])
print("Conexión sólo con el ID: OK (%.0f ms)" % ((time.monotonic() - t0) * 1000))
sock.settimeout(30)
bloque = secrets.token_bytes(300000)
t0 = time.monotonic()
sock.sendall(bloque)
resp = b""
while len(resp) < 1004:
    trozo = sock.recv(65536)
    if not trozo:
        break
    resp += trozo
dur = time.monotonic() - t0
sock.close()
anfitrion.detener()
ok = resp == b"eco:" + bloque[:1000] and recibido.get("n") == 300000
print("Datos ida y vuelta: %s (300 KB en %.2f s)" % ("OK" if ok else "FALLA", dur))
try:
    red.conectar_por_relay([srv], "111111111")
    print("ID inexistente: FALLA (se conectó)")
    ok = False
except red.SinEseEquipo as e:
    print("ID inexistente: OK (%s)" % e)
print("RESULTADO:", "TODO BIEN" if ok else "HAY FALLAS")
sys.exit(0 if ok else 1)
