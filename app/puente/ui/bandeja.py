"""Ícono junto al reloj (área de notificación de Windows).

Desde el ícono se puede abrir el programa, copiar el ID y la contraseña,
cortar la sesión, quitar el control y salir. El programa sigue funcionando
en segundo plano aunque se cierre la ventana.
"""
import logging
import threading

from PIL import Image, ImageDraw

from .. import NOMBRE
from ..config import formatear_id
from . import tema as T

log = logging.getLogger("puente.bandeja")


def _imagenes():
    base = Image.open(T.ruta_recurso("icono.png")).convert("RGBA").resize((64, 64), Image.LANCZOS)
    activo = base.copy()
    d = ImageDraw.Draw(activo)
    # punto rojo con borde blanco: "hay una sesión en curso"
    d.ellipse((36, 36, 63, 63), fill=(255, 255, 255, 255))
    d.ellipse((40, 40, 59, 59), fill=(211, 47, 47, 255))
    return base, activo


class Bandeja:
    def __init__(self, app):
        self.app = app
        self.icono = None
        self.disponible = False
        try:
            import pystray
        except Exception:
            log.warning("Ícono junto al reloj no disponible (falta pystray)", exc_info=True)
            return
        self._pystray = pystray
        self._normal, self._activo = _imagenes()
        M, Item = pystray.Menu, pystray.MenuItem
        gui = app.en_gui

        def accion(funcion):
            # pystray llama desde su propio hilo: todo se pasa al hilo de la interfaz
            return lambda icono, item: gui(funcion)

        def hay_sesion(item=None):
            s = app.servicio.sesion
            return bool(s and s.activo)

        menu = M(
            Item(f"Abrir {NOMBRE}", accion(app.mostrar), default=True),
            M.SEPARATOR,
            Item(lambda i: f"ID: {formatear_id(app.cfg['id'])}  (copiar)", accion(app.copiar_id)),
            Item(lambda i: f"Contraseña: {app.servicio.password}  (copiar)", accion(app.copiar_password)),
            Item("Nueva contraseña", accion(app.nueva_password)),
            M.SEPARATOR,
            Item(lambda i: f"Controlado por {app.servicio.sesion.nombre_visor}" if hay_sesion()
                 else "Sin sesiones activas", None, enabled=False),
            Item("Permitir mouse y teclado", accion(app.alternar_control),
                 checked=lambda i: hay_sesion() and app.servicio.sesion.permisos["control"],
                 visible=hay_sesion),
            Item("Cortar la sesión", accion(app.servicio.cortar_sesion), visible=hay_sesion),
            Item("Reiniciar como administrador", accion(app.reiniciar_como_admin),
                 visible=lambda i: app.puede_elevar),
            M.SEPARATOR,
            Item("Historial", accion(app.abrir_historial)),
            Item("Buscar actualizaciones", accion(lambda: app.buscar_actualizacion(manual=True))),
            Item("Configuración", accion(app.abrir_configuracion)),
            M.SEPARATOR,
            Item(f"Salir de {NOMBRE}", accion(app.salir)),
        )
        try:
            self.icono = pystray.Icon("PuenteRemoto", self._normal, self._titulo(), menu)
            threading.Thread(target=self._correr, daemon=True, name="bandeja").start()
            self.disponible = True
        except Exception:
            log.exception("No se pudo crear el ícono junto al reloj")

    def _correr(self):
        try:
            self.icono.run()
        except Exception:
            log.exception("El ícono junto al reloj se detuvo")
            self.disponible = False

    def _titulo(self) -> str:
        s = self.app.servicio.sesion
        if s and s.activo:
            texto = f"{NOMBRE} - controlado por {s.nombre_visor}"
        else:
            texto = f"{NOMBRE} - ID {formatear_id(self.app.cfg['id'])}"
        return texto[:120]          # Windows corta los textos largos

    def actualizar(self):
        if not self.icono:
            return
        try:
            s = self.app.servicio.sesion
            self.icono.icon = self._activo if (s and s.activo) else self._normal
            self.icono.title = self._titulo()
            self.icono.update_menu()
        except Exception:
            log.debug("No se pudo actualizar el ícono", exc_info=True)

    def avisar(self, texto: str, titulo: str = NOMBRE):
        """Globo de notificación de Windows."""
        if not self.icono or not self.disponible:
            return False
        try:
            self.icono.notify(texto[:250], titulo[:60])
            return True
        except Exception:
            log.debug("No se pudo mostrar la notificación", exc_info=True)
            return False

    def detener(self):
        if self.icono:
            try:
                self.icono.stop()
            except Exception:
                pass
