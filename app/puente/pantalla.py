"""Captura de pantalla y compresión por mosaicos (sólo viaja lo que cambió)
con calidad adaptativa según la velocidad real de la conexión."""
import io
import logging
import struct
import time

import numpy as np
from PIL import Image

log = logging.getLogger("puente.pantalla")

MOSAICO = 64
SIN_CURSOR = 0xFFFF
MAX_LADO = 8192
CALIDADES = {"alta": (85, 30), "media": (70, 24), "baja": (45, 15)}   # (jpeg, fps)

_CAB = struct.Struct("!HHHHBH")    # ancho, alto, cursor x, cursor y, banderas, cantidad
_RECT = struct.Struct("!HHHHI")    # x, y, w, h, largo


def escalar(img: Image.Image, max_w: int, max_h: int) -> Image.Image:
    w, h = img.size
    max_w = max(64, min(max_w, MAX_LADO))
    max_h = max(64, min(max_h, MAX_LADO))
    f = min(max_w / w, max_h / h, 1.0)
    if f >= 0.999:
        return img
    return img.resize((max(1, int(w * f)), max(1, int(h * f))), Image.BILINEAR, reducing_gap=2.0)


def _jpeg(img: Image.Image, calidad: int) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=calidad, subsampling=2 if calidad < 80 else 1)
    return buf.getvalue()


class Codificador:
    def __init__(self):
        self.anterior = None

    def reiniciar(self):
        self.anterior = None

    def codificar(self, img: Image.Image, calidad: int):
        """Devuelve (rectángulos [(x, y, w, h, jpeg)], completo)."""
        if img.mode != "RGBX":
            img = img.convert("RGBX")
        arr = np.asarray(img).view(np.uint32)[:, :, 0]     # un entero por pixel
        h, w = arr.shape
        if self.anterior is None or self.anterior.shape != arr.shape:
            self.anterior = arr.copy()
            return [(0, 0, w, h, _jpeg(img, calidad))], True
        dif = arr != self.anterior
        th, tw = -(-h // MOSAICO), -(-w // MOSAICO)
        if h % MOSAICO or w % MOSAICO:
            relleno = np.zeros((th * MOSAICO, tw * MOSAICO), dtype=bool)
            relleno[:h, :w] = dif
            dif = relleno
        cambiados = dif.reshape(th, MOSAICO, tw, MOSAICO).any(axis=(1, 3))
        n = int(cambiados.sum())
        if n == 0:
            return [], False
        np.copyto(self.anterior, arr)
        if n > 0.55 * th * tw:
            return [(0, 0, w, h, _jpeg(img, calidad))], True
        rects = []
        for fila in range(th):
            cols = np.flatnonzero(cambiados[fila])
            if not cols.size:
                continue
            ini = prev = cols[0]
            for c in list(cols[1:]) + [None]:
                if c is not None and c == prev + 1:
                    prev = c
                    continue
                x0, y0 = int(ini) * MOSAICO, fila * MOSAICO
                rects.append([x0, y0, min(w, (int(prev) + 1) * MOSAICO) - x0, min(h, y0 + MOSAICO) - y0])
                if c is not None:
                    ini = prev = c
        unidos = []
        for r in rects:                    # une franjas iguales de filas seguidas
            for u in unidos:
                if u[0] == r[0] and u[2] == r[2] and u[1] + u[3] == r[1]:
                    u[3] += r[3]
                    break
            else:
                unidos.append(r)
        return [(x, y, rw, rh, _jpeg(img.crop((x, y, x + rw, y + rh)), calidad))
                for x, y, rw, rh in unidos], False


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

    def aplicar(self, datos: bytes) -> bool:
        if len(datos) < _CAB.size:
            raise ValueError("Cuadro corto")
        ancho, alto, cx, cy, _banderas, n = _CAB.unpack_from(datos, 0)
        if not (0 < ancho <= MAX_LADO and 0 < alto <= MAX_LADO) or n > 10000:
            raise ValueError("Cuadro inválido")
        self.cursor = None if cx == SIN_CURSOR else (cx / 65534.0, cy / 65534.0)
        pos = _CAB.size
        if self.imagen is None or self.imagen.size != (ancho, alto):
            self.imagen = Image.new("RGB", (ancho, alto))
        for _ in range(n):
            x, y, w, h, largo = _RECT.unpack_from(datos, pos)
            pos += _RECT.size
            if pos + largo > len(datos) or x + w > ancho or y + h > alto:
                raise ValueError("Rectángulo inválido")
            trozo = Image.open(io.BytesIO(datos[pos:pos + largo]))
            if trozo.format != "JPEG" or trozo.size != (w, h):
                raise ValueError("Imagen inválida")
            trozo.load()
            pos += largo
            self.imagen.paste(trozo if trozo.mode == "RGB" else trozo.convert("RGB"), (x, y))
        return n > 0


class Adaptador:
    """Ajusta calidad JPEG y cuadros por segundo según la demora real con
    que el visor confirma los cuadros (modo Automático)."""

    def __init__(self, calidad=70, fps=24):
        self.calidad, self.fps = calidad, fps
        self.min_q, self.max_q, self.min_fps, self.max_fps = 30, 82, 6, 30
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
            if self._demora > 0.35:
                self.calidad = max(self.min_q, self.calidad - 8)
                self.fps = max(self.min_fps, self.fps - 3)
            elif self._demora < 0.12:
                self.calidad = min(self.max_q, self.calidad + 4)
                self.fps = min(self.max_fps, self.fps + 2)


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
