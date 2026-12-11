"""Captura de pantalla y compresión por mosaicos (sólo viaja lo que cambió)
con calidad adaptativa según la velocidad real de la conexión."""
import io
import logging
import math
import os
import struct
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image

log = logging.getLogger("puente.pantalla")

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
    if img.mode != "RGBX":
        img = img.convert("RGBX")
    return np.asarray(img).view(np.uint32)[:, :, 0]


def _rectangulos_cambiados(arr, anterior, unir_filas=True):
    """Rectángulos (x, y, w, h) de los mosaicos que cambiaron, o None si cambió
    más de la mitad (conviene mandar todo)."""
    h, w = arr.shape
    dif = arr != anterior
    th, tw = -(-h // MOSAICO), -(-w // MOSAICO)
    if h % MOSAICO or w % MOSAICO:
        relleno = np.zeros((th * MOSAICO, tw * MOSAICO), dtype=bool)
        relleno[:h, :w] = dif
        dif = relleno
    cambiados = dif.reshape(th, MOSAICO, tw, MOSAICO).any(axis=(1, 3))
    n = int(cambiados.sum())
    if n == 0:
        return []
    if n > 0.55 * th * tw:
        return None
    rects = []
    for fila in np.flatnonzero(cambiados.any(axis=1)):
        cols = np.flatnonzero(cambiados[fila])
        ini = prev = cols[0]
        for c in list(cols[1:]) + [None]:
            if c is not None and c == prev + 1:
                prev = c
                continue
            x0, y0 = int(ini) * MOSAICO, int(fila) * MOSAICO
            rects.append([x0, y0, min(w, (int(prev) + 1) * MOSAICO) - x0, min(h, y0 + MOSAICO) - y0])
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
        if self.anterior is not None and self.anterior.shape == arr.shape and self.escalada.size == tam:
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
                trozo = img.resize((X1 - X0, Y1 - Y0), Image.BILINEAR, box=(X0 / fx, Y0 / fy, X1 / fx, Y1 / fy))
                self.escalada.paste(trozo, (X0, Y0))
        if self.anterior is None or self.anterior.shape != arr.shape:
            self.anterior = arr.copy()
        else:
            np.copyto(self.anterior, arr)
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
        h, w = arr.shape
        if self.anterior is None or self.anterior.shape != arr.shape:
            self.anterior = arr.copy()
            rects, completo = None, True
        else:
            rects = _rectangulos_cambiados(arr, self.anterior)
            if rects == []:
                return [], False
            np.copyto(self.anterior, arr)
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
    def _abrir(trozo_datos):
        trozo = Image.open(io.BytesIO(trozo_datos))
        if trozo.format != "JPEG":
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
            imagenes = list(_HILOS.map(lambda p: self._abrir(p[4]), piezas))
        else:
            imagenes = [self._abrir(p[4]) for p in piezas]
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
    """Ajusta calidad JPEG y cuadros por segundo según la demora real con
    que el visor confirma los cuadros (modo Automático)."""

    def __init__(self, calidad=70, fps=24):
        self.calidad, self.fps = calidad, fps
        self.min_q, self.max_q, self.min_fps, self.max_fps = 35, 82, 10, 30
        self._enviados = []
        self._demora = None
        self._ultimo_ajuste = time.monotonic()

    def enviado(self):
        self._enviados.append(time.monotonic())
        if len(self._enviados) > 64:
            del self._enviados[:-64]

    def confirmados(self, n: int):
        ahora = time.monotonic()
        for _ in range(min(n, len(self._enviados))):
            d = ahora - self._enviados.pop(0)
            self._demora = d if self._demora is None else 0.8 * self._demora + 0.2 * d
        if ahora - self._ultimo_ajuste >= 1.0 and self._demora is not None:
            self._ultimo_ajuste = ahora
            if self._demora > 0.30:
                self.calidad = max(self.min_q, self.calidad - 8)
                self.fps = max(self.min_fps, self.fps - 3)
            elif self._demora < 0.15:
                self.fps = min(self.max_fps, self.fps + 3)       # primero fluidez, después calidad
                if self.fps >= self.max_fps:
                    self.calidad = min(self.max_q, self.calidad + 4)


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
