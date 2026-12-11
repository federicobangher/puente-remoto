"""Arma las entregas de una versión de Puente Remoto (lo usa GitHub al publicar).

    python herramientas/empaquetar.py [--salida dist]

Crea en la carpeta de salida:
    PuenteRemoto-X.Y.Z.zip  y  PuenteRemoto-X.Y.Z.7z   (instalable: INSTALAR.bat)
    <archivo>.sha256                                    (los comprueba la actualización)
    notas.md                                            (las novedades de CAMBIOS.txt)

Herramienta creada por Federico Bangher
"""
import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import zipfile

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INCLUIR = ["INSTALAR.bat", "CREAR_EXE_PORTABLE.bat", "LEEME.txt", "CAMBIOS.txt", "INFORME_AUDITORIA.txt",
           "politica_ejemplo.json", "app", "instalador", "servidor_relay", "pruebas"]
TEXTO_WINDOWS = (".bat", ".cmd", ".ps1")
TEXTO_BOM = (".ps1",)


def version() -> str:
    with open(os.path.join(RAIZ, "app", "puente", "__init__.py"), encoding="utf-8") as f:
        m = re.search(r'^VERSION = "(\d+\.\d+\.\d+)"', f.read(), re.M)
    if not m:
        sys.exit("No se encontró VERSION en app/puente/__init__.py")
    return m.group(1)


def notas(v: str) -> str:
    """La sección de esta versión en CAMBIOS.txt."""
    with open(os.path.join(RAIZ, "CAMBIOS.txt"), encoding="utf-8-sig") as f:
        lineas = f.read().replace("\r\n", "\n").split("\n")
    salida, dentro = [], False
    for l in lineas:
        if re.match(r"^\d+\.\d+\.\d+\s", l):
            if dentro:
                break
            dentro = l.startswith(v + " ")
        if dentro:
            salida.append(l)
    cuerpo = "\n".join(salida).strip() or f"Puente Remoto {v}"
    return (f"{cuerpo}\n\n---\n**Instalar:** descargá `PuenteRemoto-{v}.7z` (o `.zip`), descomprimilo y ejecutá "
            f"`INSTALAR.bat`. Los equipos que ya lo tienen se actualizan solos cuando la versión está firmada.\n\n"
            f"Herramienta creada por Federico Bangher\n")


def normalizar(ruta: str):
    ext = os.path.splitext(ruta)[1].lower()
    if ext not in TEXTO_WINDOWS:
        return
    with open(ruta, "rb") as f:
        datos = f.read()
    texto = datos.decode("utf-8-sig").replace("\r\n", "\n").replace("\n", "\r\n")
    with open(ruta, "w", encoding="utf-8-sig" if ext in TEXTO_BOM else "utf-8", newline="") as f:
        f.write(texto)


def sha256(ruta: str) -> str:
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--salida", default=os.path.join(RAIZ, "dist"))
    args = p.parse_args()
    v = version()
    salida = os.path.abspath(args.salida)
    carpeta = f"PuenteRemoto_v{v}"
    trabajo = os.path.join(salida, "_armado")
    shutil.rmtree(trabajo, ignore_errors=True)
    destino = os.path.join(trabajo, carpeta)
    os.makedirs(destino)
    for nombre in INCLUIR:
        origen = os.path.join(RAIZ, nombre)
        if os.path.isdir(origen):
            shutil.copytree(origen, os.path.join(destino, nombre),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "ids_registrados.json"))
        elif os.path.exists(origen):
            shutil.copy2(origen, destino)
        else:
            sys.exit(f"Falta {nombre}")
    for raiz, _d, archivos in os.walk(destino):
        for a in archivos:
            normalizar(os.path.join(raiz, a))

    base = os.path.join(salida, f"PuenteRemoto-{v}")
    zip_ruta = base + ".zip"
    with zipfile.ZipFile(zip_ruta, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for raiz, _d, archivos in os.walk(trabajo):
            for a in sorted(archivos):
                completo = os.path.join(raiz, a)
                z.write(completo, os.path.relpath(completo, trabajo))
    entregas = [zip_ruta]
    siete = shutil.which("7z") or shutil.which("7za")
    if siete:
        subprocess.run([siete, "a", "-t7z", "-mx=9", base + ".7z", carpeta], cwd=trabajo, check=True,
                       stdout=subprocess.DEVNULL)
        entregas.append(base + ".7z")
    else:
        try:
            import py7zr
            with py7zr.SevenZipFile(base + ".7z", "w") as z:
                z.writeall(destino, carpeta)
            entregas.append(base + ".7z")
        except ImportError:
            print("Aviso: no hay 7z ni py7zr; sólo se arma el .zip")
    for e in entregas:
        with open(e + ".sha256", "w", encoding="ascii", newline="\n") as f:
            f.write(f"{sha256(e)}  {os.path.basename(e)}\n")
        print(f"{os.path.basename(e)}  {sha256(e)}")
    with open(os.path.join(salida, "notas.md"), "w", encoding="utf-8") as f:
        f.write(notas(v))
    shutil.rmtree(trabajo, ignore_errors=True)
    print(f"Versión {v} lista en {salida}")


if __name__ == "__main__":
    main()
