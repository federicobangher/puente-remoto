"""Captura de pantalla y compresión por mosaicos (sólo viaja lo que cambió)
con calidad adaptativa según la velocidad real de la conexión."""
import io
import logging
import math
import os
import struct
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageChops

log = logging.getLogger("puente.pantalla")

try:
    if os.environ.get("PUENTE_SIN_NUMPY"):
        raise ImportError("desactivado con PUENTE_SIN_NUMPY")
    import numpy as np
    ERROR_NUMPY = ""
except Exception as e:   # p. ej. "DLL load failed" en algunas PCs: se sigue sin numpy
    np = None
    ERROR_NUMPY = (str(e).strip().splitlines() or [type(e).__name__])[-1]
    log.warning("numpy no carga en esta PC (%s): se usa el método sin numpy", ERROR_NUMPY)

MOSAICO = 64
SIN_CURSOR = 0xFFFF
MAX_LADO = 8192
CALIDADES = {"alta": (85, 30), "media": (70, 24), "baja": (45, 15)}   # (jpeg, fps)

FRANJA = 256                       # un cuadro completo se comprime en franjas, en paralelo
_HILOS = ThreadPoolExecutor(max_workers=max(2, min(4, os.cpu_count() or 2)), thread_name_prefix="jpeg")

_CAB = struct.Struct("!HHHHBH")    # ancho, alto, cursor x, cursor y, banderas, cantidad
_RECT = struct.Struct("!HHHHI")    # x, y, w, h, largo


def tamano_escalado(w: int, h: int, max_w: int, max_h: int):
    max_w = max(64, min(max_w, MAX_LADO))
    max_h = max(64, min(max_h, MAX_LADO))
    f = min(max_w / w, max_h / h, 1.0)
    if f >= 0.999:
        return w, h
    return max(1, int(w * f)), max(1, int(h * f))


