"""Pruebas automáticas de Puente Remoto 2 (sin interfaz gráfica).

Uso:  python pruebas/prueba_integral.py
"""
import datetime
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
# La consola de Windows usa cp1252: que nunca falle un print por un carácter raro
for _flujo in (sys.stdout, sys.stderr):
    if hasattr(_flujo, "reconfigure"):
        _flujo.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, os.path.join(AQUI, "..", "app"))
RELAY = os.path.join(AQUI, "..", "servidor_relay", "relay.py")

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from puente import cliente, registro  # noqa: E402
from puente import protocolo as P  # noqa: E402
from puente.config import Configuracion, Politica  # noqa: E402
from puente.identidad import EquiposConocidos, Identidad  # noqa: E402
from puente.plataforma import EntradaNula  # noqa: E402
from puente.red import buscar_equipos  # noqa: E402
from puente.servicio import Servicio  # noqa: E402

TMP = tempfile.mkdtemp(prefix="puente_prueba_")
# datos aparte de los reales y sin leer la lista de servidores de internet
os.environ["PUENTE_DATOS"] = os.path.join(TMP, "datos")
os.environ["PUENTE_SIN_LISTA_SERVIDORES"] = "1"
FALLAS, TOTAL = [], [0]


def ok(cond, texto):
    TOTAL[0] += 1
    print(("  OK    " if cond else "  FALLA ") + texto)
    if not cond:
        FALLAS.append(texto)


def esperar(cond, t=6.0):
    fin = time.time() + t
    while time.time() < fin:
        if cond():
            return True
        time.sleep(0.02)
    return False


class CapturaFalsa:
    t0 = time.time()

    def monitores(self):
        return [{"left": 0, "top": 0, "width": 3840, "height": 1080},
                {"left": 0, "top": 0, "width": 1920, "height": 1080},
                {"left": 1920, "top": 0, "width": 1920, "height": 1080}]

    def capturar(self, indice):
        img = Image.new("RGB", (1920, 1080), (30, 30, 30))
        x = int((time.time() - self.t0) * 300) % 1700
        ImageDraw.Draw(img).rectangle([x, 300, x + 200, 500], fill=(220, 40, 40))
        return img

    def cerrar(self):
        pass


class UIFalsa:
    def __init__(self):
        self.consentir, self.permisos = True, {"control": True, "portapapeles": True, "archivos": True}
        self.preguntas, self.portapapeles, self.archivos, self.eventos = 0, [], [], []

    def estado_red_cambiado(self):
        pass

    def pedir_consentimiento(self, sesion):
        self.preguntas += 1
        return self.consentir, dict(self.permisos)

    def sesion_iniciada(self, s):
        self.eventos.append("inicio")

    def sesion_terminada(self, s, motivo):
        self.eventos.append("fin:" + motivo)

    def poner_portapapeles(self, t):
        self.portapapeles.append(t)

    def archivo_recibido(self, r):
        self.archivos.append(r)

    def password_cambiada(self):
        self.eventos.append("password")

    def bloqueo_cambiado(self, s, bloqueada):
        self.eventos.append(f"bloqueo:{bloqueada}")


def nueva_cfg(nombre, politica=None, **extra):
    carpeta = os.path.join(TMP, nombre)
    os.makedirs(carpeta, exist_ok=True)
    c = Configuracion(carpeta, politica or Politica(os.path.join(TMP, "no_existe.json")))
    c["nombre"] = nombre
    for k, v in extra.items():
        c[k] = v
    return c


def bucle_ack(s):
    def f():
        while s.activo:
            if s.nuevo:
                s.tomar_para_dibujar()
            time.sleep(0.01)
    threading.Thread(target=f, daemon=True).start()


