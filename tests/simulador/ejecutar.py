"""Ejecución de un script de SSEEdit con el intérprete real y el modelo en Python."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from .modelo import Motor

TABLA = json.loads((Path(__file__).parent / "funciones.json").read_text(encoding="utf-8"))


def host() -> Path | None:
    ruta = os.environ.get("XEDIT_SIM_HOST")
    return Path(ruta) if ruta else None


def _registro() -> str:
    """Lista de funciones para el ejecutable; -1 acepta una cantidad variable."""
    lineas = []
    for nombre, aridades in TABLA["funciones"].items():
        aridad = aridades[0] if len(aridades) == 1 else -1
        lineas.append(f"{nombre} {aridad}")
    lineas += [f"{nombre} ={valor}" for nombre, valor in TABLA["constantes"].items()]
    return "\n".join(lineas) + "\n"


def ejecutar(codigo: str, motor: Motor, limite: float = 60) -> dict:
    """Correr ``Initialize``. Devuelve el mensaje final del ejecutable."""
    ejecutable = host()
    assert ejecutable, "falta XEDIT_SIM_HOST"
    with tempfile.TemporaryDirectory() as carpeta:
        script = Path(carpeta) / "XBTask.pas"
        script.write_text(codigo, encoding="ascii")
        funciones = Path(carpeta) / "funciones.txt"
        funciones.write_text(_registro(), encoding="ascii")
        with subprocess.Popen(
            [str(ejecutable), str(script), str(funciones)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        ) as proceso:
            assert proceso.stdin and proceso.stdout
            try:
                for linea in proceso.stdout:
                    mensaje = json.loads(linea)
                    if "f" not in mensaje:
                        return mensaje
                    respuesta = motor.atender(mensaje)
                    proceso.stdin.write(json.dumps(respuesta) + "\n")
                    proceso.stdin.flush()
            finally:
                proceso.kill()
    return {"fatal": "el intérprete terminó sin respuesta"}


#: Pueden preceder a un paréntesis sin ser una llamada.
PALABRAS = frozenset("and div else if in mod not or then until while".split())


def expresiones(codigo: str) -> str:
    """Conservar el lugar de cada literal sin interpretar comillas de comentarios."""
    limpio = re.sub(
        r"'(?:''|[^'])*'|\{[^}]*\}|//[^\n]*|\(\*[\s\S]*?\*\)",
        lambda m: "''" if m[0].startswith("'") else " ",
        codigo,
    )
    # Una declaración puede separar grupos con punto y coma. No es una llamada.
    return re.sub(r"\b(?:function|procedure)\s+\w+\s*\([^)]*\)", " ", limpio, flags=re.I)


def llamadas(codigo: str) -> list[tuple[str, int]]:
    """Llamadas ``Nombre(args)`` del script con su cantidad de argumentos (sin literales)."""
    limpio = expresiones(codigo)
    halladas = []
    for m in re.finditer(r"(?<![.\w])([A-Za-z_]\w*)\s*\(", limpio):
        nivel, comas, i, vacio = 1, 0, m.end(), True
        while nivel and i < len(limpio):
            c = limpio[i]
            if c in "([":
                nivel += 1
            elif c in ")]":
                nivel -= 1
            elif c == "," and nivel == 1:
                comas += 1
            if nivel and not c.isspace():
                vacio = False
            i += 1
        if m.group(1).lower() not in PALABRAS:
            halladas.append((m.group(1), 0 if vacio else comas + 1))
    return halladas