def escalar(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    tam = tamano_escalado(img.width, img.height, max_w, max_h)
    return img if tam == img.size else img.resize(tam, Image.BILINEAR)


def _jpeg(img: Image.Image, calidad: int) -> bytes:
    if img.mode not in ("RGB", "RGBX", "L"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=calidad, subsampling=2 if calidad < 80 else 1)
    return buf.getvalue()


def _como_enteros(img: Image.Image):
    """Huella del cuadro para comparar con el anterior: matriz de numpy o, si
    numpy no está disponible, una copia RGB de la imagen."""
    if np is None:
        return img.convert("RGB") if img.mode != "RGB" else img.copy()
    if img.mode != "RGBX":
        img = img.convert("RGBX")
    return np.asarray(img).view(np.uint32)[:, :, 0]


def _dims(huella):
    return huella.shape if np is not None and not isinstance(huella, Image.Image) else (huella.height, huella.width)


def _guardar(anterior, huella):
    """Guarda la huella nueva reusando la memoria de la anterior si se puede."""
    if anterior is None or _dims(anterior) != _dims(huella):
        return huella.copy()
    if isinstance(huella, Image.Image):
        return huella
    np.copyto(anterior, huella)
    return anterior


def _mosaicos_cambiados(arr, anterior):
    """Grilla [fila][columna] de mosaicos que cambiaron."""
    h, w = _dims(arr)
    th, tw = -(-h // MOSAICO), -(-w // MOSAICO)
    if isinstance(arr, Image.Image):
        r, g, b = ImageChops.difference(arr, anterior).split()
        dif = ImageChops.lighter(ImageChops.lighter(r, g), b)   # el mayor cambio de cada pixel
        caja = dif.getbbox()
        grilla = [[False] * tw for _ in range(th)]
        if caja is None:
            return grilla
        for fy in range(caja[1] // MOSAICO, -(-caja[3] // MOSAICO)):
            for fx in range(caja[0] // MOSAICO, -(-caja[2] // MOSAICO)):
                x0, y0 = fx * MOSAICO, fy * MOSAICO
                if dif.crop((x0, y0, min(w, x0 + MOSAICO), min(h, y0 + MOSAICO))).getbbox():
                    grilla[fy][fx] = True
        return grilla
    dif = arr != anterior
    if h % MOSAICO or w % MOSAICO:
        relleno = np.zeros((th * MOSAICO, tw * MOSAICO), dtype=bool)
        relleno[:h, :w] = dif
        dif = relleno
    return dif.reshape(th, MOSAICO, tw, MOSAICO).any(axis=(1, 3)).tolist()


def _rectangulos_cambiados(arr, anterior, unir_filas=True):
    """Rectángulos (x, y, w, h) de los mosaicos que cambiaron, o None si cambió
    más de la mitad (conviene mandar todo)."""
    h, w = _dims(arr)
    grilla = _mosaicos_cambiados(arr, anterior)
    th, tw = len(grilla), len(grilla[0]) if grilla else 0
    n = sum(sum(fila) for fila in grilla)
    if n == 0:
        return []
    if n > 0.55 * th * tw:
        return None
    rects = []
    for fila, valores in enumerate(grilla):
        cols = [c for c, v in enumerate(valores) if v]
        if not cols:
            continue
        ini = prev = cols[0]
        for c in cols[1:] + [None]:
            if c is not None and c == prev + 1:
                prev = c
                continue
            x0, y0 = ini * MOSAICO, fila * MOSAICO
            rects.append([x0, y0, min(w, (prev + 1) * MOSAICO) - x0, min(h, y0 + MOSAICO) - y0])
            if c is not None:
                ini = prev = c
    if not unir_filas:
        return rects
    unidos = []
    for r in rects:                    # une franjas iguales de filas seguidas
        for u in unidos:
            if u[0] == r[0] and u[2] == r[2] and u[1] + u[3] == r[1]:
                u[3] += r[3]
                break
        else:
            unidos.append(r)
    return unidos


class Escalador:
    """Achica la pantalla al tamaño de la ventana del visor, pero sólo vuelve a
    calcular las partes que cambiaron (achicar todo cada vez es lo más lento)."""

    def __init__(self):
        self.anterior = None
        self.escalada = None

    def reiniciar(self):
        self.anterior = self.escalada = None

    def escalar(self, img: Image.Image, max_w: int, max_h: int) -> Image.Image:
        w, h = img.size
        tam = tamano_escalado(w, h, max_w, max_h)
        if tam == (w, h):
            self.reiniciar()
            return img
        arr = _como_enteros(img)
        rects = None
        if self.anterior is not None and _dims(self.anterior) == _dims(arr) and self.escalada.size == tam:
            rects = _rectangulos_cambiados(arr, self.anterior)
        if rects is None:
            self.escalada = img.resize(tam, Image.BILINEAR)
        else:
            fx, fy = tam[0] / w, tam[1] / h
            for x, y, rw, rh in rects:
                X0, Y0 = max(0, int(x * fx) - 1), max(0, int(y * fy) - 1)
                X1 = min(tam[0], math.ceil((x + rw) * fx) + 1)
                Y1 = min(tam[1], math.ceil((y + rh) * fy) + 1)
                if X1 <= X0 or Y1 <= Y0:
                    continue
                caja = (X0 / fx, Y0 / fy, min(float(w), X1 / fx), min(float(h), Y1 / fy))
                trozo = img.resize((X1 - X0, Y1 - Y0), Image.BILINEAR, box=caja)
                self.escalada.paste(trozo, (X0, Y0))
        self.anterior = _guardar(self.anterior, arr)
        return self.escalada


class Codificador:
    def __init__(self):
        self.anterior = None

    def reiniciar(self):
        self.anterior = None

    def codificar(self, img: Image.Image, calidad: int):
        """Devuelve (rectángulos [(x, y, w, h, jpeg)], completo)."""
        if img.mode != "RGBX":
            img = img.convert("RGBX")
        arr = _como_enteros(img)
        h, w = _dims(arr)
        if self.anterior is None or _dims(self.anterior) != _dims(arr):
            self.anterior = _guardar(None, arr)
            rects, completo = None, True
        else:
            rects = _rectangulos_cambiados(arr, self.anterior)
            if rects == []:
                return [], False
            self.anterior = _guardar(self.anterior, arr)
            completo = rects is None
        if completo:
            rects = [[0, y, w, min(FRANJA, h - y)] for y in range(0, h, FRANJA)]
        trozos = [img.crop((x, y, x + rw, y + rh)) for x, y, rw, rh in rects]
        if len(trozos) == 1:
            datos = [_jpeg(trozos[0], calidad)]
        else:
            datos = list(_HILOS.map(lambda t: _jpeg(t, calidad), trozos))
        return [(x, y, rw, rh, d) for (x, y, rw, rh), d in zip(rects, datos)], completo


def empaquetar_cuadro(ancho, alto, rects, completo, cursor=None) -> bytes:
    cx, cy = cursor if cursor else (SIN_CURSOR, SIN_CURSOR)
    partes = [_CAB.pack(ancho, alto, cx, cy, 1 if completo else 0, len(rects))]
    for x, y, w, h, datos in rects:
        partes.append(_RECT.pack(x, y, w, h, len(datos)))
        partes.append(datos)
    return b"".join(partes)


class Decodificador:
    def __init__(self):
        self.imagen = None
        self.cursor = None
        self.sucio = None               # (x0, y0, x1, y1) que cambió desde el último dibujo

    def tomar_sucio(self):
        s, self.sucio = self.sucio, None
        return s

    def _marcar(self, x, y, w, h):
        if self.sucio is None:
            self.sucio = (x, y, x + w, y + h)
        else:
            a = self.sucio
            self.sucio = (min(a[0], x), min(a[1], y), max(a[2], x + w), max(a[3], y + h))

    @staticmethod
    def _abrir(pieza):
        x, y, w, h, trozo_datos = pieza
        trozo = Image.open(io.BytesIO(trozo_datos))
        # el tamaño se controla ANTES de descomprimir: un equipo malicioso no puede
        # hacer reservar gigas de memoria con una cabecera falsa
        if trozo.format != "JPEG" or trozo.size != (w, h):
            raise ValueError("Imagen inválida")
        trozo.load()
        return trozo

    def preparar(self, datos: bytes):
        """Valida y descomprime un cuadro (no toca la imagen: se puede hacer sin
        bloquear al que dibuja)."""
        if len(datos) < _CAB.size:
            raise ValueError("Cuadro corto")
        ancho, alto, cx, cy, _banderas, n = _CAB.unpack_from(datos, 0)
        if not (0 < ancho <= MAX_LADO and 0 < alto <= MAX_LADO) or n > 10000:
            raise ValueError("Cuadro inválido")
        cursor = None if cx == SIN_CURSOR else (cx / 65534.0, cy / 65534.0)
        pos = _CAB.size
        piezas = []
        for _ in range(n):
            if pos + _RECT.size > len(datos):
                raise ValueError("Cuadro corto")
            x, y, w, h, largo = _RECT.unpack_from(datos, pos)
            pos += _RECT.size
            if pos + largo > len(datos) or x + w > ancho or y + h > alto:
                raise ValueError("Rectángulo inválido")
            piezas.append((x, y, w, h, datos[pos:pos + largo]))
            pos += largo
        if len(piezas) > 1:
            imagenes = list(_HILOS.map(self._abrir, piezas))
        else:
            imagenes = [self._abrir(p) for p in piezas]
        for (x, y, w, h, _), trozo in zip(piezas, imagenes):
            if trozo.size != (w, h):
                raise ValueError("Imagen inválida")
        return (ancho, alto), cursor, [(x, y, w, h, im if im.mode == "RGB" else im.convert("RGB"))
                                       for (x, y, w, h, _), im in zip(piezas, imagenes)]

    def aplicar_preparado(self, preparado) -> bool:
        tam, cursor, piezas = preparado
        self.cursor = cursor
        if self.imagen is None or self.imagen.size != tam:
            self.imagen = Image.new("RGB", tam)
            self.sucio = (0, 0) + tam
        for x, y, w, h, trozo in piezas:
            self.imagen.paste(trozo, (x, y))
            self._marcar(x, y, w, h)
        return bool(piezas)

    def aplicar(self, datos: bytes) -> bool:
        return self.aplicar_preparado(self.preparar(datos))


class Adaptador:
    """Control de flujo y calidad (modo Automático).

    - Mide la demora real (envío -> confirmación) y su mínimo (la demora de la
      red sin cola), y la velocidad que la red realmente entrega.
    - Deja salir un cuadro nuevo sólo si lo que está "en camino" entra en
      ~0,1 s de esa velocidad: así no se forman colas que retrasan el mouse
      (el problema típico de un Wi-Fi: anda bien un rato y después se traba).
    - Si se forma cola baja primero la calidad y después los cuadros por
      segundo; cuando sobra red, sube despacio (cada 3 s) para no oscilar.
    """

    MAX_EN_VUELO = 3
    MIN_BYTES_EN_VUELO = 96 * 1024

    def __init__(self, calidad=65, fps=24):
        self.calidad, self.fps = calidad, fps
        self.min_q, self.max_q, self.min_fps, self.max_fps = 35, 80, 10, 30
        self._cond = threading.Condition()
        self._vuelo = deque()                 # (momento de envío, bytes)
        self._bytes_vuelo = 0
        self.rtt = None                       # demora media (s)
        self.rtt_min = None
        self._muestras_tasa = deque()         # (momento, bytes/s)
        self._ultimo_ajuste = time.monotonic()
        self._acks_periodo = 0
        self._holgura = 0
        self._esperas = 0                     # veces que hubo que esperar turno (red al límite)
        self._cerrado = False

    # ---------------------------------------------------------------- flujo
    def tasa(self) -> float:
        """Velocidad que la red entregó (máximo de los últimos 10 s, bytes/s)."""
        return max((t for _, t in self._muestras_tasa), default=0.0)

    def _puede(self) -> bool:
        if not self._vuelo:
            return True
        if len(self._vuelo) >= self.MAX_EN_VUELO:
            return False
        return self._bytes_vuelo < max(self.MIN_BYTES_EN_VUELO, self.tasa() * 0.10)

    def esperar_turno(self, timeout: float) -> bool:
        with self._cond:
            if not self._cerrado and not self._puede():
                self._esperas += 1
            return self._cond.wait_for(lambda: self._cerrado or self._puede(), timeout) and not self._cerrado

    def enviado(self, n_bytes: int = 0):
        with self._cond:
            self._vuelo.append((time.monotonic(), n_bytes))
            self._bytes_vuelo += n_bytes

    def cerrar(self):
        with self._cond:
            self._cerrado = True
            self._cond.notify_all()

    def en_vuelo(self):
        with self._cond:
            return len(self._vuelo), self._bytes_vuelo

    def confirmados(self, n: int):
        ahora = time.monotonic()
        with self._cond:
            for _ in range(min(n, len(self._vuelo))):
                t, b = self._vuelo.popleft()
                self._bytes_vuelo -= b
                d = max(0.0005, ahora - t)
                self.rtt = d if self.rtt is None else 0.85 * self.rtt + 0.15 * d
                self.rtt_min = d if self.rtt_min is None else min(self.rtt_min * 1.002 + 0.00001, d)
                transferencia = d - (self.rtt_min or 0)
                if b >= 16 * 1024 and transferencia > 0.002:
                    self._muestras_tasa.append((ahora, b / transferencia))
                self._acks_periodo += 1
            while self._muestras_tasa and ahora - self._muestras_tasa[0][0] > 10:
                self._muestras_tasa.popleft()
            self._cond.notify_all()
            if ahora - self._ultimo_ajuste >= 1.0:
                self._ajustar(ahora)

    # ---------------------------------------------------------------- calidad
    def _ajustar(self, ahora):
        self._ultimo_ajuste = ahora
        acks, self._acks_periodo = self._acks_periodo, 0
        esperas, self._esperas = self._esperas, 0
        if self.rtt is None or acks < 2:
            return                             # pantalla quieta: no hay datos para decidir
        cola = self.rtt - (self.rtt_min or 0)
        # la red es el límite: hubo que esperar turno y no se llega a los cuadros pedidos
        al_limite = esperas >= 2 and acks < 0.8 * self.fps
        if cola > 0.12 or self.rtt > 0.35 or al_limite:
            self._holgura = 0
            if self.calidad > self.min_q:
                self.calidad = max(self.min_q, self.calidad - 6)
            else:
                self.fps = max(self.min_fps, self.fps - 3)
        elif cola < 0.04:
            self._holgura += 1
            if self._holgura >= 3:
                self._holgura = 0
                if self.fps < self.max_fps:
                    self.fps = min(self.max_fps, self.fps + 3)
                elif self.calidad < self.max_q:
                    self.calidad = min(self.max_q, self.calidad + 3)
        else:
            self._holgura = 0

    def estado(self) -> dict:
        n, b = self.en_vuelo()
        return {"calidad": self.calidad, "fps_obj": self.fps,
                "rtt_ms": round((self.rtt or 0) * 1000), "rtt_min_ms": round((self.rtt_min or 0) * 1000),
                "red_kbs": round(self.tasa() / 1024), "en_vuelo": n, "en_vuelo_kb": b // 1024}


class Captura:
    """Envoltorio de mss (crearla dentro del hilo que la usa)."""

    def __init__(self):
        import mss
        self._mod = mss
        self._sct = self._nuevo()

    def _nuevo(self):
        clase = getattr(self._mod, "MSS", None) or self._mod.mss
        return clase()

    def monitores(self):
        return [dict(m) for m in self._sct.monitors]

    def capturar(self, indice: int) -> Image.Image:
        mons = self._sct.monitors
        if not 0 <= indice < len(mons):
            indice = 1 if len(mons) > 1 else 0
        crudo = self._sct.grab(mons[indice])
        return Image.frombuffer("RGBX", crudo.size, crudo.bgra, "raw", "BGRX", 0, 1)

    def cerrar(self):
        try:
            self._sct.close()
        except Exception:
            pass
