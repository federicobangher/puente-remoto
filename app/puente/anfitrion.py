"""Sesión del lado del equipo controlado."""
import hashlib
import logging
import os
import socket
import struct
import threading
import time

from . import VERSION
from . import archivos as A
from . import protocolo as P
from .pantalla import Adaptador, Captura, Codificador, Escalador, empaquetar_cuadro
from .plataforma import (BLOQUEOS, carpeta_recibidos, crear_entrada, espacio_libre, mantener_despierto,
                         marcar_como_de_otro_equipo)
from .registro import auditar

log = logging.getLogger("puente.anfitrion")
LATIDO_CADA = 2.0
MONITOR_POR_DEFECTO = [{"left": 0, "top": 0, "width": 1920, "height": 1080},
                       {"left": 0, "top": 0, "width": 1920, "height": 1080}]


nombre_seguro = A.nombre_seguro
ruta_libre = A.ruta_libre
TROZO_BAJADA = 256 * 1024


class SesionAnfitrion:
    """El objeto 'srv' (Servicio) provee: identidad, cfg, claves_validas(),
    sesion_ocupada(s), liberar(s), fallo_password(origen), decidir(s) ->
    (bool, motivo, permisos), sesion_iniciada(s), sesion_terminada(s, motivo),
    poner_portapapeles(texto), archivo_recibido(ruta), permisos_cambiados(s)."""

    def __init__(self, canal: P.Canal, origen: str, srv, entrada=None, fabrica_captura=Captura):
        self.canal = canal
        self.origen = origen
        self.srv = srv
        self.cfg = srv.cfg
        self.entrada = entrada or crear_entrada()
        self.fabrica_captura = fabrica_captura
        self.nombre_visor = "?"
        self.id_visor = ""
        self.modo = ""
        self.permisos = {"control": False, "portapapeles": False, "archivos": False}
        self.activo = False
        self.motivo_fin = ""
        self.inicio = None
        self.params = {"monitor": 1, "max_w": 1280, "max_h": 720, "calidad": 0, "fps": 24}
        self._version_params = 0
        self._lock = threading.Lock()
        self._adaptador = Adaptador()
        self._despertar = threading.Event()     # hay entrada del visor: capturar ya
        self.estadisticas = {}
        self._ultimo_registro_estad = 0.0
        self.monitores = MONITOR_POR_DEFECTO
        self._teclas_abajo, self._botones_abajo = set(), set()
        self._archivo = None
        self._hilo_bajada = None
        self._gen_bajada = 0            # cada pedido o cancelación invalida la bajada anterior
        self._cupo_carpetas = threading.BoundedSemaphore(4)
        self.token_reconexion = os.urandom(32)   # secreto para volver a entrar sin aceptar de nuevo
        self.token_presentado = None
        self._ultima_entrada = time.monotonic()
        self.cuadros = 0
        self._terminado = False
        self.corte_de_red = False       # True si terminó por un problema de conexión
        self.bloqueada = False          # Windows bloquea el control (ventana de administrador)
        self._ultima_revision = 0.0

    # ================================================================ ciclo
    def ejecutar(self):
        reservado = False
        try:
            self.canal.sock.settimeout(60)
            saludo = P.saludo_anfitrion(self.canal, self.srv.identidad, self.cfg["id"],
                                        self.cfg["nombre"], self.cfg.sal, self.srv.claves_validas())
            self.nombre_visor, self.id_visor, self.modo = saludo.nombre_visor, saludo.id_visor, saludo.modo
            self.token_presentado = saludo.token_reconexion
            if self.srv.sesion_ocupada(self):
                saludo.rechazar("El equipo ya tiene una sesión activa")
                auditar("conexion_rechazada", origen=self.origen, visor=self.nombre_visor,
                        id_visor=self.id_visor, motivo="ocupado")
                self._cerrar_sin_sesion(False)
                return
            reservado = True
            aceptar, motivo, permisos = self.srv.decidir(self)
            if not aceptar:
                saludo.rechazar(motivo)
                auditar("conexion_rechazada", origen=self.origen, visor=self.nombre_visor,
                        id_visor=self.id_visor, motivo=motivo, modo=self.modo)
                self._cerrar_sin_sesion(True)
                return
            self.permisos = dict(permisos)
            self.monitores = self._leer_monitores()
            saludo.aceptar({"monitores": [{"w": m["width"], "h": m["height"]} for m in self.monitores],
                            "permisos": self.permisos, "version": VERSION,
                            "reconexion": P.b64(self.token_reconexion)})
        except P.ErrorAutenticacion:
            self.srv.fallo_password(self.origen)
            auditar("contrasena_incorrecta", origen=self.origen, visor=self.nombre_visor)
            time.sleep(2)
            self._cerrar_sin_sesion(reservado)
            return
        except (P.ErrorProtocolo, OSError) as e:
            log.info("Saludo fallido desde %s: %s", self.origen, e)
            self._cerrar_sin_sesion(reservado)
            return
        except Exception:
            log.exception("Error inesperado en el saludo con %s", self.origen)
            self._cerrar_sin_sesion(reservado)
            return
        self._sesion()

    def _cerrar_sin_sesion(self, reservado):
        if reservado:
            self.srv.liberar(self)
        self.canal.cerrar_suave()

    def _leer_monitores(self):
        try:
            cap = self.fabrica_captura()
            try:
                mons = cap.monitores()
            finally:
                cap.cerrar()
            return mons if len(mons) >= 2 else MONITOR_POR_DEFECTO
        except Exception:
            log.warning("No se pudieron leer los monitores (¿pantalla bloqueada?)", exc_info=True)
            return MONITOR_POR_DEFECTO

    def _sesion(self):
        self.activo = True
        self.inicio = time.time()
        self.canal.sock.settimeout(30)
        auditar("sesion_inicio", origen=self.origen, visor=self.nombre_visor,
                id_visor=self.id_visor, modo=self.modo, permisos=self.permisos)
        self.srv.sesion_iniciada(self)
        threading.Thread(target=self._bucle_video, daemon=True, name="video").start()
        try:
            self._bucle_recepcion()
        except P.ConexionCerrada as e:
            if not self.motivo_fin:
                self.corte_de_red = True
            self.motivo_fin = self.motivo_fin or str(e) or "El visor se desconectó"
        except socket.timeout:
            self.corte_de_red = True
            self.motivo_fin = "Se perdió la conexión (sin respuesta)"
        except (P.ErrorProtocolo, OSError, struct.error, ValueError) as e:
            if not self.motivo_fin:
                self.corte_de_red = True
            self.motivo_fin = self.motivo_fin or f"Error de conexión: {e}"
        except Exception:
            log.exception("Error inesperado en la sesión")
            self.motivo_fin = "Error interno (ver registro)"
        finally:
            self.terminar(self.motivo_fin or "Sesión finalizada")

    def terminar(self, motivo="Sesión finalizada", avisar=True, reconectar=False):
        """reconectar=True le indica al visor que vuelva a conectarse solo
        (por ejemplo, cuando este equipo se reinicia como administrador)."""
        with self._lock:
            if self._terminado:
                return
            self._terminado = True
            if reconectar:
                self.corte_de_red = True
            era_activa = self.activo
            self.activo = False
            self.motivo_fin = motivo
        self._soltar_todo()
        if avisar and era_activa:
            try:
                self.canal.enviar_json(P.T_SALIR, {"motivo": motivo, "reconectar": reconectar})
            except Exception:
                pass
            # cierre ordenado en segundo plano: en Windows un cierre de golpe puede
            # borrar el aviso de fin y el otro lo tomaría como un corte de red
            threading.Thread(target=self.canal.cerrar_suave, args=(1.5,), daemon=True,
                             name="cierre").start()
        else:
            self.canal.cerrar()
        self._gen_bajada += 1
        self._cerrar_archivo(borrar=True)
        self._adaptador.cerrar()
        if era_activa:
            dur = int(time.time() - (self.inicio or time.time()))
            auditar("sesion_fin", origen=self.origen, visor=self.nombre_visor, id_visor=self.id_visor,
                    motivo=motivo, duracion_s=dur, bytes_enviados=self.canal.bytes_tx,
                    bytes_recibidos=self.canal.bytes_rx)
            self.srv.sesion_terminada(self, motivo)

    # ================================================================ permisos
    def cambiar_permisos(self, **cambios):
        for k, v in cambios.items():
            if k in self.permisos:
                self.permisos[k] = bool(v)
        if not self.permisos["control"]:
            self._soltar_todo()
        auditar("permisos_cambiados", visor=self.nombre_visor, permisos=self.permisos)
        try:
            self.canal.enviar_json(P.T_PERMISOS, self.permisos)
        except Exception:
            pass

    # ================================================================ video
    def _bucle_video(self):
        """Captura, achica, comprime y envía. Nunca se cae: si algo falla, lo
        registra, reinicia lo necesario y sigue (y avisa al visor)."""
        mantener_despierto(True)
        cap, cod, esc, version = None, Codificador(), Escalador(), -1
        ultimo_envio, ultimo_cursor = 0.0, None
        tiempos = {"captura": 0.0, "prep": 0.0}
        ultima_estad = 0.0                    # la primera sale con la primera imagen
        captura_ok, errores_seguidos = True, 0
        try:
            while self.activo:
                if not self._adaptador.esperar_turno(1.0):
                    self._latido_si_hace_falta(ultimo_envio)
                    continue
                if not self.activo:
                    break
                self._revisar_inactividad()
                self._revisar_bloqueo()
                inicio = time.monotonic()
                with self._lock:
                    prm = dict(self.params)
                    if version != self._version_params:
                        version = self._version_params
                        cod.reiniciar()
                        esc.reiniciar()
                auto = prm["calidad"] == 0
                calidad = self._adaptador.calidad if auto else prm["calidad"]
                fps = self._adaptador.fps if auto else prm["fps"]
                try:
                    if cap is None:
                        cap = self.fabrica_captura()
                        mons = cap.monitores()
                        if len(mons) >= 2:
                            self.monitores = mons
                    img = cap.capturar(prm["monitor"])
                except Exception:
                    # pantalla bloqueada, ventana de UAC, monitor apagado...: se reintenta,
                    # pero el visor sigue recibiendo señales de vida (si no, se cortaría)
                    log.debug("Captura fallida (pantalla protegida); reintento", exc_info=True)
                    if cap:
                        cap.cerrar()
                    cap = None
                    if captura_ok:
                        captura_ok = False
                        self._enviar_estadisticas(tiempos, captura_ok)
                    ultimo_envio = self._latido_si_hace_falta(ultimo_envio)
                    time.sleep(0.5)
                    continue
                t_cap = time.monotonic() - inicio
                try:
                    img = esc.escalar(img, prm["max_w"], prm["max_h"])
                    rects, completo = cod.codificar(img, calidad)
                    cursor = self._cursor_normalizado(prm["monitor"])
                except Exception:
                    errores_seguidos += 1
                    log.exception("Error preparando la imagen (%s seguidos); se reinicia", errores_seguidos)
                    cod.reiniciar()
                    esc.reiniciar()
                    if cap:
                        cap.cerrar()
                    cap = None
                    time.sleep(min(2.0, 0.1 * errores_seguidos))
                    continue
                errores_seguidos = 0
                if not captura_ok:
                    captura_ok = True
                    self._enviar_estadisticas(tiempos, captura_ok)
                ahora = time.monotonic()
                tiempos["captura"] = 0.9 * tiempos["captura"] + 0.1 * t_cap
                tiempos["prep"] = 0.9 * tiempos["prep"] + 0.1 * (ahora - inicio - t_cap)
                if ahora - ultima_estad >= 2.0:
                    ultima_estad = ahora
                    self._enviar_estadisticas(tiempos, captura_ok)
                if not rects and cursor == ultimo_cursor and ahora - ultimo_envio < LATIDO_CADA:
                    self._esperar(1.0 / max(1, fps))
                    continue
                cuadro = empaquetar_cuadro(img.width, img.height, rects, completo, cursor)
                # se anota ANTES de enviar: si la confirmación llegara antes de anotarlo,
                # la demora medida quedaría corrida para siempre (y bajaría la calidad sola)
                self._adaptador.enviado(len(cuadro))
                try:
                    self.canal.enviar(P.T_CUADRO, cuadro)
                except (OSError, P.ErrorProtocolo):
                    if self.activo:
                        self.corte_de_red = True
                    self.terminar("Se perdió la conexión", avisar=False)
                    break
                self.cuadros += 1
                ultimo_envio, ultimo_cursor = ahora, cursor
                self._esperar(1.0 / max(1, fps) - (time.monotonic() - inicio))
        except Exception:
            log.exception("Error inesperado en el envío de imagen")
            self.terminar("Error interno al enviar la imagen (ver registro)", reconectar=True)
        finally:
            if cap:
                cap.cerrar()
            mantener_despierto(False)

    def _latido_si_hace_falta(self, ultimo_envio):
        ahora = time.monotonic()
        if ahora - ultimo_envio >= LATIDO_CADA:
            try:
                self.canal.enviar(P.T_LATIDO)
            except (OSError, P.ErrorProtocolo):
                pass
            return ahora
        return ultimo_envio

    def _enviar_estadisticas(self, tiempos, captura_ok):
        datos = dict(self._adaptador.estado(), captura_ms=round(tiempos["captura"] * 1000, 1),
                     prep_ms=round(tiempos["prep"] * 1000, 1), captura_ok=captura_ok, cuadros=self.cuadros)
        self.estadisticas = datos
        try:
            self.canal.enviar_json(P.T_ESTADISTICAS, datos)
        except (OSError, P.ErrorProtocolo):
            pass
        if time.monotonic() - self._ultimo_registro_estad >= 60:
            self._ultimo_registro_estad = time.monotonic()
            log.info("Sesión (equipo controlado): %s", datos)

    def _esperar(self, segundos):
        """Espera hasta el próximo cuadro, pero si el visor mueve el mouse o hace
        clic, captura enseguida (para que la respuesta se vea sin demora)."""
        if segundos > 0:
            self._despertar.wait(segundos)
        self._despertar.clear()

    def _revisar_inactividad(self):
        minutos = self.cfg["inactividad_min"]
        if minutos and self.activo and time.monotonic() - self._ultima_entrada > minutos * 60:
            self._ultima_entrada = time.monotonic()
            threading.Thread(target=self.terminar, args=(f"Cerrada por {minutos} min sin actividad",),
                             daemon=True).start()

    def _revisar_bloqueo(self, cada=0.5):
        """Avisa (una vez por cambio) si Windows está descartando el control porque
        la ventana activa es de un programa abierto como administrador."""
        ahora = time.monotonic()
        if ahora - self._ultima_revision < cada:
            return
        self._ultima_revision = ahora
        try:
            bloqueada = bool(self.entrada.ventana_elevada())
        except Exception:
            bloqueada = False
        if bloqueada == self.bloqueada:
            return
        self.bloqueada = bloqueada
        if bloqueada:
            auditar("control_bloqueado_por_windows", visor=self.nombre_visor)
        try:
            self.canal.enviar_json(P.T_AVISO, {"bloqueado": bloqueada})
        except Exception:
            pass
        self.srv.bloqueo_cambiado(self, bloqueada)

    def _geom(self, indice):
        mons = self.monitores
        if not 0 <= indice < len(mons):
            indice = 1 if len(mons) > 1 else 0
        return mons[indice]

    def _cursor_normalizado(self, indice):
        pos = self.entrada.cursor()
        g = self._geom(indice)
        if not pos:
            return None
        x, y = pos
        if not (g["left"] <= x < g["left"] + g["width"] and g["top"] <= y < g["top"] + g["height"]):
            return None
        return (int((x - g["left"]) * 65534 / max(1, g["width"] - 1)),
                int((y - g["top"]) * 65534 / max(1, g["height"] - 1)))

    def _a_pantalla(self, nx, ny):
        with self._lock:
            indice = self.params["monitor"]
        g = self._geom(indice)
        return (g["left"] + round(nx * (g["width"] - 1) / 65535),
                g["top"] + round(ny * (g["height"] - 1) / 65535))

    # ================================================================ recepción
    def _bucle_recepcion(self):
        while self.activo:
            tipo, datos = self.canal.recibir()
            if tipo in (P.T_MOV, P.T_BOTON, P.T_RUEDA, P.T_TECLA):
                self._ultima_entrada = time.monotonic()
                if self.permisos["control"]:
                    self._revisar_bloqueo()
                    self._entrada(tipo, datos)
                    if tipo != P.T_MOV:
                        self._despertar.set()
            elif tipo == P.T_BLOQUEOS:
                if self.permisos["control"]:
                    self._igualar_bloqueos(P.cargar_json(datos))
            elif tipo == P.T_ACK:
                n = struct.unpack("!H", datos)[0] if len(datos) == 2 else 1
                self._adaptador.confirmados(n)
            elif tipo == P.T_PARAMS:
                self._fijar_params(P.cargar_json(datos))
            elif tipo == P.T_PORTAPAPELES:
                if self.permisos["portapapeles"] and len(datos) <= 1_000_000:
                    self.srv.poner_portapapeles(datos.decode("utf-8", "replace"))
            elif tipo == P.T_ARCH_INICIO:
                self._archivo_inicio(P.cargar_json(datos))
            elif tipo == P.T_ARCH_DATOS:
                self._archivo_datos(datos)
            elif tipo == P.T_ARCH_FIN:
                self._archivo_fin(P.cargar_json(datos))
            elif tipo in (P.T_LISTAR, P.T_MKDIR):
                # en otro hilo: una carpeta grande no frena el mouse ni el teclado
                funcion = self._fs_listar if tipo == P.T_LISTAR else self._fs_mkdir
                info = P.cargar_json(datos)
                if self._cupo_carpetas.acquire(blocking=False):
                    threading.Thread(target=self._con_cupo, args=(funcion, info), daemon=True,
                                     name="anfitrion-carpetas").start()
                else:
                    self._fs_listar({"ruta": "", "pedido": info.get("pedido")},
                                    "El equipo remoto todavía está leyendo otras carpetas; probá de nuevo")
            elif tipo == P.T_BAJAR:
                self._fs_bajar(P.cargar_json(datos))
            elif tipo == P.T_BAJ_CANCELAR:
                self._gen_bajada += 1
            elif tipo == P.T_SALIR:
                motivo = str(P.cargar_json(datos).get("motivo", ""))[:200]
                self.motivo_fin = motivo or f"{self.nombre_visor} cerró la sesión"
                raise P.ConexionCerrada(self.motivo_fin)
            elif tipo == P.T_LATIDO:
                pass
            else:
                log.debug("Mensaje desconocido %r ignorado", tipo)

    def _entrada(self, tipo, datos):
        if tipo == P.T_MOV:
            self.entrada.mover(*self._a_pantalla(*struct.unpack("!HH", datos)))
        elif tipo == P.T_BOTON:
            boton, abajo, nx, ny = struct.unpack("!BBHH", datos)
            if boton not in (1, 2, 3):
                return
            self.entrada.boton(boton, bool(abajo), *self._a_pantalla(nx, ny))
            (self._botones_abajo.add if abajo else self._botones_abajo.discard)(boton)
        elif tipo == P.T_RUEDA:
            delta, nx, ny = struct.unpack("!hHH", datos)
            self.entrada.rueda(delta, *self._a_pantalla(nx, ny))
        elif tipo == P.T_TECLA:
            vk, abajo = struct.unpack("!HB", datos)
            if 0 < vk < 256:
                self.entrada.tecla(vk, bool(abajo))
                (self._teclas_abajo.add if abajo else self._teclas_abajo.discard)(vk)

    def _igualar_bloqueos(self, deseado: dict):
        """Deja Bloq Mayús, Bloq Num y Bloq Despl como los tiene el que controla:
        así no se desfasan (y no queda todo en mayúscula sin poder sacarlo)."""
        for nombre, vk in BLOQUEOS.items():
            if nombre not in deseado or not hasattr(self.entrada, "bloqueo"):
                continue
            try:
                if bool(deseado[nombre]) != self.entrada.bloqueo(vk):
                    self.entrada.tecla(vk, True)
                    self.entrada.tecla(vk, False)
            except Exception:
                log.debug("no se pudo igualar %s", nombre, exc_info=True)

    def _fijar_params(self, nuevos: dict):
        try:
            with self._lock:
                p = dict(self.params)
                if "monitor" in nuevos:
                    p["monitor"] = max(0, min(16, int(nuevos["monitor"])))
                if "max_w" in nuevos:
                    p["max_w"] = max(64, min(8192, int(nuevos["max_w"])))
                if "max_h" in nuevos:
                    p["max_h"] = max(64, min(8192, int(nuevos["max_h"])))
                if "calidad" in nuevos:
                    c = int(nuevos["calidad"])
                    p["calidad"] = 0 if c == 0 else max(20, min(95, c))
                if "fps" in nuevos:
                    p["fps"] = max(1, min(60, int(nuevos["fps"])))
                if p != self.params:
                    self.params = p
                    self._version_params += 1
        except (TypeError, ValueError):
            log.debug("Parámetros inválidos ignorados: %r", nuevos)

    def _soltar_todo(self):
        for vk in list(self._teclas_abajo):
            try:
                self.entrada.tecla(vk, False)
            except Exception:
                log.debug("No se pudo soltar la tecla %s", vk, exc_info=True)
        self._teclas_abajo.clear()
        for b in list(self._botones_abajo):
            try:
                self.entrada.boton(b, False, *(self.entrada.cursor() or (0, 0)))
            except Exception:
                log.debug("No se pudo soltar el botón %s", b, exc_info=True)
        self._botones_abajo.clear()

    # ================================================================ archivos
    def _responder_archivo(self, ok, mensaje):
        try:
            self.canal.enviar_json(P.T_ARCH_RESULT, {"ok": ok, "mensaje": mensaje})
        except Exception:
            pass

    def _archivo_inicio(self, info):
        self._cerrar_archivo(borrar=True)
        if not self.permisos["archivos"]:
            self._responder_archivo(False, "El equipo remoto no permite recibir archivos")
            return
        try:
            tam = int(info.get("tam", -1))
        except (TypeError, ValueError):
            tam = -1
        limite = int(self.cfg["max_archivo_mb"]) * 1024 * 1024
        nombre = nombre_seguro(str(info.get("nombre", "archivo")))
        if not 0 <= tam <= limite:
            self._responder_archivo(False, f"{nombre}: supera el máximo permitido "
                                           f"({self.cfg['max_archivo_mb']} MB)")
            return
        try:
            carpeta = carpeta_recibidos()
            elegida = str(info.get("carpeta") or "")
            if elegida:
                prohibido = A.motivo_prohibido(elegida, escribir=True)
                if prohibido:
                    self._responder_archivo(False, f"{nombre}: {prohibido}")
                    auditar("archivo_rechazado", visor=self.nombre_visor, carpeta=elegida[:300], motivo=prohibido)
                    return
                elegida = os.path.abspath(elegida)
                if not os.path.isdir(elegida):
                    self._responder_archivo(False, f"{nombre}: la carpeta de destino ya no existe")
                    return
                carpeta = elegida
            if espacio_libre(carpeta) < tam + 200 * 1024 * 1024:
                self._responder_archivo(False, f"{nombre}: no hay espacio suficiente en el equipo remoto")
                return
            ruta = ruta_libre(carpeta, nombre)
            self._archivo = {"f": open(ruta, "xb"), "ruta": ruta, "tam": tam, "rec": 0,
                             "sha": hashlib.sha256(), "nombre": nombre}
        except OSError as e:
            self._responder_archivo(False, f"No se pudo guardar {nombre}: {e.strerror or e}")

    def _archivo_datos(self, datos):
        a = self._archivo
        if not a:
            return
        if a["rec"] + len(datos) > a["tam"]:
            self._cerrar_archivo(borrar=True)
            self._responder_archivo(False, f"{a['nombre']}: llegaron más datos de los anunciados")
            return
        try:
            a["f"].write(datos)
            a["sha"].update(datos)
            a["rec"] += len(datos)
        except OSError as e:
            self._cerrar_archivo(borrar=True)
            self._responder_archivo(False, f"Error al escribir {a['nombre']}: {e.strerror or e}")

    def _archivo_fin(self, info):
        a = self._archivo
        if not a:
            return
        if info.get("cancelado"):
            self._cerrar_archivo(borrar=True)
            self._responder_archivo(False, f"{a['nombre']}: envío cancelado")
            return
        self._cerrar_archivo(borrar=False)
        digest = a["sha"].hexdigest()
        if a["rec"] != a["tam"] or info.get("sha256") != digest:
            try:
                os.remove(a["ruta"])
            except OSError:
                pass
            self._responder_archivo(False, f"{a['nombre']}: llegó incompleto o dañado")
            return
        marcar_como_de_otro_equipo(a["ruta"])
        auditar("archivo_recibido", visor=self.nombre_visor, archivo=a["ruta"],
                bytes=a["tam"], sha256=digest)
        self._responder_archivo(True, os.path.basename(a["ruta"]))
        self.srv.archivo_recibido(a["ruta"])

    # ================================================================ carpetas y bajadas
    def _sin_permiso_archivos(self, pedido, tipo=P.T_LISTA):
        if self.permisos["archivos"]:
            return False
        try:
            self.canal.enviar_json(tipo, {"pedido": pedido, "ruta": "", "padre": None, "entradas": [],
                                          "error": "El equipo remoto no permite transferir archivos"})
        except Exception:
            pass
        return True

    def _con_cupo(self, funcion, info):
        try:
            funcion(info)
        finally:
            self._cupo_carpetas.release()

    def _fs_listar(self, info, error=""):
        pedido = info.get("pedido")
        if self._sin_permiso_archivos(pedido):
            return
        ruta = str(info.get("ruta") or "")
        prohibido = A.motivo_prohibido(ruta)
        if prohibido:
            r = {"ruta": "", "padre": None, "entradas": A.raices(), "error": prohibido}
        else:
            r = A.listar(ruta)
        r["pedido"] = pedido
        if error:
            r["error"] = error
        try:
            self.canal.enviar_json(P.T_LISTA, r)
        except Exception:
            pass

    def _fs_mkdir(self, info):
        if self._sin_permiso_archivos(info.get("pedido")):
            return
        ruta = str(info.get("ruta") or "")
        error = A.motivo_prohibido(ruta, escribir=True) or A.crear_carpeta(ruta, str(info.get("nombre") or ""))
        if not error:
            auditar("carpeta_creada", visor=self.nombre_visor,
                    carpeta=os.path.join(ruta, A.nombre_seguro(str(info.get("nombre")))))
        self._fs_listar({"ruta": ruta, "pedido": info.get("pedido")}, error)

    def _fs_bajar(self, info):
        """El visor pide un archivo de este equipo: se manda en otro hilo, así la
        imagen y el control siguen andando mientras tanto."""
        pedido = info.get("pedido")
        if self._sin_permiso_archivos(pedido, P.T_BAJ_INICIO):
            return
        self._gen_bajada += 1                           # corta una bajada anterior, si había
        gen, anterior = self._gen_bajada, self._hilo_bajada

        def correr():
            if anterior is not None and anterior.is_alive():
                anterior.join(5)                        # (en este hilo: la recepción no se frena)
            if gen == self._gen_bajada:
                self._mandar_archivo(str(info.get("ruta") or ""), pedido, gen)
        self._hilo_bajada = threading.Thread(target=correr, daemon=True, name="anfitrion-bajada")
        self._hilo_bajada.start()

    def _mandar_archivo(self, ruta, pedido, gen=None):
        nombre = os.path.basename(ruta) or "archivo"
        gen = self._gen_bajada if gen is None else gen
        try:
            prohibido = A.motivo_prohibido(ruta)
            if prohibido:
                auditar("archivo_rechazado", visor=self.nombre_visor, archivo=ruta[:300], motivo=prohibido)
                raise OSError(prohibido)
            ruta = os.path.abspath(ruta)
            if not os.path.isfile(ruta):
                raise OSError(f"{nombre} no existe o es una carpeta")
            tam = os.path.getsize(ruta)
            sha = hashlib.sha256()
            with open(ruta, "rb") as f:
                self.canal.enviar_json(P.T_BAJ_INICIO, {"pedido": pedido, "nombre": nombre, "tam": tam})
                enviado = 0
                while enviado < tam:
                    if gen != self._gen_bajada or not self.activo:
                        return
                    trozo = f.read(min(TROZO_BAJADA, tam - enviado))
                    if not trozo:
                        break
                    sha.update(trozo)
                    self.canal.enviar(P.T_BAJ_DATOS, trozo)
                    enviado += len(trozo)
            self.canal.enviar_json(P.T_BAJ_FIN, {"pedido": pedido, "sha256": sha.hexdigest()})
            auditar("archivo_enviado_al_visor", visor=self.nombre_visor, archivo=ruta, bytes=tam,
                    sha256=sha.hexdigest())
        except OSError as e:
            try:
                self.canal.enviar_json(P.T_BAJ_INICIO, {"pedido": pedido, "nombre": nombre,
                                                        "error": f"No se pudo leer {nombre}: {e.strerror or e}"})
            except Exception:
                pass
        except Exception:
            log.debug("Bajada interrumpida", exc_info=True)

    def _cerrar_archivo(self, borrar):
        a, self._archivo = self._archivo, None
        if a:
            try:
                a["f"].close()
            except OSError:
                pass
            if borrar:
                try:
                    os.remove(a["ruta"])
                except OSError:
                    pass
