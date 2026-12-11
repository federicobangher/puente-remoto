"""Puente Remoto — punto de entrada.

Herramienta creada por Federico Bangher.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from puente import plataforma  # noqa: E402

plataforma.activar_dpi()       # antes de crear cualquier ventana

from puente.ui.principal import main  # noqa: E402

if __name__ == "__main__":
    main()
