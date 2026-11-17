#!/usr/bin/env python3
"""
Punto de entrada principal — Flappy Bird con Control de Cámara.

Uso:
    python main.py              Ejecutar el juego Flappy Bird
    python main.py gestures     Ejecutar el detector de gestos
    python main.py --debug      Mostrar también los logs internos (SDL, MediaPipe)
"""
import sys
import os
import subprocess

# Directorio raíz del proyecto
_ROOT = os.path.dirname(os.path.abspath(__file__))

# Scripts disponibles
_SCRIPTS = {
    "game":     os.path.join(_ROOT, "src", "game.py"),
    "gestures": os.path.join(_ROOT, "src", "gesture_detector.py"),
}

if __name__ == "__main__":
    # Determinar qué script ejecutar
    args = sys.argv[1:]
    target = "game"
    if args and args[0] in ("gestures", "gesture", "gestos"):
        target = "gestures"
        args = args[1:]

    script = _SCRIPTS[target]
    if not os.path.exists(script):
        print(f"ERROR: No se encontró {script}")
        sys.exit(1)

    try:
        sys.exit(subprocess.call([sys.executable, script, *args]))
    except KeyboardInterrupt:
        sys.exit(130)