def cert_autofirmado(carpeta):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    clave = ec.generate_private_key(ec.SECP256R1())
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "relay-prueba")])
    ahora = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre)
            .public_key(clave.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(ahora - datetime.timedelta(days=1))
            .not_valid_after(ahora + datetime.timedelta(days=30)).sign(clave, hashes.SHA256()))
    rc, rk = os.path.join(carpeta, "c.pem"), os.path.join(carpeta, "k.pem")
    with open(rc, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(rk, "wb") as f:
        f.write(clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    import hashlib
    return rc, rk, hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def prueba_actualizacion():
    """Servidor local que imita a GitHub + firmas con el mismo formato que Firmar.cmd."""
    import base64
    import hashlib
    import http.server
    import zipfile
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from puente import actualizacion as A

    print("I) Actualización desde GitHub (simulado)")
    ok(A.es_mas_nueva("2.10.0", "2.9.9") and not A.es_mas_nueva("2.3.0", "2.3.0")
       and not A.es_mas_nueva("basura", "1.0.0"), "comparación de versiones")
    # entrega real armada con herramientas/empaquetar.py
    dist = os.path.join(TMP, "dist")
    subprocess.run([sys.executable, os.path.join(AQUI, "..", "herramientas", "empaquetar.py"), "--salida", dist],
                   check=True, stdout=subprocess.DEVNULL)
    from puente import VERSION
    nombre = f"PuenteRemoto-{VERSION}.zip"
    zip_ruta = os.path.join(dist, nombre)
    with zipfile.ZipFile(zip_ruta) as z:
        nombres = z.namelist()
        bat = z.read(f"PuenteRemoto_v{VERSION}/INSTALAR.bat")
        ps1 = z.read(f"PuenteRemoto_v{VERSION}/instalador/instalar.ps1")
    ok(b"\r\n" in bat and ps1.startswith(b"\xef\xbb\xbf"), "entrega con formato de Windows (CRLF, BOM)")
    ok(not any("Firmar" in n or "herramientas" in n or "__pycache__" in n for n in nombres),
       "la entrega no incluye herramientas de firma ni basura")
    ok(os.path.exists(os.path.join(dist, "notas.md")), "notas de la versión desde CAMBIOS.txt")

    clave = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    pub = clave.public_key().public_numbers()
    modulo = pub.n.to_bytes(384, "big")
    id_clave = hashlib.sha256(modulo).hexdigest()[:16]
    linea = f"{id_clave} {base64.b64encode(modulo).decode()} {base64.b64encode(pub.e.to_bytes(3, 'big')).decode()} prueba"
    ruta_claves = os.path.join(TMP, "claves.txt")
    open(ruta_claves, "w").write("# prueba\n" + linea + "\n")
    claves = A.claves_de_firma(ruta_claves)
    ok(len(claves) == 1, "lectura de claves de firma")

    def firmar(archivo, version, sha):
        f = clave.sign(A.mensaje_firma(archivo, version, sha), padding.PKCS1v15(), hashes.SHA256())
        return (f"{A.CABECERA_FIRMA}\narchivo: {archivo}\nversion: {version}\nsha256: {sha}\n"
                f"clave: {id_clave}\nfirma: {base64.b64encode(f).decode()}\n")

    datos_zip = open(zip_ruta, "rb").read()
    sha = hashlib.sha256(datos_zip).hexdigest()
    nueva = "99.0.0"
    nombre_n = f"PuenteRemoto-{nueva}.zip"
    archivos = {nombre_n: datos_zip, nombre_n + ".sha256": f"{sha}  {nombre_n}\n".encode()}
    estado = {"firma": None, "api": 200, "web": 200}
    repo = "/" + A.REPO

    class Manejador(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def responder(self, codigo, cuerpo=b"", extra=()):
            self.send_response(codigo)
            for k, v in extra:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def do_GET(self):
            base = f"http://127.0.0.1:{self.server.server_port}"
            descarga = f"{repo}/releases/download/v{nueva}/"
            if self.path == f"/repos{repo}/releases/latest":                 # API
                if estado["api"] != 200:
                    return self.responder(estado["api"], b'{"message":"API rate limit exceeded"}')
                assets = [{"name": n, "browser_download_url": f"{base}{descarga}{n}"} for n in archivos]
                if estado["firma"]:
                    assets.append({"name": nombre_n + ".firma",
                                   "browser_download_url": f"{base}{descarga}{nombre_n}.firma"})
                return self.responder(200, json.dumps({"tag_name": "v" + nueva, "body": "Novedades",
                                                       "assets": assets, "html_url": base}).encode())
            if self.path == f"{repo}/releases/latest":                       # página web
                if estado["web"] != 200:
                    return self.responder(estado["web"])
                return self.responder(302, extra=[("Location", f"{base}{repo}/releases/tag/v{nueva}")])
            if self.path == f"{repo}/releases/tag/v{nueva}":
                return self.responder(200, b"<html>version</html>")
            if self.path == f"{repo}/v{nueva}/CAMBIOS.txt":                   # raw
                return self.responder(200, f"\ufeff{nueva}  (hoy) - Prueba\r\n  - Algo nuevo\r\n\r\n"
                                           f"1.0.0  (antes)\r\n  - viejo\r\n".encode("utf-8"))
            if self.path.startswith(descarga):
                n = self.path[len(descarga):]
                cuerpo = (estado["firma"].encode() if estado["firma"] else None) if n.endswith(".firma") \
                    else archivos.get(n)
                if cuerpo is None:
                    return self.responder(404)
                return self.responder(200, cuerpo)
            self.responder(404)

    servidor = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    A.API = A.WEB = A.RAW = f"http://127.0.0.1:{servidor.server_port}"
    original = A.claves_de_firma
    A.claves_de_firma = lambda ruta=None: claves
    try:
        estado["api"] = 403                                       # API sin consultas disponibles
        info = A.buscar()
        ok(info["nueva"] and info["version"] == nueva and not info["firmada"]
           and info["notas"].startswith(nueva) and "viejo" not in info["notas"],
           "encuentra la versión nueva por la página de GitHub (sin usar la API)")
        estado["api"], estado["web"] = 200, 500
        info_api = A.buscar()
        ok(info_api["version"] == nueva and info_api["url_zip"], "si la página falla, usa la API")
        estado["api"] = 403
        try:
            A.buscar()
            ok(False, "límite")
        except A.ErrorActualizacion as e:
            ok("limitó" in str(e) and "rate limit" not in str(e), f"límite de GitHub explicado: {e}")
        estado["api"], estado["web"] = 403, 200
        puede, motivo = A.puede_instalarse_sola(info)
        ok(not puede and "firmada" in motivo, f"sin firma no se instala sola: {motivo}")
        try:
            A.descargar_y_verificar(info)
            ok(False, "sin firma")
        except A.ErrorActualizacion as e:
            ok("no está firmada" in str(e), "la descarga sin firma se rechaza")
        estado["firma"] = firmar(nombre_n, "98.0.0", sha)          # firma de OTRA versión
        info = A.buscar()
        try:
            A.descargar_y_verificar(info)
            ok(False, "firma de otra versión")
        except A.ErrorActualizacion as e:
            ok("otra versión" in str(e), "firma de otra versión rechazada")
        estado["firma"] = firmar(nombre_n, nueva, sha)
        info = A.buscar()
        ok(A.puede_instalarse_sola(info)[0], "firmada: se puede instalar sola")
        ruta = A.descargar_y_verificar(info)
        ps1 = A.preparar_instalador(ruta)
        ok(ps1.endswith(os.path.join("instalador", "instalar.ps1")), "descarga verificada y lista para instalar")
        archivos[nombre_n] = datos_zip[:-10] + b"0123456789"      # alguien cambió el archivo
        try:
            A.descargar_y_verificar(A.buscar())
            ok(False, "archivo alterado")
        except A.ErrorActualizacion as e:
            ok("SHA-256" in str(e), "archivo alterado rechazado")
        archivos[nombre_n] = datos_zip
        otra = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        f = otra.sign(A.mensaje_firma(nombre_n, nueva, sha), padding.PKCS1v15(), hashes.SHA256())
        estado["firma"] = firmar(nombre_n, nueva, sha).rsplit("firma: ", 1)[0] + "firma: " + base64.b64encode(f).decode()
        try:
            A.descargar_y_verificar(A.buscar())
            ok(False, "firma falsa")
        except A.ErrorActualizacion as e:
            ok("NO es válida" in str(e), "firma hecha con otra clave rechazada")
        A.marcar_en_curso("9.9.9")
        en_curso = A.leer_estado()
        with open(A.ruta_estado(), "w", encoding="utf-8-sig") as f:    # así lo escribe el instalador
            f.write('{"version": "9.9.9", "resultado": "error", "mensaje": "sin internet", "log": "x.log"}')
        fallo = A.leer_estado()
        A.borrar_estado()
        ok(en_curso and en_curso["resultado"] == "en_curso" and fallo["mensaje"] == "sin internet"
           and A.leer_estado() is None, "el resultado de la instalación queda registrado para avisarlo")
        malo = os.path.join(TMP, "malo.zip")
        with zipfile.ZipFile(malo, "w") as z:
            z.writestr("../../fuera.txt", "x")
        try:
            A.preparar_instalador(malo)
            ok(False, "zip malicioso")
        except A.ErrorActualizacion:
            ok(True, "un .zip con rutas peligrosas se rechaza")
    finally:
        A.claves_de_firma = original
        servidor.shutdown()


def _clave_de_firma_de_prueba():
    """Clave RSA de prueba con el mismo formato que Firmar.cmd (claves_de_firma.txt y .firma)."""
    import base64
    import hashlib
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from puente import actualizacion as A
    priv = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    nums = priv.public_key().public_numbers()
    modulo = nums.n.to_bytes(384, "big")
    exponente = nums.e.to_bytes(3, "big")
    ident = hashlib.sha256(modulo).hexdigest()[:16]
    ruta = os.path.join(TMP, "claves_prueba.txt")
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(f"{ident} {base64.b64encode(modulo).decode()} {base64.b64encode(exponente).decode()} prueba\n")
    claves = A.claves_de_firma(ruta)
    assert claves, "la clave de prueba no se pudo leer"

    def firmar(datos, version):
        sha = hashlib.sha256(datos).hexdigest()
        firma = priv.sign(A.mensaje_firma("servidores.json", f"lista-{version}", sha), padding.PKCS1v15(), hashes.SHA256())
        return (f"{A.CABECERA_FIRMA}\narchivo: servidores.json\nversion: lista-{version}\nsha256: {sha}\n"
                f"clave: {ident}\nfirma: {base64.b64encode(firma).decode()}\n").encode()
    return claves, firmar


def _prueba_transferencia(s, srv):
    """Ventana de transferencia: listar, crear carpeta, enviar a una carpeta elegida,
    traer archivos del otro equipo, cancelar y nombres repetidos."""
    import hashlib
    from puente import archivos as AR
    ok(s.puede_transferir(), f"el otro equipo informa su versión ({s.version_remota})")
    remoto = os.path.join(TMP, "remoto")
    local = os.path.join(TMP, "local")
    os.makedirs(remoto, exist_ok=True)
    os.makedirs(local, exist_ok=True)
    listas, bajadas, progreso = [], [], []
    s.al_lista = listas.append
    s.al_bajada = lambda o, m, r: bajadas.append((o, m, r))
    s.al_progreso_bajada = lambda n, r, t: progreso.append((n, r, t))

    def pedir(funcion, *args):
        p = funcion(*args)
        esperar(lambda: any(x.get("pedido") == p for x in listas), 10)
        return next((x for x in listas if x.get("pedido") == p), {})
    r = pedir(s.listar_remoto, "")
    ok(r.get("ruta") == "" and any(e.get("d") for e in r.get("entradas", [])),
       f"lista 'Este equipo' del otro lado ({len(r.get('entradas', []))} lugares)")
    r = pedir(s.crear_carpeta_remota, remoto, "..\\Fotos")
    ok(os.path.isdir(os.path.join(remoto, "Fotos")) and any(e["n"] == "Fotos" and e["d"] for e in r["entradas"]),
       "crea una carpeta en el otro equipo (y no deja salirse con '..')")
    r = pedir(s.crear_carpeta_remota, remoto, "Fotos")
    ok("Ya existe" in r.get("error", ""), f"avisa si la carpeta ya existe: {r.get('error')}")
    # enviar a una carpeta elegida del otro equipo
    datos = os.urandom(3_000_000)
    origen = os.path.join(local, "informe.pdf")
    open(origen, "wb").write(datos)
    res = []
    s.al_archivo = lambda o, m: res.append((o, m))
    destino = os.path.join(remoto, "Fotos")
    s.enviar_archivos([origen, origen], destino)
    ok(esperar(lambda: len(res) == 2, 20) and all(o for o, _ in res), f"envía a la carpeta elegida: {res}")
    ok(open(os.path.join(destino, "informe.pdf"), "rb").read() == datos
       and os.path.exists(os.path.join(destino, "informe (1).pdf")),
       "llega idéntico y no pisa el que ya estaba (queda 'informe (1).pdf')")
    r = pedir(s.listar_remoto, destino)
    ok(sorted(e["n"] for e in r["entradas"]) == ["informe (1).pdf", "informe.pdf"]
       and all(e["t"] == len(datos) for e in r["entradas"]), "lista los archivos con su tamaño")
    # traer archivos del otro equipo
    grande = os.urandom(5_500_000)
    open(os.path.join(remoto, "video.mp4"), "wb").write(grande)
    s.bajar_archivos([os.path.join(remoto, "video.mp4"), os.path.join(remoto, "video.mp4")], local)
    ok(esperar(lambda: len(bajadas) == 2, 30) and all(b[0] for b in bajadas), f"recibe del otro equipo: {bajadas}")
    ok(open(os.path.join(local, "video.mp4"), "rb").read() == grande
       and hashlib.sha256(open(os.path.join(local, "video (1).mp4"), "rb").read()).digest()
       == hashlib.sha256(grande).digest(), "llega idéntico (SHA-256) y el segundo queda como 'video (1).mp4'")
    ok(progreso and progreso[-1][1] == progreso[-1][2] == len(grande), "informa el progreso de la recepción")
    bajadas.clear()
    s.bajar_archivos([os.path.join(remoto, "no-existe.txt")], local)
    ok(esperar(lambda: bajadas, 10) and not bajadas[0][0] and "no existe" in bajadas[0][1],
       f"un archivo que no existe se explica claro: {bajadas[:1]}")
    # cancelar a mitad de camino
    bajadas.clear()
    enorme = os.path.join(remoto, "enorme.bin")
    with open(enorme, "wb") as f:
        f.truncate(400 * 1024 * 1024)
    s.bajar_archivos([enorme], local)
    esperar(lambda: progreso and progreso[-1][0] == "enorme.bin", 10)
    s.cancelar_bajada()
    ok(esperar(lambda: bajadas, 5) and bajadas[0][1] == "Recepción cancelada", "se puede cancelar la recepción")
    time.sleep(0.5)
    ok(not [n for n in os.listdir(local) if n.endswith(".parte") or n.startswith("enorme")],
       "al cancelar no queda ningún archivo a medias")
    # cancelar muchas veces justo mientras llegan los trozos: nunca corta la sesión
    for _ in range(5):
        bajadas.clear()
        with open(enorme, "wb") as f:
            f.truncate(200 * 1024 * 1024)
        s.bajar_archivos([enorme], local)
        esperar(lambda: progreso and progreso[-1][0] == "enorme.bin" and progreso[-1][1] > 0, 10)
        s.cancelar_bajada()
        esperar(lambda: bajadas, 5)
    time.sleep(0.5)
    ok(s.activo, "cancelar mientras llegan datos no corta la sesión")
    os.remove(enorme)
    # cancelar un ENVÍO a mitad de camino: el otro equipo borra lo que llegó
    res.clear()
    grande_envio = os.path.join(local, "pesado.bin")
    with open(grande_envio, "wb") as f:
        f.truncate(300 * 1024 * 1024)
    prog_envio = []
    s.al_progreso = lambda n, e, t: prog_envio.append(e)
    s.enviar_archivos([grande_envio], remoto)
    esperar(lambda: prog_envio and prog_envio[-1] > 5 * 1024 * 1024, 15)
    s.cancelar_envio()
    ok(esperar(lambda: res, 15) and not res[0][0] and "cancelado" in res[0][1], f"se puede cancelar el envío: {res}")
    time.sleep(0.5)
    ok(not [n for n in os.listdir(remoto) if n.startswith("pesado")], "el envío cancelado no deja nada a medias")
    s.al_progreso = None
    os.remove(grande_envio)
    # lugares prohibidos aunque se tenga el permiso de archivos
    from puente.config import carpeta_datos
    r = pedir(s.listar_remoto, carpeta_datos())
    ok("seguridad" in r.get("error", "") and not any(e["n"] == "config.json" for e in r.get("entradas", [])),
       f"no deja ver la carpeta de datos de Puente Remoto: {r.get('error')}")
    r = pedir(s.listar_remoto, "\\\\servidor-falso\\compartida")
    ok("red" in r.get("error", ""), f"no deja abrir carpetas de red (\\\\servidor): {r.get('error')}")
    res.clear()
    s.enviar_archivos([origen], carpeta_datos())
    ok(esperar(lambda: res, 10) and not res[0][0] and "seguridad" in res[0][1]
       and not os.path.exists(os.path.join(carpeta_datos(), "informe.pdf")),
       f"no deja dejar archivos en la carpeta de datos: {res}")
    bajadas.clear()
    s.bajar_archivos([os.path.join(carpeta_datos(), "config.json")], local)
    ok(esperar(lambda: bajadas, 10) and not bajadas[0][0] and "seguridad" in bajadas[0][1],
       f"no deja llevarse la configuración ni la identidad: {bajadas[:1]}")
    ok(AR.motivo_prohibido(os.path.join(carpeta_datos(), "..", os.path.basename(carpeta_datos()), "x"))
       and not AR.motivo_prohibido(remoto), "tampoco con rutas disfrazadas (..)")
    # la sesión sigue andando después de todo eso
    antes = s.cuadros
    ok(esperar(lambda: s.cuadros > antes, 8), "la imagen sigue llegando durante y después de las transferencias")
    ok(AR.tamano_legible(2_026_291) == "1,93 MB", "tamaños como en TightVNC (1,93 MB)")
    s.al_lista = s.al_bajada = s.al_progreso_bajada = None


def prueba_automatico(huella_tls, cfg_a, srv):
    print("M) Conexión por internet automática (sólo con el ID, como AnyDesk)")
    import http.server
    from puente import servidores as S
    bueno = {"nombre": "Servidor de prueba", "host": "127.0.0.1", "puerto": 17075,
             "huella_tls": huella_tls.upper(), "clave": "secreto"}
    caido = dict(bueno, nombre="Caído", puerto=17079)
    malos = [{"host": "x y", "huella_tls": huella_tls}, {"host": "ok.com", "huella_tls": "abc"},
             {"host": "ok.com", "huella_tls": huella_tls, "puerto": 70000}, "texto"]
    lista = S.interpretar(json.dumps({"servidores": malos + [caido, bueno]}).encode())
    ok([x.puerto for x in lista] == [17079, 17075] and all(x.tls for x in lista),
       "la lista se valida (TLS y huella obligatorios; descarta lo inválido)")
    # se lee de una dirección web (como GitHub) y se guarda
    estado = {"cuerpo": json.dumps({"version": 1, "servidores": [caido, bueno]}).encode()}

    class Web(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            cuerpo = estado.get("firma") if self.path.endswith(".firma") else estado["cuerpo"]
            if cuerpo is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(cuerpo)
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Web)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{web.server_port}/servidores.json"
    try:
        ok(len(S.actualizar_lista(url) or []) == 2 and len(S.lista_guardada()) == 2,
           "lee la lista de servidores y la guarda")
        estado["cuerpo"] = b"{roto"
        ok(S.actualizar_lista(url) is None and len(S.lista_guardada()) == 2,
           "si la lista llega rota, sigue con la guardada")
        # lista FIRMADA (cuando el programa trae claves de firma)
        claves, firmar = _clave_de_firma_de_prueba()
        solo_bueno = json.dumps({"version": 5, "servidores": [bueno]}).encode()
        estado["cuerpo"], estado["firma"] = solo_bueno, None
        ok(S.actualizar_lista(url, claves=claves) is None and len(S.lista_guardada()) == 2,
           "con claves de firma, una lista SIN firma se descarta (sigue la guardada)")
        estado["firma"] = firmar(json.dumps({"version": 5, "servidores": [caido]}).encode(), 5)
        ok(S.actualizar_lista(url, claves=claves) is None and len(S.lista_guardada()) == 2,
           "una lista alterada (la firma es de otro contenido) se descarta")
        firmada = json.dumps({"version": 6, "servidores": [caido, bueno]}).encode()
        estado["cuerpo"], estado["firma"] = firmada, firmar(firmada, 6)
        ok(len(S.actualizar_lista(url, claves=claves) or []) == 2, "una lista bien firmada se acepta")
        vieja = json.dumps({"version": 4, "servidores": [bueno]}).encode()
        estado["cuerpo"], estado["firma"] = vieja, firmar(vieja, 4)
        ok(S.actualizar_lista(url, claves=claves) is None and len(S.lista_guardada()) == 2,
           "una lista firmada pero más vieja que la guardada se descarta (no se puede volver atrás)")
    finally:
        web.shutdown()
    # el equipo controlado se registra solo en los servidores (uno caído)
    for k, v in (("relay_host", ""), ("relay_tls", False), ("relay_huella_tls", "")):
        cfg_a[k] = v
    cfg_a.fijar_relay_clave("")
    cfg_a["relay_automatico"] = True
    srv.reiniciar_red()
    ok(esperar(lambda: srv.estado_relay[0] == "conectado", 10) and len(srv.relays) == 2,
       f"se registra solo, sin configurar nada ({srv.estado_relay[1]})")
    cv = nueva_cfg("visor_auto")
    ok(S.servidores(cv) == lista, "el visor usa los servidores automáticos")
    s5 = cliente.conectar(cfg_a["id"], "ClaveFija2026segura", cv, EquiposConocidos(os.path.join(TMP, "auto.json")))
    s5.iniciar()
    bucle_ack(s5)
    ok(esperar(lambda: s5.cuadros > 5, 8), f"conexión sólo con el ID por internet, aunque un servidor esté caído "
                                            f"({s5.cuadros} cuadros)")
    s5.cerrar()
    esperar(lambda: srv.sesion is None)
    try:
        cliente.conectar("999888777", "x", cv, EquiposConocidos(os.path.join(TMP, "auto.json")))
        ok(False, "ID desconectado")
    except P.ErrorProtocolo as e:
        ok("no está conectado" in str(e), "un ID que no está conectado se explica claro")
    cv["relay_automatico"] = False
    ok(S.servidores(cv) == [], "se puede desactivar la conexión por internet")
    cv["relay_host"] = "mi.servidor.com"
    cv["relay_automatico"] = True
    ok([x.host for x in S.servidores(cv)] == ["mi.servidor.com"], "un servidor propio reemplaza a los automáticos")
    cfg_a["relay_automatico"] = False
    srv.reiniciar_red()


def _ca_y_cert_localhost(carpeta):
    """Autoridad de prueba + certificado para 'localhost' (imita el certificado público de Cloudflare)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    ahora = datetime.datetime.now(datetime.timezone.utc)
    kca = ec.generate_private_key(ec.SECP256R1())
    nca = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "CA de prueba")])
    ca = (x509.CertificateBuilder().subject_name(nca).issuer_name(nca).public_key(kca.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(ahora - datetime.timedelta(days=1))
          .not_valid_after(ahora + datetime.timedelta(days=30))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                       content_commitment=False, key_encipherment=False, data_encipherment=False,
                                       key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(kca.public_key()), critical=False)
          .sign(kca, hashes.SHA256()))
    k = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
            .issuer_name(nca).public_key(k.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(ahora - datetime.timedelta(days=1)).not_valid_after(ahora + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(kca.public_key()), critical=False)
            .sign(kca, hashes.SHA256()))
    rca, rc, rk = (os.path.join(carpeta, n) for n in ("ca_cf.pem", "cf.pem", "cf_k.pem"))
    with open(rca, "wb") as f:
        f.write(ca.public_bytes(serialization.Encoding.PEM))
    with open(rc, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(rk, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    return rca, rc, rk


class _BordeCloudflare(threading.Thread):
    """Imita el borde de Cloudflare: recibe TLS con un certificado 'público' y pasa
    los bytes tal cual al WebSocket local del servidor (como hace cloudflared)."""

    def __init__(self, puerto, destino, cert, clave):
        super().__init__(daemon=True)
        import ssl
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, clave)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", puerto))
        self.sock.listen(16)
        self.destino = destino
        self.activo = True

    def run(self):
        while self.activo:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._atender, args=(c,), daemon=True).start()

    def _atender(self, c):
        try:
            from puente.red import SocketTLS
            t = SocketTLS(self.ctx.wrap_socket(c, server_side=True))   # se usa desde dos hilos
            t.settimeout(None)
            d = socket.create_connection(self.destino)
        except OSError:
            c.close()
            return

        def pasar(a, b):
            try:
                while True:
                    x = a.recv(65536)
                    if not x:
                        break
                    b.sendall(x)
            except OSError:
                pass
            for z in (a, b):
                try:
                    z.close()
                except OSError:
                    pass
        threading.Thread(target=pasar, args=(t, d), daemon=True).start()
        pasar(d, t)

    def cerrar(self):
        self.activo = False
        self.sock.close()


def _estres_bidireccional(url, total=16 * 1024 * 1024):
    """Los dos lados mandan y reciben a la vez desde hilos distintos (como la imagen
    y las confirmaciones), con recv cortados por tiempo. Antes esto podía romper TLS."""
    import hashlib
    import secrets
    from puente import red
    from puente.servidores import desde_url
    srv = desde_url(url)
    ident = Identidad(tempfile.mkdtemp(dir=TMP))
    cfg = {"id": "8" + "".join(secrets.choice("0123456789") for _ in range(8))}
    datos_a, datos_b = secrets.token_bytes(total), secrets.token_bytes(total)
    resultado = {}
    listo = threading.Event()

    def mover(sock, enviar, clave):
        h, n = hashlib.sha256(), 0
        sock.settimeout(0.3)

        paso = 100000 if clave == "visor" else 3000000      # también mensajes grandes (más de 2 MB)

        def mandar():
            for i in range(0, len(enviar), paso):
                sock.sendall(enviar[i:i + paso])
        t = threading.Thread(target=mandar, daemon=True)
        t.start()
        fin = time.monotonic() + 60
        while n < total and time.monotonic() < fin:
            try:
                trozo = sock.recv(65536)
            except socket.timeout:
                continue
            if not trozo:
                break
            h.update(trozo)
            n += len(trozo)
        t.join(60)
        resultado[clave] = (n, h.hexdigest())

    def al_conectar(sock, origen):
        mover(sock, datos_b, "anfitrion")
        listo.set()
        time.sleep(0.5)
        sock.close()

    estados = []
    anf = red.ClienteRelay(srv, cfg, ident, al_conectar, lambda e, d: estados.append(e))
    anf.start()
    try:
        if not esperar(lambda: "conectado" in estados, 10):
            return False
        sock = red.conectar_por_relay([srv], cfg["id"])
        mover(sock, datos_a, "visor")
        listo.wait(60)
        sock.close()
    finally:
        anf.detener()
    esperado_a = (total, hashlib.sha256(datos_a).hexdigest())
    esperado_b = (total, hashlib.sha256(datos_b).hexdigest())
    return resultado.get("anfitrion") == esperado_a and resultado.get("visor") == esperado_b


def prueba_limites_relay():
    print("O) Límites contra el abuso del servidor público")
    import secrets
    from puente import red
    from puente.servidores import ServidorRelay
    ids = os.path.join(TMP, "ids_lim.json")
    proc = subprocess.Popen([sys.executable, RELAY, "--puerto", "17090", "--host", "127.0.0.1", "--archivo-ids", ids,
                             "--max-ids-nuevos-por-ip", "2", "--max-tuneles-por-id", "1", "--max-tunel-mb", "1"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    srv = ServidorRelay("127.0.0.1", 17090, False, "", "", "límites")
    clientes = []
    try:
        time.sleep(1.2)

        def equipo(al_conectar=lambda s, o: s.close()):
            est = []
            cfg = {"id": "7" + "".join(secrets.choice("0123456789") for _ in range(8))}
            c = red.ClienteRelay(srv, cfg, Identidad(tempfile.mkdtemp(dir=TMP)), al_conectar,
                                 lambda e, d: est.append((e, d)))
            c.start()
            clientes.append(c)
            return c, cfg, est
        recibido = {"n": 0}

        def retener(sock, origen):
            sock.settimeout(10)
            try:
                while True:
                    x = sock.recv(65536)
                    if not x:
                        break
                    recibido["n"] += len(x)
            except OSError:
                pass
            sock.close()
        a, cfg_a, est_a = equipo(retener)
        b, cfg_b, est_b = equipo()
        ok(esperar(lambda: any(e == "conectado" for e, _ in est_a) and any(e == "conectado" for e, _ in est_b), 10),
           "dos equipos nuevos desde la misma IP se registran")
        c, cfg_c, est_c = equipo()
        ok(esperar(lambda: any("Demasiados equipos nuevos" in str(d) for _, d in est_c), 10),
           f"el tercero se rechaza (tope de equipos nuevos por IP): {est_c[-1:] }")
        s1 = red.conectar_por_relay([srv], cfg_a["id"])
        try:
            red.conectar_por_relay([srv], cfg_a["id"])
            ok(False, "segunda conexión simultánea")
        except P.ErrorProtocolo as e:
            ok("demasiadas conexiones" in str(e), f"tope de conexiones simultáneas a un equipo: {e}")
        s1.settimeout(5)
        cortado = False
        try:
            for _ in range(60):
                s1.sendall(b"x" * 65536)
                time.sleep(0.05)
        except OSError:
            cortado = True
        ok(esperar(lambda: cortado or recibido["n"] < 4 * 1048576, 1) and recibido["n"] < 3 * 1048576,
           f"una conexión que pasa el tope de tráfico se corta ({recibido['n'] // 1024} KB pasados de 3840)")
        s1.close()
    finally:
        for c in clientes:
            c.detener()
        proc.terminate()
        proc.communicate(timeout=5)


def prueba_cloudflare(cfg_a, srv):
    print("N) Servidor detrás de Cloudflare Tunnel (wss://, sin abrir puertos en el módem)")
    import ssl
    from puente import servidores as S
    rca, rc, rk = _ca_y_cert_localhost(TMP)
    ids = os.path.join(TMP, "ids_cf.json")
    proc = subprocess.Popen([sys.executable, RELAY, "--puerto", "17088", "--host", "127.0.0.1", "--clave", "secreto",
                             "--puerto-ws", "17086", "--archivo-ids", ids],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    borde = _BordeCloudflare(17087, ("127.0.0.1", 17086), rc, rk)
    borde.start()
    original = ssl.create_default_context
    ssl.create_default_context = lambda *a, **k: original(cafile=rca)   # "confiar" en la CA de prueba
    url = "wss://localhost:17087/puente"
    try:
        time.sleep(1.2)
        lista = S.interpretar(json.dumps({"servidores": [
            {"nombre": "Cloudflare", "url": "wss://remoto.ejemplo.com.ar/puente", "clave": "k"},
            {"url": "ws://sin.cifrar.com/puente"}, {"url": "wss://ok.com/ruta con espacio"},
            {"url": "wss://a..b/puente"}, {"url": "https://no.es.ws/puente"}]}).encode())
        ok(len(lista) == 1 and lista[0].transporte == "ws" and lista[0].puerto == 443 and lista[0].ruta == "/puente",
           "la lista acepta servidores wss:// y descarta los inseguros o mal escritos")
        from puente.red import SocketWS
        a1, b1 = socket.socketpair()
        trama = bytes([0x82, 5]) + b"hola\n"
        w = SocketWS(b1, sobrante=trama + trama[:3])      # saludo pegado a la respuesta del servidor
        w.settimeout(1)
        a1.sendall(trama[3:])
        ok(w.recv(100) == b"hola\n" and w.recv(100) == b"hola\n",
           "lee el saludo aunque llegue pegado a la respuesta del WebSocket")
        a1.close()
        w.close()
        cfg_a["relay_automatico"] = True
        cfg_a["relay_host"] = url
        cfg_a.fijar_relay_clave("")
        srv.reiniciar_red()
        ok(esperar(lambda: srv.estado_relay[0] == "conectado", 10),
           f"el equipo se registra a través de Cloudflare ({srv.estado_relay})")
        cv = nueva_cfg("visor_cf", relay_host=url)
        cv.fijar_relay_clave("")                  # la entrada por Cloudflare es pública: no hace falta clave
        conocidos = EquiposConocidos(os.path.join(TMP, "cf.json"))
        try:
            cliente.conectar(cfg_a["id"], "mala-cla9", cv, conocidos)
            ok(False, "contraseña mala por Cloudflare")
        except P.ErrorProtocolo as e:
            ok("Contraseña incorrecta" in str(e), f"el aviso de contraseña incorrecta llega entero por el túnel: {e}")
        esperar(lambda: srv.sesion is None)
        s = cliente.conectar(cfg_a["id"], "ClaveFija2026segura", cv, conocidos)
        s.iniciar()
        bucle_ack(s)
        ok(esperar(lambda: s.cuadros > 10, 10), f"sesión sólo con el ID a través de Cloudflare ({s.cuadros} cuadros, "
                                                f"{s.canal.bytes_rx // 1024} KB)")
        s.cerrar()
        ok(esperar(lambda: srv.sesion is None, 8), "la sesión se cierra en orden también por el túnel")
        ok(_estres_bidireccional(url), "16 MB en cada sentido al mismo tiempo por el túnel TLS, sin cortes")
        directo = nueva_cfg("visor_cf_directo", relay_host="127.0.0.1", relay_puerto=17088, relay_tls=False)
        try:
            cliente.conectar(cfg_a["id"], "x", directo, conocidos)
            ok(False, "entrada directa sin clave")
        except P.ErrorProtocolo as e:
            ok("Clave del servidor" in str(e), "la entrada directa (red local) sigue pidiendo la clave secreta")
        # errores claros
        malo = nueva_cfg("visor_cf_malo", relay_host="wss://localhost:17087/otra")
        malo.fijar_relay_clave("secreto")
        try:
            cliente.conectar(cfg_a["id"], "x", malo, conocidos)
            ok(False, "ruta equivocada")
        except P.ErrorProtocolo as e:
            ok("404" in str(e) or "no está disponible" in str(e), f"dirección equivocada: {e}")
        ssl.create_default_context = original
        try:
            cliente.conectar(cfg_a["id"], "x", cv, conocidos)
            ok(False, "certificado no confiable")
        except P.ErrorProtocolo as e:
            ok("conexión segura" in str(e), "rechaza un servidor con certificado no válido (posible suplantación)")
    finally:
        ssl.create_default_context = original
        cfg_a["relay_host"] = ""
        cfg_a["relay_automatico"] = False
        srv.reiniciar_red()
        borde.cerrar()
        proc.terminate()
        salida = proc.communicate(timeout=5)[0].decode(errors="replace")
        print("     relay:", " | ".join(salida.strip().splitlines()[-2:]))


def prueba_version_24(srv):
    cfg_a = srv.cfg
    print("J) Errores de conexión claros, copias duplicadas y tareas de administrador")
    import struct
    import xml.etree.ElementTree as ET

    from puente import plataforma
    conocidos = EquiposConocidos(os.path.join(TMP, "conocidos_j.json"))
    cfg_v = nueva_cfg("visor_j")

    # 1) el otro lado corta de golpe (WinError 10054 en Windows) -> mensaje claro
    srv_rst = socket.socket()
    srv_rst.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv_rst.bind(("127.0.0.1", 17095))
    srv_rst.listen(2)

    def cortar():
        c, _ = srv_rst.accept()
        c.recv(100)
        c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        c.close()                                  # RST
    threading.Thread(target=cortar, daemon=True).start()
    try:
        cliente.conectar("127.0.0.1:17095", "abcd-efgh", cfg_v, conocidos)
        ok(False, "corte de golpe")
    except P.ErrorProtocolo as e:
        ok("cortó la conexión de golpe" in str(e) and "Avast" in str(e), "corte de golpe explicado en castellano")
    srv_rst.close()

    # 2) puerto cerrado -> mensaje claro
    try:
        cliente.conectar("127.0.0.1:17096", "abcd-efgh", cfg_v, conocidos)
        ok(False, "puerto cerrado")
    except P.ErrorProtocolo as e:
        ok("no está aceptando conexiones" in str(e), "puerto cerrado explicado")

    # 3) equipo encontrado en la red pero sin poder recibir conexiones
    original = cliente.buscar_equipos
    cliente.buscar_equipos = lambda espera: [{"id": "111222333", "nombre": "PC", "puerto": 7070,
                                              "ip": "127.0.0.1", "escucha": False}]
    try:
        cliente.conectar("111 222 333", "abcd-efgh", cfg_v, conocidos)
        ok(False, "equipo sin escucha")
    except P.ErrorProtocolo as e:
        ok("no puede recibir conexiones" in str(e), "equipo que no escucha: avisa en vez de conectarse a otro programa")
    finally:
        cliente.buscar_equipos = original
    cfg_a["escucha_lan"] = True
    srv.reiniciar_red()
    esperar(lambda: srv.escucha is not None)
    eqs = buscar_equipos(0.8, destinos=["127.0.0.1"])
    propio = [e for e in eqs if e["id"] == cfg_a["id"]]
    ok(propio and propio[0].get("escucha") is True, "la búsqueda informa si el equipo recibe conexiones")
    time.sleep(0.4)                                # (la búsqueda limita las preguntas seguidas)
    sock_ip, _ = cliente.abrir_conexion("127.0.0.1", cfg_v)
    ok(sock_ip.getpeername()[1] == srv.puerto_lan, "conexión por IP sin puerto: averigua en qué puerto escucha")
    sock_ip.close()

    # 3b) corte brusco: el visor SIEMPRE lo toma como corte de red (para reconectar solo),
    #     aunque lo note primero el hilo que envía las confirmaciones
    bien = 0
    for _ in range(6):
        try:
            sv = cliente.conectar(f"127.0.0.1:{srv.puerto_lan}", srv.password, cfg_v, conocidos)
        except P.ErrorProtocolo:
            continue
        sv.iniciar()
        esperar(lambda: sv.cuadros > 0 and srv.sesion is not None, 5)
        if srv.sesion:
            srv.sesion.canal.cerrar()
        esperar(lambda: not sv.activo, 8)
        bien += 1 if sv.corte_de_red else 0
        esperar(lambda: srv.sesion is None, 5)
    ok(bien == 6, f"corte brusco reconocido como corte de red ({bien}/6)")

    # 4) rechazo con cierre ordenado: el visor recibe el motivo aunque haya mandado datos de más
    a, b = socket.socketpair()
    ca = P.Canal(a)
    b.settimeout(5)
    try:
        b.send(b"x" * 60000)                       # datos sin leer del otro lado
    except OSError:
        pass
    hilo = threading.Thread(target=ca.cerrar_suave, args=(1.0,), daemon=True)
    hilo.start()
    recibido = b""
    b.settimeout(3)
    try:
        while True:
            t = b.recv(65536)
            if not t:
                break
            recibido += t
        limpio = True
    except OSError:
        limpio = False
    hilo.join(3)
    b.close()
    ok(limpio and not hilo.is_alive(), "cierre ordenado sin corte de golpe")

    # 5) tareas programadas: XML válido aun con caracteres raros en la ruta
    xml = plataforma._xml_tarea(r"C:\Users\Fede & Co\venv\pythonw.exe", '"C:\\a<b>\\p.py" --desde-tarea',
                                r"C:\Users\Fede & Co", "PC\\Fede", True, False)
    try:
        raiz = ET.fromstring(xml.split("?>", 1)[1])
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        nivel = raiz.find(".//t:RunLevel", ns).text
        comando = raiz.find(".//t:Command", ns).text
        habil = raiz.find("./t:Settings/t:Enabled", ns).text
        ok(nivel == "HighestAvailable" and "Fede & Co" in comando and habil == "false"
           and raiz.find(".//t:LogonTrigger", ns) is not None, "tarea de administrador bien armada")
    except Exception as e:
        ok(False, f"XML de tarea: {e}")
    if not plataforma.ES_WINDOWS:
        ok(not plataforma.abrir_como_administrador(False) and not plataforma.instalar_tareas(),
           "fuera de Windows no intenta elevar")
    elif plataforma.es_administrador():
        # en Windows (como administrador) se crean de verdad, se prueban y se borran
        try:
            creadas = plataforma.instalar_tareas(inicio=False)
            ok(creadas and plataforma.tarea_existe(plataforma.TAREA)
               and plataforma.tarea_existe(plataforma.TAREA_SEGUNDO_PLANO)
               and not plataforma.inicio_con_windows(), "tareas de administrador creadas")
            plataforma.fijar_inicio_con_windows(True)
            ok(plataforma.inicio_con_windows(), "«Iniciar con Windows» activa la tarea")
            plataforma.fijar_inicio_con_windows(False)
            ok(not plataforma.inicio_con_windows(), "«Iniciar con Windows» la desactiva")
        finally:
            plataforma.quitar_tareas()
        ok(not plataforma.tarea_existe(plataforma.TAREA), "tareas borradas al desinstalar")
    ok(all(g.startswith("--") for g in plataforma.GUARDAS_ELEVACION) and "--desde-tarea" in plataforma.GUARDAS_ELEVACION,
       "guarda contra bucles de reinicio")

    # 6) copias del programa registradas (para ofrecer cerrar la que ocupa el puerto)
    datos_antes = os.environ.get("PUENTE_DATOS")
    os.environ["PUENTE_DATOS"] = os.path.join(TMP, "datos_j")
    try:
        ruta = plataforma.registrar_instancia()
        hijo = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        open(os.path.join(plataforma.carpeta_instancias(), f"{hijo.pid}.pid"), "w").close()
        ok(plataforma.es_otra_instancia(hijo.pid) and not plataforma.es_otra_instancia(os.getpid())
           and not plataforma.es_otra_instancia(1), "reconoce otra copia de Puente Remoto por su PID")
        ok(plataforma.cerrar_proceso(hijo.pid) and hijo.wait(5) is not None, "cierra la otra copia")
        os.remove(ruta)
    finally:
        os.environ["PUENTE_DATOS"] = datos_antes


def prueba_version_26():
    print("K) Fluidez sostenida: control de flujo, errores y pantalla protegida")
    import types
    from puente import anfitrion as AN
    from puente import pantalla as PA

    # 1) uso real (ratos usando y ratos mirando) durante 10 minutos simulados:
    #    la calidad y los cuadros por segundo no se degradan con el tiempo
    reloj = [1000.0]
    original_time = PA.time
    PA.time = types.SimpleNamespace(monotonic=lambda: reloj[0])
    try:
        a = PA.Adaptador()
        peor_fps, peor_q = 99, 99
        for seg in range(600):
            usando = (seg // 20) % 2 == 0
            n = a.fps if usando else 1
            for _ in range(n):
                a.enviado(60000 if usando else 3000)
                reloj[0] += 0.015
                a.confirmados(1)
                reloj[0] += 1 / n - 0.015
            if usando and seg > 60:
                peor_fps, peor_q = min(peor_fps, a.fps), min(peor_q, a.calidad)
        ok(peor_fps == 30 and peor_q >= 70, f"10 minutos de uso: no se degrada (mínimo {peor_fps} fps, calidad {peor_q})")
        # red saturada (1 MB/s): la calidad baja para mantener la fluidez, sin formar cola
        a = PA.Adaptador()
        capacidad, fin_enlace, pendientes, proximo = 1024 * 1024, reloj[0], [], reloj[0]
        fps_logrados = []
        for paso in range(int(30 / 0.002)):
            reloj[0] += 0.002
            while pendientes and pendientes[0] <= reloj[0]:
                pendientes.pop(0)
                a.confirmados(1)
            if reloj[0] >= proximo:
                if a.esperar_turno(0):
                    tam = 1500 * a.calidad
                    a.enviado(tam)
                    fin_enlace = max(fin_enlace, reloj[0]) + tam / capacidad
                    pendientes.append(fin_enlace + 0.005)
                    fps_logrados.append(reloj[0])
                    proximo = reloj[0] + 1 / a.fps
        ultimos = [t for t in fps_logrados if t > reloj[0] - 5]
        ok(a.calidad <= 50 and len(ultimos) / 5 >= 12 and (a.rtt - a.rtt_min) < 0.15,
           f"red saturada: baja la calidad y mantiene la fluidez (calidad {a.calidad}, "
           f"{len(ultimos) / 5:.0f} fps, cola {1000 * (a.rtt - a.rtt_min):.0f} ms)")
    finally:
        PA.time = original_time
    # 2) control de flujo: con 3 en camino espera, y una confirmación lo libera
    a = PA.Adaptador()
    for _ in range(3):
        a.enviado(1000)
    ok(not a.esperar_turno(0.05), "con 3 imágenes en camino no manda más")
    a.confirmados(1)
    ok(a.esperar_turno(0.05), "al confirmarse una, sigue")
    a.cerrar()
    ok(not a.esperar_turno(0.05), "al cerrar la sesión no queda esperando")

    # 3) un error preparando la imagen no corta la transmisión; la pantalla protegida tampoco
    estado = {"fallar_captura": False, "errores": 0}

    class CapturaRara(CapturaFalsa):
        def capturar(self, indice):
            if estado["fallar_captura"]:
                raise OSError("pantalla protegida")
            return super().capturar(indice)

    class CodificadorRaro(AN.Codificador):
        def codificar(self, img, calidad):
            if estado["errores"] < 2:
                estado["errores"] += 1
                raise RuntimeError("falla de prueba")
            return super().codificar(img, calidad)

    original_cod = AN.Codificador
    AN.Codificador = CodificadorRaro
    cfg = nueva_cfg("k26", puerto=17500)
    srv = Servicio(cfg, Identidad(cfg.carpeta), UIFalsa(), fabrica_captura=CapturaRara, entrada=EntradaNula())
    srv.iniciar()
    try:
        cv = nueva_cfg("k26v")
        s = cliente.conectar("127.0.0.1:17500", srv.password, cv, EquiposConocidos(os.path.join(TMP, "k26c.json")))
        s.iniciar()
        bucle_ack(s)
        ok(esperar(lambda: s.cuadros > 10, 8) and estado["errores"] == 2,
           "tras un error preparando la imagen, la transmisión sigue")
        ok(esperar(lambda: s.estad_remota.get("rtt_ms") is not None, 5),
           f"el visor recibe el diagnóstico del otro equipo: {s.estad_remota}")
        estado["fallar_captura"] = True
        ok(esperar(lambda: s.estad_remota.get("captura_ok") is False, 5), "avisa que la pantalla está protegida")
        s.canal.sock.settimeout(4)            # sin señales de vida, esto cortaría la sesión
        time.sleep(6)
        ok(s.activo, "con la pantalla protegida la conexión sigue viva (señales de vida)")
        estado["fallar_captura"] = False
        c0 = s.cuadros
        ok(esperar(lambda: s.cuadros > c0 + 5 and s.estad_remota.get("captura_ok") is True, 8),
           "al desbloquearse la pantalla, la imagen vuelve sola")
        s.cerrar()
    finally:
        AN.Codificador = original_cod
        srv.detener()


def prueba_renovacion():
    print("L) La contraseña temporal se cambia sola (la fija no)")
    import datetime
    cfg = nueva_cfg("renov", puerto=17520, desatendido_activo=True)
    cfg.fijar_desatendido("Fija-de-prueba-2026")
    srv = Servicio(cfg, Identidad(cfg.carpeta), UIFalsa(), fabrica_captura=CapturaFalsa, entrada=EntradaNula())
    fija_antes, pw = cfg.clave_desatendido(), srv.password
    m = datetime.datetime.fromtimestamp(srv.proxima_renovacion())
    ok(cfg["renovar_password_cada"] == "diaria" and (m.hour, m.minute) == (0, 0)
       and m.date() == datetime.date.today() + datetime.timedelta(days=1), f"por defecto: todos los días a las 00:00 ({m})")
    ok(not srv.revisar_renovacion(), "antes de la hora no cambia")
    ok(srv.revisar_renovacion(srv.proxima_renovacion() + 1) and srv.password != pw,
       "a las 00:00 cambia la contraseña temporal")
    ok(cfg.clave_desatendido() == fija_antes, "la contraseña fija del acceso desatendido no cambia")
    # con una sesión en curso espera a que termine (no la corta)
    pw = srv.password

    class SesionActiva:
        activo = True
    srv.sesion = SesionActiva()
    ok(not srv.revisar_renovacion(srv.proxima_renovacion() + 1) and srv.password == pw and srv.renovacion_pendiente,
       "con una sesión en curso, espera a que termine")
    srv.sesion = None
    srv.preparar_reconexion("123456789", "visor", {"control": True}, token=os.urandom(32))
    ok(not srv.revisar_renovacion(srv.proxima_renovacion() + 1), "si la sesión se cortó y puede volver, también espera")
    srv.reconexion = None
    ok(srv.revisar_renovacion(srv.proxima_renovacion() + 1) and srv.password != pw and not srv.renovacion_pendiente,
       "terminada la sesión, cambia")
    cfg["renovar_password_cada"] = "6h"
    ok(abs(srv.proxima_renovacion() - (time.time() + 6 * 3600)) < 5, "opción cada 6 horas")
    cfg["renovar_password_cada"] = "nunca"
    ok(srv.proxima_renovacion() is None and not srv.revisar_renovacion(time.time() + 10 ** 7), "opción nunca")
    eventos = {e["evento"] for e in registro.leer_auditoria(1000)}
    ok("contrasena_temporal_renovada" in eventos, "el cambio queda en el historial de auditoría")


def prueba_pantalla_sin_numpy():
    """En algunas PCs numpy no carga (DLL que no inicializa): el método sin
    numpy tiene que encontrar exactamente los mismos cambios."""
    import random
    from puente import pantalla as PA
    if PA.np is None:
        ok(True, "pantalla sin numpy (PUENTE_SIN_NUMPY): toda la prueba corre con el método alternativo")
        return
    real = PA.np
    azar = random.Random(7)
    iguales = True
    try:
        for _ in range(120):
            w, h = azar.choice([(1920, 1080), (1366, 768), (100, 70), (64, 64), (130, 1)])
            a = Image.new("RGB", (w, h), (10, 20, 30))
            b = a.copy()
            px = b.load()
            for _ in range(azar.randint(0, 40)):
                x, y = azar.randrange(w), azar.randrange(h)
                r, g, bb = px[x, y]
                px[x, y] = (r, g, bb + 1) if azar.random() < .5 else (r + 1, g, bb)
            PA.np = real
            r1 = PA._rectangulos_cambiados(PA._como_enteros(b), PA._como_enteros(a))
            PA.np = None
            r2 = PA._rectangulos_cambiados(PA._como_enteros(b), PA._como_enteros(a))
            iguales = iguales and r1 == r2
        ok(iguales, "sin numpy detecta los mismos cambios de pantalla (hasta 1 de diferencia en un color)")
        cod, esc = PA.Codificador(), PA.Escalador()
        a = Image.new("RGB", (1000, 700), (0, 0, 0))
        b = a.copy()
        b.paste((255, 0, 0), (300, 200, 310, 210))
        ok(len(cod.codificar(a, 70)[0]) > 0 and cod.codificar(a, 70) == ([], False)
           and [r[:4] for r in cod.codificar(b, 70)[0]] == [(256, 192, 64, 64)],
           "sin numpy el codificador manda sólo el mosaico que cambió")
        esc.escalar(a, 500, 350)
        ok(esc.escalar(b, 500, 350).getpixel((152, 102))[0] > 100, "sin numpy el escalado parcial sigue andando")
    finally:
        PA.np = real


def prueba_endurecimiento():
    """Arreglos de la auditoría de la 2.9.0."""
    import io
    import struct as st
    from puente import actualizacion as ACT
    from puente import pantalla as PA
    # 1) antes de probar la contraseña sólo se aceptan mensajes chicos
    a, b = socket.socketpair()
    ca, cb = P.Canal(a), P.Canal(b)
    k1, k2 = os.urandom(32), os.urandom(32)
    ca.activar_cifrado(k1, k2)
    cb.activar_cifrado(k2, k1)
    threading.Thread(target=lambda: ca.enviar(P.T_AUTH, b"x" * 200_000), daemon=True).start()
    try:
        cb.recibir_json(P.T_AUTH, P.MAX_SALUDO)
        ok(False, "un mensaje gigante antes de la contraseña debería rechazarse")
    except P.ErrorProtocolo:
        ok(True, "antes de probar la contraseña no se aceptan mensajes gigantes (64 KB como máximo)")
    a.close()
    b.close()
    # 2) una imagen con cabecera falsa se rechaza antes de descomprimirla
    buf = io.BytesIO()
    Image.new("RGB", (4000, 4000)).save(buf, "JPEG", quality=10)
    jpg = buf.getvalue()
    cuadro = st.pack("!HHHHBH", 64, 64, 0xFFFF, 0xFFFF, 1, 1) + st.pack("!HHHHI", 0, 0, 16, 16, len(jpg)) + jpg
    t0 = time.monotonic()
    try:
        PA.Decodificador().preparar(cuadro)
        ok(False, "una imagen con tamaño falso debería rechazarse")
    except ValueError:
        ok(time.monotonic() - t0 < 0.5, "una imagen con tamaño falso se rechaza sin descomprimirla")
    # 3) sin firma comprobable, una versión nueva NO se instala sola
    ok(not ACT.firma_comprobable({"url_firma": "https://x/y.firma"}) if not ACT.claves_de_firma() else True,
       "sin claves de firma en el programa, ninguna versión se instala sola")
    ok(not ACT.firma_comprobable({"url_firma": None}), "una versión sin firma nunca se instala sola")


def prueba_teclado():
    """Lo que manda el visor según lo que informa Windows (visto en un Windows real)."""
    from puente.ui.visor import Teclado
    enviadas, igualadas = [], []
    t = Teclado(lambda vk, a: enviadas.append((vk, a)), lambda: {"mayus": True, "num": False, "despl": False},
                igualadas.append)
    # Windows: apretar Shift derecho dice "Shift_R", soltarlo dice "Shift_L"
    t.evento(True, "Shift_R", 16, windows=True)
    t.evento(False, "Shift_L", 16, windows=True)
    ok(enviadas == [(0xA1, True), (0xA1, False)] and not t.abajo,
       f"Shift derecho: se suelta el mismo que se apretó ({enviadas})")
    enviadas.clear()
    t.evento(True, "Shift_L", 16, windows=True)
    t.evento(True, "A", 65, windows=True)
    t.evento(False, "A", 65, windows=True)
    t.evento(False, "Shift_L", 16, windows=True)
    ok(enviadas == [(0x10, True), (0x41, True), (0x41, False), (0x10, False)], "Shift + A normal")
    enviadas.clear()
    t.evento(True, "Control_R", 17, windows=True)
    t.evento(False, "Control_L", 17, windows=True)
    ok(enviadas == [(0xA3, True), (0xA3, False)], "Ctrl derecho también")
    enviadas.clear()
    t.evento(True, "Caps_Lock", 20, windows=True)
    t.evento(False, "Caps_Lock", 20, windows=True)
    t.evento(True, "Num_Lock", 144, windows=True)
    ok(not enviadas and len(igualadas) == 3 and igualadas[0]["mayus"] is True,
       "Bloq Mayús y Bloq Num no se mandan como teclas: se igualan las luces")
    t.evento(True, "??", 255, windows=True)
    t.evento(False, "??", 255, windows=True)
    ok(not enviadas, "la tecla Fn (sin código) no se manda")
    t.evento(True, "Shift_R", 16, windows=True)
    t.soltar_todo()
    ok(enviadas == [(0xA1, True), (0xA1, False)] and not t.abajo, "al perder el foco se suelta todo")
    # con un equipo viejo (no entiende igualar) Bloq Mayús se manda como antes
    viejo = []
    tv = Teclado(lambda vk, a: viejo.append((vk, a)), lambda: {"mayus": True}, None)
    tv.evento(True, "Caps_Lock", 20, windows=True)
    tv.evento(False, "Caps_Lock", 20, windows=True)
    ok(viejo == [(0x14, True), (0x14, False)], "con un equipo viejo Bloq Mayús se manda como tecla")


def main():
    registro.configurar(TMP, "prueba")
    print("A) Unidades")
    prueba_pantalla_sin_numpy()
    prueba_endurecimiento()
    prueba_teclado()
    ok(P.es_password_temporal("abcd-ef23") and P.es_password_temporal("ABCD EF23"), "formato temporal")
    ok(not P.es_password_temporal("MiClave2026!"), "clave fija no es temporal")
    ok(P.problemas_clave_fija("corta1") and not P.problemas_clave_fija("ClaveSegura2026"), "reglas de clave fija")
    for i in range(5):
        registro.auditar("prueba", n=i)
    ok(registro.verificar_auditoria()[0], "auditoría íntegra")
    ruta_aud = os.path.join(registro.carpeta_registros(), "auditoria.log")
    lineas = open(ruta_aud, encoding="utf-8").readlines()
    alterada = lineas[:]
    alterada[2] = alterada[2].replace('"n": 2', '"n": 9')
    copia = os.path.join(TMP, "aud_alterada.log")
    open(copia, "w", encoding="utf-8").writelines(alterada)
    ok(not registro.verificar_auditoria(copia)[0], "detecta auditoría modificada")
    open(copia, "w", encoding="utf-8").writelines(lineas[:2] + lineas[3:])
    ok(not registro.verificar_auditoria(copia)[0], "detecta línea borrada")
    import struct
    k1, k2 = os.urandom(32), os.urandom(32)
    a, b = socket.socketpair()
    ca, cb = P.Canal(a), P.Canal(b)
    ca.activar_cifrado(k1, k2)
    ca.enviar(P.T_PORTAPAPELES, b"dato secreto")
    cifrado = cb.recibir_crudo()
    ok(b"dato secreto" not in cifrado, "los datos viajan cifrados")

    def entregar(paquetes):
        x, y = socket.socketpair()
        rx = P.Canal(x)
        rx.activar_cifrado(k2, k1)
        for p in paquetes:
            y.sendall(struct.pack("!I", len(p)) + p)
        resultados = []
        for _ in paquetes:
            try:
                resultados.append(rx.recibir())
            except P.ErrorProtocolo:
                resultados.append("error")
                break
        return resultados
    ok(entregar([cifrado])[0] == (P.T_PORTAPAPELES, b"dato secreto"), "mensaje íntegro se acepta")
    alterado = bytearray(cifrado)
    alterado[5] ^= 1
    ok(entregar([bytes(alterado)]) == ["error"], "un bit alterado corta la conexión")
    ok(entregar([cifrado, cifrado])[1] == "error", "mensaje repetido (replay) se rechaza")
    pol_ruta = os.path.join(TMP, "politica.json")
    json.dump({"permitir_desatendido": False, "relay_host": "relay.empresa.com",
               "organizacion": "ACME", "inactividad_min": "x"}, open(pol_ruta, "w"))
    cfg_p = nueva_cfg("politica", Politica(pol_ruta), desatendido_activo=True)
    ok(cfg_p["relay_host"] == "relay.empresa.com" and cfg_p.bloqueado("relay_host"), "política fija servidor")
    ok(cfg_p["desatendido_activo"] is False and cfg_p.bloqueado("desatendido_activo"), "política prohíbe desatendido")
    ok(cfg_p["inactividad_min"] == 0, "política ignora valores con tipo inválido")
    cfg_p.fijar_relay_clave("secreta")
    cfg_p.guardar()
    crudo = open(cfg_p.ruta, encoding="utf-8").read()
    ok("secreta" not in crudo, "clave del servidor no queda en texto plano en config.json")

    print("B) Sesión directa")
    entrada, ui = EntradaNula(), UIFalsa()
    cfg_a = nueva_cfg("anfitrion", puerto=17070)
    ident_a = Identidad(cfg_a.carpeta)
    srv = Servicio(cfg_a, ident_a, ui, fabrica_captura=CapturaFalsa, entrada=entrada)
    srv.iniciar()
    cfg_v = nueva_cfg("visor")
    conocidos = EquiposConocidos(cfg_v.carpeta)
    ok(srv.escucha is not None, f"escucha LAN: {srv.estado_lan}")

    def con(pw, destino="127.0.0.1:17070", **kw):
        return cliente.conectar(destino, pw, cfg_v, conocidos, **kw)

    try:
        con("mala-cla9")
        ok(False, "contraseña mala debería fallar")
    except P.ErrorProtocolo as e:
        ok("Contraseña incorrecta" in str(e), f"contraseña incorrecta: {e}")
    ok(not conocidos.datos, "no se guarda la huella si la autenticación falla")

    ui.consentir = False
    try:
        con(srv.password)
        ok(False, "rechazo")
    except P.ErrorProtocolo as e:
        ok("rechazó" in str(e), f"rechazo del usuario: {e}")
    ui.consentir = True

    ui.permisos = {"control": True, "portapapeles": True, "archivos": True}
    pw_antes = srv.password
    s = con(pw_antes.upper().replace("-", " "))       # mayúsculas y espacios se toleran
    ok(s.huella == ident_a.huella, f"huella verificada {s.huella}")
    ok(s.info["estado_identidad"] == "nuevo" and cfg_a["id"] in conocidos.datos, "equipo recordado (TOFU)")
    s.iniciar()
    bucle_ack(s)
    s.fijar_params(monitor=2, max_w=1280, max_h=720, calidad=0, fps=24)
    ok(esperar(lambda: s.cuadros > 15, 8), f"recibe imagen ({s.cuadros} cuadros)")
    with s.lock_imagen:
        arr = np.asarray(s.decod.imagen)
    ok(arr.shape[:2] == (720, 1280), f"escalado a {arr.shape[1]}x{arr.shape[0]}")
    ok(((arr[:, :, 0] > 170) & (arr[:, :, 1] < 100)).sum() > 1000, "contenido correcto")
    s.mover(0, 0)
    s.mover(65535, 65535)
    s.boton(1, True, 32768, 32768)
    s.boton(1, False, 32768, 32768)
    s.tecla(0x41, True)
    s.tecla(0x41, False)
    s.tecla(0x10, True)
    ok(esperar(lambda: len(entrada.registro) >= 7), "llega mouse y teclado")
    reg = entrada.registro[:]
    ok(reg[0] == ("mover", 1920, 0) and reg[1] == ("mover", 3839, 1079), "coordenadas en monitor 2")

    # luces de Bloq Mayús / Num: el otro equipo se iguala a las del que controla
    ok(s.entiende_bloqueos(), "el otro equipo entiende igualar Bloq Mayús / Num")
    entrada.bloqueos = {0x14: False, 0x90: True}
    antes = len(entrada.registro)
    s.igualar_bloqueos({"mayus": True, "num": True, "despl": False})
    ok(esperar(lambda: entrada.bloqueos.get(0x14) is True), "prende Bloq Mayús para igualar")
    ok(entrada.bloqueos.get(0x90) is True and not entrada.bloqueos.get(0x91), "no toca lo que ya estaba igual")
    ok([r for r in entrada.registro[antes:] if r[0] == "tecla"] == [("tecla", 0x14, True), ("tecla", 0x14, False)],
       "lo hace tocando la tecla una sola vez (apretar y soltar)")
    s.igualar_bloqueos({"mayus": False, "num": False})
    ok(esperar(lambda: entrada.bloqueos.get(0x14) is False and entrada.bloqueos.get(0x90) is False),
       "apaga Bloq Mayús y Bloq Num (ya no queda todo en mayúscula)")

    s.portapapeles("texto ñ copiado")
    ok(esperar(lambda: ui.portapapeles == ["texto ñ copiado"]), "portapapeles")

    datos = os.urandom(2_500_000)
    from puente.anfitrion import nombre_seguro
    ok(nombre_seguro("..\\..\\Windows\\evil.bin") == "evil.bin" and nombre_seguro("CON.txt") != "CON.txt",
       "nombres de archivo peligrosos se neutralizan")
    ruta = os.path.join(TMP, "x.bin")
    open(ruta, "wb").write(datos)
    res = []
    s.al_archivo = lambda o, m: res.append((o, m))
    s.enviar_archivos([ruta])
    ok(esperar(lambda: res, 15) and res[0][0], f"archivo enviado y verificado: {res}")
    if ui.archivos:
        ok(open(ui.archivos[0], "rb").read() == datos, "contenido idéntico (SHA-256)")
        os.remove(ui.archivos[0])
    ui.archivos.clear()
    _prueba_transferencia(s, srv)

    perms = []
    s.al_permisos = perms.append
    srv.sesion.cambiar_permisos(control=False)
    ok(esperar(lambda: perms and not perms[-1]["control"]), "el anfitrión quita el control")
    ok(("tecla", 0x10, False) in entrada.registro, "al quitar el control se sueltan las teclas")
    n = len(entrada.registro)
    s.permisos["control"] = True          # visor malicioso que ignora el permiso
    s.mover(100, 100)
    time.sleep(0.4)
    ok(len(entrada.registro) == n, "el anfitrión ignora la entrada sin permiso")

    try:
        con(srv.password)
        ok(False, "ocupado")
    except P.ErrorProtocolo as e:
        ok("sesión activa" in str(e), f"una sesión a la vez: {e}")

    s.cerrar()
    ok(esperar(lambda: any(e.startswith("fin:") for e in ui.eventos)), "fin notificado al anfitrión")
    ok(esperar(lambda: srv.password != pw_antes), "contraseña temporal renovada tras la sesión")

    print("C) Permisos restringidos y acceso desatendido")
    ui.permisos = {"control": False, "portapapeles": False, "archivos": False}
    s2 = con(srv.password)
    ok(s2.permisos == ui.permisos, "permisos de 'sólo ver' informados al visor")
    s2.iniciar()
    res2 = []
    s2.al_archivo = lambda o, m: res2.append((o, m))
    s2.permisos["archivos"] = True
    s2.enviar_archivos([ruta])
    ok(esperar(lambda: res2, 10) and not res2[0][0], f"archivo rechazado sin permiso: {res2}")
    listas2 = []
    s2.al_lista = listas2.append
    s2.listar_remoto(TMP)
    ok(esperar(lambda: listas2, 10) and listas2[0].get("error") and not listas2[0].get("entradas"),
       "sin permiso no se puede ver ninguna carpeta del otro equipo")
    bajadas2 = []
    s2.al_bajada = lambda o, m, r: bajadas2.append((o, m))
    s2.bajar_archivos([ruta], TMP)
    ok(esperar(lambda: bajadas2, 10) and not bajadas2[0][0], f"sin permiso no se puede traer nada: {bajadas2}")
    s2.cerrar()
    esperar(lambda: srv.sesion is None)
    cfg_a["desatendido_activo"] = True
    cfg_a.fijar_desatendido("ClaveFija2026segura")
    preguntas = ui.preguntas
    s3 = con("ClaveFija2026segura")
    ok(ui.preguntas == preguntas, "clave fija entra sin preguntar")
    s3.iniciar()
    ok(esperar(lambda: s3.cuadros > 0), "recibe imagen")
    srv.cortar_sesion()
    ok(esperar(lambda: not s3.activo), f"el anfitrión corta: {s3.motivo_fin}")
    esperar(lambda: srv.sesion is None)

    print("C2) Bloqueo de Windows, cortes de red y reconexión")
    cfg_a["desatendido_activo"] = False
    ui.permisos = {"control": True, "portapapeles": True, "archivos": True}
    ui.consentir = True
    preguntas = ui.preguntas
    pw = srv.password
    s5 = con(pw)
    s5.iniciar()
    bucle_ack(s5)
    avisos = []
    s5.al_aviso = avisos.append
    ok(esperar(lambda: s5.cuadros > 0), "sesión para pruebas de bloqueo")
    entrada.bloqueada = True                     # simula ventana de administrador en foco
    ok(esperar(lambda: s5.bloqueada and avisos and avisos[-1]["bloqueado"]),
       "el visor recibe el aviso de bloqueo de Windows")
    ok("bloqueo:True" in ui.eventos, "el equipo controlado también se entera")
    entrada.bloqueada = False
    ok(esperar(lambda: not s5.bloqueada), "el aviso se levanta cuando se cierra la ventana de administrador")
    # corte brusco de red (sin despedida)
    s5.activo = False
    s5.canal.cerrar()
    ok(esperar(lambda: srv.sesion is None, 40), "el anfitrión detecta el corte")
    ok(srv.password == pw, "tras un corte de red la contraseña NO cambia (para poder reconectar)")
    preguntas = ui.preguntas
    ok(isinstance(s5.token_reconexion, bytes) and len(s5.token_reconexion) == 32,
       "el visor recibe un secreto de un solo uso para reconectar")
    s6 = con(pw, token_reconexion=s5.token_reconexion)
    ok(ui.preguntas == preguntas, "la reconexión del mismo visor (con su secreto) no vuelve a pedir aceptar")
    s6.iniciar()
    ok(esperar(lambda: s6.cuadros > 0), "la sesión reconectada funciona")
    # reinicio como administrador: el visor debe saber que tiene que reconectar
    srv.sesion.terminar("Reiniciando como administrador", reconectar=True)
    ok(esperar(lambda: not s6.activo) and s6.corte_de_red, "el visor recibe la orden de reconectar")
    esperar(lambda: srv.sesion is None)
    otro_visor = nueva_cfg("visor_ajeno")
    preguntas = ui.preguntas
    s7 = cliente.conectar("127.0.0.1:17070", srv.password, otro_visor, EquiposConocidos(otro_visor.carpeta))
    ok(ui.preguntas == preguntas + 1, "otro visor distinto SÍ tiene que ser aceptado")
    s7.cerrar()                                   # cerrar sin haber arrancado
    ok(esperar(lambda: srv.sesion is None), "cerrar una sesión que no arrancó libera al otro equipo")
    # alguien que copia el nombre y el ID del visor, pero no tiene el secreto, tiene que ser aceptado
    preguntas = ui.preguntas
    s8 = con(srv.password, token_reconexion=os.urandom(32))
    ok(ui.preguntas == preguntas + 1, "con el mismo nombre e ID pero sin el secreto, hay que aceptarlo")
    s8.cerrar()
    esperar(lambda: srv.sesion is None)
    cfg_a["desatendido_activo"] = True

    print("C3) Puerto ocupado: puerto alternativo y recuperación sola")

    def ocupar(puerto):
        o = socket.socket()
        o.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        o.bind(("0.0.0.0", puerto))
        o.listen(1)
        return o
    ocupante = ocupar(17090)                      # como AnyDesk con el 7070
    cfg_p2 = nueva_cfg("puerto", puerto=17090)
    srv2 = Servicio(cfg_p2, Identidad(cfg_p2.carpeta), UIFalsa(), fabrica_captura=CapturaFalsa,
                    entrada=EntradaNula())
    srv2.iniciar()
    ok(srv2.escucha is not None and srv2.puerto_lan == 17091 and "17091" in srv2.estado_lan,
       f"puerto ocupado: usa el siguiente solo: {srv2.estado_lan}")
    srv2.detener()
    ocupantes = [ocupante] + [ocupar(p) for p in range(17091, 17100)]
    srv2.iniciar()
    ok(srv2.escucha is None and "17090" in srv2.estado_lan, f"todos ocupados, informado: {srv2.estado_lan}")
    for o in ocupantes:
        o.close()
    ok(esperar(lambda: srv2.escucha is not None, 10), "al liberarse el puerto se recupera solo")
    srv2.detener()
    vieja = os.path.join(TMP, "config_vieja")
    os.makedirs(vieja, exist_ok=True)
    with open(os.path.join(vieja, "config.json"), "w") as f:
        json.dump({"version_config": 2, "puerto": 7070, "nombre": "PC vieja"}, f)
    migrada = Configuracion(vieja, Politica(os.path.join(TMP, "no_existe.json")))
    ok(migrada["puerto"] == 47070 and migrada["nombre"] == "PC vieja",
       "configuración vieja: el puerto 7070 (de AnyDesk) pasa al 47070")

    print("D) Suplantación de identidad")
    otro = Identidad(os.path.join(TMP, "impostor"))
    srv.identidad = otro
    try:
        con(srv.password)
        ok(False, "cambio de huella")
    except P.ErrorProtocolo as e:
        ok("identidad del equipo cambió" in str(e), f"detecta cambio de huella: {e}")
    srv.identidad = ident_a

    print("E) Una contraseña por intento (sin diccionario offline)")
    sock = socket.create_connection(("127.0.0.1", 17070))
    canal = P.Canal(sock)
    sock.settimeout(10)
    try:
        P.saludo_visor(canal, "x", "123456789", "", "mala-ab12", lambda *a: None)
    except P.ErrorProtocolo as e:
        ok("incorrecta" in str(e), "PAKE con clave mala falla en el primer intento")
    canal.cerrar()

    print("F) Bloqueo por fuerza bruta")
    ultimo = ""
    for i in range(6):
        try:
            con(f"zzzz-zz{i}2")
        except P.ErrorProtocolo as e:
            ultimo = str(e)
    ok("Demasiados intentos" in ultimo, f"bloqueo: {ultimo}")
    srv._fallos.clear()

    print("G) Búsqueda en la red")
    eqs = buscar_equipos(0.8, destinos=["127.0.0.1"])
    ok(any(e["id"] == cfg_a["id"] for e in eqs), f"encontrado: {[e['nombre'] for e in eqs]}")

    print("H) Servidor intermediario con TLS")
    cert, clave_tls, huella_tls = cert_autofirmado(TMP)
    ids = os.path.join(TMP, "ids.json")
    proc = subprocess.Popen([sys.executable, RELAY, "--puerto", "17075", "--clave", "secreto",
                             "--cert", cert, "--clave-tls", clave_tls, "--archivo-ids", ids],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        time.sleep(1.2)
        for c in (cfg_a, cfg_v):
            c["relay_host"], c["relay_puerto"], c["relay_tls"] = "127.0.0.1", 17075, True
            c["relay_huella_tls"] = huella_tls
            c.fijar_relay_clave("secreto")
        cfg_a["escucha_lan"] = False
        srv.reiniciar_red()
        ok(esperar(lambda: srv.estado_relay[0] == "conectado", 8), f"registrado con TLS: {srv.estado_relay}")
        s4 = cliente.conectar(cfg_a["id"], "ClaveFija2026segura", cfg_v, conocidos)
        s4.iniciar()
        bucle_ack(s4)
        ok(esperar(lambda: s4.cuadros > 8, 8), f"sesión por el servidor ({s4.cuadros} cuadros)")
        s4.cerrar()
        esperar(lambda: srv.sesion is None)
        cfg_v["relay_huella_tls"] = "00" * 32
        try:
            cliente.conectar(cfg_a["id"], "x", cfg_v, conocidos)
            ok(False, "huella TLS")
        except P.ErrorProtocolo as e:
            ok("huella TLS" in str(e), "rechaza servidor con huella TLS distinta")
        cfg_v["relay_huella_tls"] = huella_tls
        cfg_v.fijar_relay_clave("otra")
        try:
            cliente.conectar(cfg_a["id"], "x", cfg_v, conocidos)
            ok(False, "clave servidor")
        except P.ErrorProtocolo as e:
            ok("Clave del servidor" in str(e), f"clave del servidor incorrecta: {e}")
        cfg_v.fijar_relay_clave("secreto")
        # un impostor intenta registrar el mismo ID con otra identidad
        imp_cfg = nueva_cfg("impostor2", relay_host="127.0.0.1", relay_puerto=17075, relay_tls=True,
                            relay_huella_tls=huella_tls)
        imp_cfg["id"] = cfg_a["id"]
        imp_cfg.fijar_relay_clave("secreto")
        estados = []
        from puente.red import ClienteRelay
        from puente.servidores import servidores as _servidores
        imp = ClienteRelay(_servidores(imp_cfg)[0], imp_cfg, Identidad(imp_cfg.carpeta), lambda *a: None,
                           lambda e, d: estados.append((e, d)))
        imp.start()
        ok(esperar(lambda: any(e == "error" for e, _ in estados), 8),
           f"robo de ID rechazado: {[d for e, d in estados if e == 'error'][:1]}")
        imp.detener()
        prueba_automatico(huella_tls, cfg_a, srv)
    finally:
        proc.terminate()
        salida = proc.communicate(timeout=5)[0].decode(errors="replace")
        print("     relay:", " | ".join(salida.strip().splitlines()[-3:]))

    prueba_cloudflare(cfg_a, srv)
    prueba_limites_relay()
    prueba_version_24(srv)
    prueba_version_26()
    prueba_renovacion()
    srv.detener()
    prueba_actualizacion()
    ok(registro.verificar_auditoria()[0], "auditoría íntegra al final")
    eventos = {e["evento"] for e in registro.leer_auditoria(1000)}
    ok({"sesion_inicio", "sesion_fin", "archivo_recibido", "contrasena_incorrecta",
        "conexion_rechazada", "bloqueo_por_intentos", "huella_cambiada"} <= eventos,
       "eventos auditados")
    print()
    print(f"RESULTADO: {TOTAL[0] - len(FALLAS)}/{TOTAL[0]} correctas" +
          ("" if not FALLAS else f" — FALLAS: {FALLAS}"))
    return 1 if FALLAS else 0


if __name__ == "__main__":
    sys.exit(main())
