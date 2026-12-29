"""Compilar el intérprete de SSEEdit para usarlo en las pruebas (Linux, requiere fpc y git).

    python tests/simulador/construir.py <carpeta de salida> [--jvcl <clon existente>]

El código de JVCL no se incluye en este repositorio: se descarga la revisión exacta que usa
SSEEdit 4.1.5f y se adapta para Free Pascal. Al terminar imprime la ruta del ejecutable, que
se indica a las pruebas con la variable de entorno ``XEDIT_SIM_HOST``.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path

AQUI = Path(__file__).resolve().parent
REPOSITORIO = "https://github.com/ElminsterAU/jvcl.git"
REVISION = "16808338a8a8b8d2c07eefe088fe251679486a89"
UNIDADES = (
    "JvInterpreter_System",
    "JvInterpreter_Classes",
    "JvInterpreterParser",
    "JvInterpreterConst",
    "JvResources",
)


def _git(carpeta: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(carpeta), *args], check=True, capture_output=True
    ).stdout


def _descargar(destino: Path) -> Path:
    destino.mkdir(parents=True, exist_ok=True)
    if not (destino / ".git").exists():
        _git(destino, "init", "-q")
        _git(destino, "remote", "add", "origin", REPOSITORIO)
    _git(destino, "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", REVISION)
    return destino


def _comun(texto: str) -> str:
    return re.sub(r"CreateRes\(@(\w+)\)", r"Create(\1)", texto)


def _interprete(texto: str) -> str:
    """Quitar lo que depende de Windows: llamadas a DLL y métodos por RTTI."""
    texto = texto.replace("  {$IFDEF CPUX64}\n  System.Rtti,\n  {$ENDIF CPUX64}\n", "")
    # Free Pascal no implementa estos dos métodos de TCustomVariantType.
    texto = texto.replace("  SimplisticClear(V);", "  V.VType := varEmpty;")
    texto = texto.replace("  SimplisticCopy(Dest, Source, Indirect);", "  Dest := Source;")
    # Delphi evalúa primero el operando izquierdo; Free Pascal no lo garantiza y la pila de
    # expresiones depende de ese orden.
    texto, cambios = re.subn(
        r"Result := PopExp (\S+) Expression\(TTyp\)",
        r"begin Tmp := PopExp; Result := Tmp \1 Expression(TTyp) end",
        texto,
    )
    assert cambios == 13, cambios
    i = texto.index("function CallDllIns(")
    j = texto.index("function CallDll(const DllName", i)
    texto = (
        texto[:i]
        + "function CallDllIns(Ins: HINST; const FuncName: string; Args: TJvInterpreterArgs;\n"
        "  ParamDesc: TTypeArray; ResTyp: Word): Variant;\n"
        "begin\n  raise Exception.Create('no dll');\nend;\n\n" + texto[j:]
    )
    i = texto.index("  function DGetMethod: Boolean;")
    j = texto.index("\n  end;\n", i)
    return texto[:i] + "  function DGetMethod: Boolean;\n  begin\n    Result := False;" + texto[j:]


def _compilar(orden: list[str], cwd: Path) -> None:
    proceso = subprocess.run(orden, cwd=cwd, capture_output=True, text=True, errors="replace")
    if proceso.returncode:
        fallos = [x for x in proceso.stdout.splitlines() if "Error" in x or "Fatal" in x]
        raise SystemExit("\n".join(fallos[:30]) or proceso.stdout[-2000:] or proceso.stderr)


def _win64(src: Path, ppc: str, objetos: Path) -> list[str]:
    """Compilación cruzada desde Linux x86-64, con Free Pascal y sus fuentes 3.2.2."""
    rtl = src.resolve() / "rtl"
    paquetes = rtl.parent / "packages"
    unidades = objetos / "units"
    unidades.mkdir(exist_ok=True)
    base = [ppc, "-n", "-Twin64", "-O2", f"-Fu{unidades}"]
    flags = [*base, "-Ur", f"-FU{unidades}"]
    flags += [
        f"-Fi{rtl / d}"
        for d in (
            "inc",
            "x86_64",
            "objpas",
            "objpas/classes",
            "objpas/sysutils",
            "win",
            "win/wininc",
            "common",
        )
    ]
    flags += [f"-Fu{rtl / d}" for d in ("inc", "x86_64", "objpas", "win", "common", "charmaps")]
    win = rtl / "win64"
    for files in (["-Us", "-Sg", "system.pp"], ["buildrtl.pp"], ["../inc/uuchar.pp"]):
        _compilar([*flags, *files], win)
    objects = paquetes / "rtl-objpas" / "src"
    flags += [f"-Fu{objects / d}" for d in ("inc", "x86_64", "win", "common")]
    flags += [f"-Fi{objects}/inc", f"-Fu{paquetes}/fcl-base/src", f"-Fu{paquetes}/fcl-json/src"]
    for file in (objects / "inc" / "variants.pp", paquetes / "fcl-json" / "src" / "jsonparser.pp"):
        _compilar([*flags, str(file)], win)
    return base


def construir(
    salida: Path, jvcl: Path | None, win64_src: Path | None = None, ppc: str = "ppcx64"
) -> Path:
    if win64_src:
        salida = salida / "win64"
    fuentes, objetos = salida / "src", salida / "build"
    for carpeta in (fuentes, objetos):
        carpeta.mkdir(parents=True, exist_ok=True)
    jvcl = jvcl or _descargar(salida / "jvcl")

    def leer(unidad: str) -> str:
        crudo = _git(jvcl, "show", f"{REVISION}:jvcl/run/{unidad}.pas")
        return crudo.decode("cp1252").replace("\r\n", "\n")

    listo = {"JvInterpreter": _interprete(leer("JvInterpreter"))}
    for unidad in UNIDADES:
        texto = leer(unidad)
        if unidad == "JvResources":
            i = texto.rindex("RsDefaultFilter ")
            texto = texto[:i] + "RsDefaultFilterX " + texto[i + 16 :]
            texto = texto.replace("resourcestring", "const")
        if unidad == "JvInterpreter_System":
            texto = texto.replace("AI: array of Integer;", "AI: array of Int64;")
            if win64_src:
                # La ABI Win64 necesita desambiguar dos sobrecargas al recibir un Variant.
                for nombre in ("Round", "Trunc"):
                    texto = texto.replace(
                        f"{nombre}(Args.Values[0])", f"{nombre}(Extended(Args.Values[0]))"
                    )
        if unidad == "JvInterpreter_Classes":
            # Aquí MSWINDOWS y UNIX están definidos a la vez: queda solo una de las variantes.
            doble = (
                "  Value := O2V(TFileStream.Create(VarToStr(Args.Values[0]), Args.Values[1]));\n"
            )
            assert texto.count(doble) == 1
            texto = texto.replace(doble, "")
        listo[unidad] = texto
    for unidad, texto in listo.items():
        (fuentes / f"{unidad}.pas").write_text(_comun(texto), encoding="utf-8")
    orden = _win64(win64_src, ppc, objetos) if win64_src else ["fpc"]
    orden += ["-Mdelphiunicode", f"-Fu{AQUI / 'stub'}", f"-Fu{fuentes}"]
    orden += [f"-Fi{AQUI / 'stub'}", f"-FE{objetos}", f"-FU{objetos}", str(AQUI / "host.pas")]
    _compilar(orden, objetos)
    return objetos / ("host.exe" if win64_src else "host")


if __name__ == "__main__":
    analizador = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    analizador.add_argument("salida", type=Path)
    analizador.add_argument("--jvcl", type=Path)
    analizador.add_argument(
        "--win64-src", type=Path, help="Raíz de fpc-source 3.2.2 para compilar el host Win64"
    )
    analizador.add_argument(
        "--ppc", default="ppcx64", help="Compilador cruzado, solo con --win64-src"
    )
    opciones = analizador.parse_args()
    print(construir(opciones.salida.absolute(), opciones.jvcl, opciones.win64_src, opciones.ppc))
