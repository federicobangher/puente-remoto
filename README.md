# Puente Remoto

Control remoto seguro de PCs con Windows, como AnyDesk o TeamViewer, con cifrado de punta a punta.

**[⬇ Descargar la última versión](https://github.com/federicobangher/puente-remoto/releases/latest)**: bajá `PuenteRemoto-X.Y.Z.7z` (o `.zip`), descomprimilo y ejecutá `INSTALAR.bat`.
¿Querés usarlo sin instalar? Bajá `PuenteRemoto-X.Y.Z-portable.zip` y abrí `PuenteRemoto.exe`.

## Qué hace

- Conexión por **ID y contraseña**, en la red local o por internet a través de un servidor intermediario propio (por ejemplo una Raspberry Pi).
- El que es controlado **acepta** cada conexión, elige los **permisos** (mouse y teclado, portapapeles, archivos) y ve siempre un **cartel rojo** para cortar.
- Varios monitores, calidad automática, pantalla completa, envío de archivos, portapapeles, capturas.
- **Ícono junto al reloj**, reconexión automática y aviso cuando Windows bloquea ventanas de administrador.
- **Se actualiza solo** desde este repositorio y se puede **desinstalar** desde el programa.

## Seguridad

| | |
|---|---|
| Cifrado | AES-256-GCM de punta a punta, claves X25519 nuevas en cada sesión |
| Contraseñas | SPAKE2: nunca viajan y no se pueden atacar con diccionario |
| Identidad | Ed25519 por equipo, huella visible y aviso si cambia |
| En disco | Secretos protegidos con DPAPI de Windows |
| Auditoría | Historial con cadena de hashes (detecta alteraciones) |
| Empresa | Política administrada en `%ProgramData%\PuenteRemoto\politica.json` |
| Dependencias | Versiones exactas con hash SHA-256 |
| Actualizaciones | Firmadas por el autor (RSA-3072, clave fuera de GitHub) |

Detalle completo en [`INFORME_AUDITORIA.txt`](INFORME_AUDITORIA.txt) y [`LEEME.txt`](LEEME.txt).

## Cómo se publica una versión (para el autor)

1. Se sube a `main` una versión nueva (`app/puente/__init__.py` → `VERSION`).
2. GitHub la prueba en **Linux** (con interfaz) y en **Windows real** (DPAPI, hashes, sintaxis de los guiones, firma), arma la versión **portable** y la **publica** con sus SHA-256 ([`publicar.yml`](.github/workflows/publicar.yml)).
3. En tu PC, doble clic en **`Firmar.cmd`**: firma la versión con tu clave (que nunca sale de tu PC). Desde ese momento los equipos se actualizan solos.

La primera vez, `Firmar.cmd` crea la clave (te pide una contraseña), guarda un respaldo para un pendrive y agrega la clave pública a [`app/puente/claves_de_firma.txt`](app/puente/claves_de_firma.txt). Mientras no haya ninguna clave, las versiones se instalan comprobando sólo el SHA-256 publicado.

## Estructura

```
app/               el programa (Python 3.12 a 3.15)
instalador/        instalar, desinstalar y armar la versión portable
servidor_relay/    servidor intermediario para internet (Raspberry Pi / Linux)
pruebas/           pruebas automáticas y de la interfaz
herramientas/      empaquetado y firma de versiones
```

---
Herramienta creada por Federico Bangher. Todos los derechos reservados.
