"""Modelo reducido de SSEEdit 4.1.5f: archivos, registros y elementos.

Reproduce las reglas del motor de las que dependen los scripts (comprobadas en el código
fuente): rutas por nombre, firma o posición; asignaciones silenciosas cuando la ruta no
existe; índice de EditorID; masters obligatorios para cada referencia; plugins ligeros;
primera entrada vacía al crear una lista; contadores automáticos. No es el motor.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ALTO, BAJO = 2**31 - 1, -(2**31)
SIN_TEXTO = "<Error: No strings file for lstring ID 0000ABCD>"


class ErrorMotor(Exception):
    """Excepción que el motor lanzaría dentro del script."""


# --------------------------------------------------------------------------- definiciones


@dataclass(frozen=True)
class Def:
    """Definición de un elemento: valor, estructura, estructura opcional (RStruct) o lista."""

    nombre: str
    clase: str  # valor | struct | rstruct | lista | registro
    firma: str = ""
    tipo: str = "texto"  # texto | entero | decimal | enum | flags | ref | lstring
    opciones: tuple[str, ...] = ()
    miembros: tuple["Def", ...] = ()
    entrada: "Def | None" = None
    ordenada: bool = False
    contador: str = ""
    firmas: tuple[str, ...] = ()
    obligatorio: bool = False


def valor(nombre, tipo="texto", firma="", opciones=(), firmas=(), obligatorio=False):
    return Def(
        nombre,
        "valor",
        firma,
        tipo,
        tuple(opciones),
        firmas=tuple(firmas),
        obligatorio=obligatorio,
    )


def estructura(nombre, miembros, firma="", obligatorio=False):
    return Def(nombre, "struct", firma, miembros=tuple(miembros), obligatorio=obligatorio)


def opcional(nombre, miembros):
    return Def(nombre, "rstruct", miembros=tuple(miembros))


def lista(nombre, entrada, firma="", ordenada=False, contador=""):
    return Def(nombre, "lista", firma, entrada=entrada, ordenada=ordenada, contador=contador)


EDID = valor("EDID - Editor ID", firma="EDID")
FULL = valor("FULL - Name", "lstring", "FULL")
CLAVES = (
    valor("KSIZ - Keyword Count", "entero", "KSIZ"),
    lista(
        "KWDA - Keywords",
        valor("Keyword", "ref", firmas=("KYWD",)),
        "KWDA",
        True,
        "KSIZ - Keyword Count",
    ),
)
ARTICULOS = lista(
    "Items",
    opcional(
        "Item",
        [
            estructura(
                "CNTO - Item",
                [valor("Item", "ref", firmas=("WEAP", "MISC")), valor("Count", "entero")],
                "CNTO",
                True,
            )
        ],
    ),
    ordenada=True,
    contador="COCT - Count",
)
POSICION = estructura(
    "DATA - Position/Rotation",
    [
        estructura(nombre, [valor(eje, "decimal") for eje in "XYZ"])
        for nombre in ("Position", "Rotation")
    ],
    "DATA",
)
ESQUEMA: dict[str, tuple[Def, ...]] = {
    "WEAP": (
        EDID,
        FULL,
        *CLAVES,
        valor("DESC - Description", "lstring", "DESC"),
        estructura(
            "DATA - Game Data",
            [valor("Value", "entero"), valor("Weight", "decimal"), valor("Damage", "entero")],
            "DATA",
            True,
        ),
        estructura(
            "DNAM - Data",
            [
                valor(
                    "Animation Type",
                    "enum",
                    opciones=(
                        "HandToHandMelee",
                        "OneHandSword",
                        "OneHandDagger",
                        "OneHandAxe",
                        "OneHandMace",
                        "TwoHandSword",
                        "TwoHandAxe",
                        "Bow",
                        "Staff",
                        "Crossbow",
                    ),
                ),
                valor("Speed", "decimal"),
                valor(
                    "Flags",
                    "flags",
                    opciones=(
                        "Ignores Normal Weapon Resistance",
                        "Automatic (unused)",
                        "Has Scope (unused)",
                        "Can't Drop",
                        "Hide Backpack (unused)",
                        "Embedded Weapon (unused)",
                        "Don't Use 1st Person IS Anim (unused)",
                        "Non-playable",
                    ),
                ),
            ],
            "DNAM",
            True,
        ),
        valor("TNAM - Attack Fail Sound", "ref", "TNAM", firmas=("SNDR",)),
        valor("CNAM - Template", "ref", "CNAM", firmas=("WEAP",)),
    ),
    "MISC": (EDID, FULL, *CLAVES),
    "KYWD": (EDID, valor("CNAM - Color", "entero", "CNAM")),
    "GLOB": (
        EDID,
        valor("FNAM - Type", "enum", "FNAM", ("Short", "Long", "Float"), obligatorio=True),
        valor("FLTV - Value", "decimal", "FLTV", obligatorio=True),
    ),
    "CONT": (EDID, FULL, valor("COCT - Count", "entero", "COCT"), ARTICULOS),
    "LVLI": (
        EDID,
        valor("LVLD - Chance None", "entero", "LVLD", obligatorio=True),
        valor("LLCT - Count", "entero", "LLCT"),
        lista(
            "Leveled List Entries",
            opcional(
                "Leveled List Entry",
                [
                    estructura(
                        "LVLO - Base Data",
                        [
                            valor("Level", "entero"),
                            valor("Reference", "ref", firmas=("WEAP", "MISC", "LVLI")),
                            valor("Count", "entero"),
                        ],
                        "LVLO",
                        True,
                    )
                ],
            ),
            contador="LLCT - Count",
            ordenada=True,
        ),
    ),
    "COBJ": (
        EDID,
        valor("COCT - Count", "entero", "COCT"),
        ARTICULOS,
        valor("CNAM - Created Object", "ref", "CNAM", firmas=("WEAP", "MISC")),
        valor("BNAM - Workbench Keyword", "ref", "BNAM", firmas=("KYWD",)),
        valor("NAM1 - Created Object Count", "entero", "NAM1"),
    ),
    "ARMO": (
        EDID,
        FULL,
        *CLAVES,
        estructura(
            "DATA - Data", [valor("Value", "entero"), valor("Weight", "decimal")], "DATA", True
        ),
        valor("DNAM - Armor Rating", "entero", "DNAM", obligatorio=True),
        valor("TNAM - Template Armor", "ref", "TNAM", firmas=("ARMO",)),
    ),
    "NPC_": (
        EDID,
        FULL,
        estructura(
            "ACBS - Configuration",
            [
                valor("Health Offset", "entero"),
                valor("Magicka Offset", "entero"),
                valor("Stamina Offset", "entero"),
            ],
            "ACBS",
            True,
        ),
        valor("RNAM - Race", "ref", "RNAM", firmas=("RACE",)),
    ),
    "CELL": (
        EDID,
        FULL,
        estructura("XCLC - Grid", [valor("X", "entero"), valor("Y", "entero")], "XCLC"),
    ),
    "WRLD": (EDID, FULL),
    "DIAL": (EDID, FULL),
    "INFO": (
        EDID,
        lista(
            "Responses", opcional("Response", [valor("NAM1 - Response Text", "lstring", "NAM1")])
        ),
    ),
    "REFR": (EDID, valor("NAME - Base", "ref", "NAME"), POSICION),
    "ACHR": (EDID, valor("NAME - Base", "ref", "NAME", firmas=("NPC_",)), POSICION),
    "NAVM": (EDID,),
}
CABECERA_REGISTRO = estructura(
    "Record Header",
    [
        valor("Signature"),
        valor("Data Size", "entero"),
        valor("Record Flags", "flags", opciones=("Unused", "Deleted", "Initially Disabled")),
        valor("FormID", "ref"),
        valor("Version Control Info 1"),
    ],
    obligatorio=True,
)
CABECERA_ARCHIVO = (
    valor("CNAM - Author", firma="CNAM"),
    valor("SNAM - Description", firma="SNAM"),
)


# --------------------------------------------------------------------------- elementos


class Elemento:
    def __init__(
        self,
        definicion: Def,
        padre: "Elemento | None",
        dueno: "Registro | None",
        vacio: bool = False,
    ):
        self.d = definicion
        self.padre = padre
        self.dueno = dueno
        self.hijos: list[Elemento] = []
        self.v: Any = {
            "entero": 0,
            "decimal": 0.0,
            "ref": None,
            "flags": "",
            "enum": 0,
        }.get(definicion.tipo, "")
        if vacio:
            return
        if definicion.clase in ("struct", "rstruct", "registro"):
            for miembro in definicion.miembros:
                if definicion.clase == "struct" or miembro.obligatorio:
                    self.hijos.append(Elemento(miembro, self, dueno))
        if definicion.clase == "lista":
            self.nueva()

    # -- estructura
    def nueva(self) -> "Elemento":
        assert self.d.entrada
        entrada = Elemento(self.d.entrada, self, self.dueno)
        self.hijos.append(entrada)
        self.contar()
        return entrada

    def contar(self) -> None:
        if self.d.contador and self.padre is not None:
            contador = self.padre.hijo(self.d.contador)
            if contador is None:
                contador = self.padre.agregar(self.d.contador)
            if contador is not None:
                contador.v = len(self.hijos)

    def ordenar(self) -> None:
        if self.d.ordenada:
            self.hijos.sort(key=lambda e: e.clave())

    def clave(self) -> tuple:
        if self.d.clase == "valor":
            return (str(self.v),)
        return tuple(x for hijo in self.hijos for x in hijo.clave())

    @property
    def nombre(self) -> str:
        return self.d.nombre

    def hijo(self, nombre: str) -> "Elemento | None":
        for e in self.hijos:
            if e.nombre.lower() == nombre.lower():
                return e
        if len(nombre) == 4:
            for e in self.hijos:
                if e.d.firma == nombre:
                    return e
                if e.d.clase == "rstruct":
                    for nieto in e.hijos:
                        if nieto.d.firma == nombre:
                            return nieto
        return None

    def ruta(self, ruta: str) -> "Elemento | None":
        actual: Elemento | None = self
        for parte in ruta.split("\\"):
            if actual is None:
                return None
            if parte.startswith("[") and parte.endswith("]"):
                i = int(parte[1:-1])
                actual = actual.hijos[i] if 0 <= i < len(actual.hijos) else None
            else:
                actual = actual.hijo(parte)
        return actual

    def agregar(self, nombre: str) -> "Elemento | None":
        """``Add``: por nombre exacto en un registro y por firma dentro de un RStruct."""
        if self.d.clase not in ("registro", "rstruct"):
            return None
        for i, miembro in enumerate(self.d.miembros):
            exacto = miembro.nombre.lower() == nombre.lower() or (
                miembro.firma and miembro.firma == nombre
            )
            if self.d.clase == "rstruct":
                exacto = bool(miembro.firma) and miembro.firma == nombre[:4]
            if exacto:
                ya = next((e for e in self.hijos if e.d is miembro), None)
                if ya is not None:
                    return ya
                nuevo = Elemento(miembro, self, self.dueno)
                orden = {id(m): k for k, m in enumerate(self.d.miembros)}
                self.hijos.append(nuevo)
                self.hijos.sort(key=lambda e: orden.get(id(e.d), -1))
                nuevo.contar()
                return nuevo
        return None

    def quitar(self) -> None:
        padre = self.padre
        if padre is None or self.d.obligatorio or padre.d.clase == "struct":
            return
        padre.hijos = [e for e in padre.hijos if e is not self]
        padre.contar()

    def copiar_de(self, otro: "Elemento") -> None:
        self.v = otro.v
        if otro.d.clase == "valor":
            return
        self.hijos = []
        for e in otro.hijos:
            nuevo = Elemento(e.d, self, self.dueno, vacio=True)
            nuevo.copiar_de(e)
            self.hijos.append(nuevo)
        self.contar()

    # -- valores
    def texto(self) -> str:
        m = self.dueno.archivo.modelo if self.dueno else None
        t, v = self.d.tipo, self.v
        if self.d.clase != "valor":
            return ""
        if t == "decimal":
            return f"{float(v):.6f}"
        if t == "enum":
            return self.d.opciones[v] if v < len(self.d.opciones) else f"<Unknown: {v}>"
        if t == "ref":
            if v is None:
                return "NULL - Null Reference [00000000]"
            destino = m.buscar(v) if m else None
            if destino is None:
                return f"[{v[0]}:{v[1]:06X}] <Error: Could not be resolved>"
            return destino.nombre_largo()
        if t == "lstring" and v == "@":
            return "Texto resuelto" if m and m.textos else SIN_TEXTO
        return str(v)

    def poner(self, texto: str) -> None:
        t = self.d.tipo
        if self.d.clase != "valor":
            return
        if t == "entero":
            try:
                self.v = int(texto)
            except ValueError:
                raise ErrorMotor(f"'{texto}' is not a valid integer value") from None
        elif t == "decimal":
            try:
                self.v = struct.unpack("<f", struct.pack("<f", float(texto)))[0]
            except ValueError:
                raise ErrorMotor(f"'{texto}' is not a valid floating point value") from None
        elif t == "enum":
            nombres = [o.lower() for o in self.d.opciones]
            self.v = nombres.index(texto.lower()) if texto.lower() in nombres else int(texto)
        elif t == "flags":
            if set(texto) - {"0", "1"}:
                raise ErrorMotor("not a valid character for a flag")
            self.v = texto.rstrip("0")
        elif t == "ref":
            numero = int(texto, 16)
            if numero == 0:
                self.v = None
            else:
                assert self.dueno
                archivo = self.dueno.archivo
                identidad = archivo.modelo.identidad(numero)
                if identidad is None:
                    raise ErrorMotor(f"FormID [{texto}] can not be mapped")
                if identidad[0] != archivo.nombre and identidad[0] not in archivo.masters:
                    raise ErrorMotor(
                        f"Load order FormID [{texto}] can not be mapped to file FormID"
                    )
                self.v = identidad
        else:
            self.v = texto
        nodo = self.padre
        while nodo is not None:
            nodo.ordenar()
            nodo = nodo.padre

    def revisar(self) -> str:
        if self.d.clase == "valor" and self.d.tipo == "ref" and self.v is not None and self.dueno:
            destino = self.dueno.archivo.modelo.buscar(self.v)
            if destino is None:
                return "Could not be resolved"
            if self.d.firmas and destino.firma not in self.d.firmas:
                return f"Found a {destino.firma} reference, expected: {','.join(self.d.firmas)}"
        return ""

    def referencias(self) -> list[tuple[str, int]]:
        propias = [self.v] if self.d.tipo == "ref" and self.v and self.d.clase == "valor" else []
        return propias + [r for e in self.hijos for r in e.referencias()]

    # -- serialización
    def guardar(self) -> Any:
        if self.d.clase == "valor":
            return self.v
        return [[e.d.nombre, e.guardar()] for e in self.hijos]

    def cargar(self, datos: Any) -> None:
        if self.d.clase == "valor":
            self.v = tuple(datos) if isinstance(datos, list) else datos
            return
        self.hijos = []
        for nombre, contenido in datos:
            definicion = (
                self.d.entrada
                if self.d.clase == "lista"
                else next(m for m in self.d.miembros if m.nombre == nombre)
            )
            assert definicion
            e = Elemento(definicion, self, self.dueno, vacio=True)
            e.cargar(contenido)
            self.hijos.append(e)


class Registro(Elemento):
    def __init__(self, archivo: "Archivo", firma: str, identidad: tuple[str, int]):
        self.archivo = archivo
        self.firma = firma
        self.identidad = identidad
        self.contenedores: list[tuple[str, int]] = []
        self.eliminado = False
        definicion = Def(firma, "registro", firma, miembros=(CABECERA_REGISTRO, *ESQUEMA[firma]))
        super().__init__(definicion, None, self)
        cabecera = self.hijos[0]
        cabecera.hijo("Signature").v = firma  # type: ignore[union-attr]
        cabecera.hijo("FormID").v = identidad  # type: ignore[union-attr]
        cabecera.hijo("Version Control Info 1").v = archivo.nombre  # type: ignore[union-attr]

    @property
    def nombre(self) -> str:
        return self.nombre_largo()

    @property
    def edid(self) -> str:
        e = self.hijo("EDID")
        return str(e.v) if e else ""

    @property
    def formid(self) -> int:
        return self.archivo.modelo.formid(self.identidad)

    def nombre_largo(self) -> str:
        nombre = self.hijo("FULL")
        visible = f' "{nombre.texto()}"' if nombre else ""
        return f"{self.edid}{visible} [{self.firma}:{self.formid:08X}]"


class Grupo:
    def __init__(self, archivo: "Archivo", firma: str, etiqueta: str = ""):
        self.archivo, self.firma, self.etiqueta = archivo, firma, etiqueta
        self.padre = None

    @property
    def hijos(self) -> list:
        registros = [
            r for r in self.archivo.registros if r.firma == self.firma and not r.contenedores
        ]
        if self.firma == "CELL" and not self.etiqueta:
            # Las celdas interiores están dos niveles más abajo (bloque y sub-bloque).
            return [Grupo(self.archivo, "CELL", "bloque")] if registros else []
        return registros


class Cabecera(Elemento):
    def __init__(self, archivo: "Archivo"):
        super().__init__(
            Def("File Header", "registro", "TES4", miembros=CABECERA_ARCHIVO), None, None
        )


@dataclass(eq=False)
class Archivo:
    modelo: "Modelo"
    nombre: str
    masters: list[str] = field(default_factory=list)
    ligero: bool = False
    esm: bool = False
    editable: bool = False

    def __post_init__(self) -> None:
        self.registros: list[Registro] = []
        self.cabecera = Cabecera(self)
        self.siguiente = 0x800
        self.padre = None

    @property
    def hijos(self) -> list:
        firmas = dict.fromkeys(r.firma for r in self.registros if not r.contenedores)
        return [self.cabecera, *(Grupo(self, f) for f in firmas)]

    def propio(self, identidad: tuple[str, int]) -> Registro | None:
        return next((r for r in self.registros if r.identidad == identidad), None)

    def nuevo(self, firma: str, local: int | None = None, origen: str | None = None) -> Registro:
        if local is None:
            local, self.siguiente = self.siguiente, self.siguiente + 1
        registro = Registro(self, firma, (origen or self.nombre, local))
        self.registros.append(registro)
        return registro

    def guardar(self) -> bytes:
        marcas = (1 if self.esm else 0) | (0x200 if self.ligero else 0)
        sub = struct.pack("<4sHfiI", b"HEDR", 12, 1.71, len(self.registros), self.siguiente)
        for nombre in self.masters:
            crudo = nombre.encode("cp1252") + b"\0"
            sub += struct.pack("<4sH", b"MAST", len(crudo)) + crudo
            sub += struct.pack("<4sHQ", b"DATA", 8, 0)
        contenido = {
            "cabecera": self.cabecera.guardar(),
            "registros": [
                [r.firma, list(r.identidad), r.eliminado, r.guardar(), r.contenedores]
                for r in self.registros
            ],
        }
        cabeza = struct.pack("<4sIIIIHH", b"TES4", len(sub), marcas, 0, 0, 44, 0)
        return cabeza + sub + json.dumps(contenido).encode()


class Modelo:
    def __init__(self, textos: bool = True):
        self.archivos: list[Archivo] = []
        self.textos = textos
        self.referencias_listas: set[str] = set()

    # -- carga
    def archivo(self, nombre: str, masters=(), **marcas) -> Archivo:
        a = Archivo(self, nombre, list(masters), **marcas)
        self.archivos.append(a)
        return a

    @classmethod
    def desde(cls, datos: Path, orden: list[str]) -> "Modelo":
        modelo = cls(textos=(datos / "Strings").is_dir())
        for nombre in orden:
            crudo = (datos / nombre).read_bytes()
            tamano, marcas = struct.unpack_from("<II", crudo, 4)
            masters, pos, fin = [], 24, 24 + tamano
            while pos < fin:
                firma, largo = struct.unpack_from("<4sH", crudo, pos)
                if firma == b"MAST":
                    masters.append(crudo[pos + 6 : pos + 5 + largo].decode("cp1252"))
                pos += 6 + largo
            a = modelo.archivo(nombre, masters, esm=bool(marcas & 1), ligero=bool(marcas & 0x200))
            for falta in masters:
                assert modelo.por_nombre(falta), f"{nombre} necesita {falta}"
            if crudo[fin : fin + 1] == b"{":
                a.siguiente = struct.unpack_from("<I", crudo, 38)[0]
                contenido = json.loads(crudo[fin:])
                a.cabecera.cargar(contenido["cabecera"])
                for firma, identidad, eliminado, arbol, padres in contenido["registros"]:
                    r = a.nuevo(firma, identidad[1], identidad[0])
                    r.contenedores = [tuple(p) for p in padres]
                    r.eliminado = eliminado
                    r.cargar(arbol)
        return modelo

    def escribir(self, datos: Path) -> list[str]:
        datos.mkdir(parents=True, exist_ok=True)
        for a in self.archivos:
            (datos / a.nombre).write_bytes(a.guardar())
        return [a.nombre for a in self.archivos]

    # -- identidad
    def por_nombre(self, nombre: str) -> Archivo | None:
        return next((a for a in self.archivos if a.nombre.lower() == nombre.lower()), None)

    def prefijo(self, archivo: Archivo) -> tuple[int, int]:
        mismos = [a for a in self.archivos if a.ligero == archivo.ligero]
        i = mismos.index(archivo)
        return (0xFE000000 | i << 12, 0xFFF) if archivo.ligero else (i << 24, 0xFFFFFF)

    def formid(self, identidad: tuple[str, int]) -> int:
        a = self.por_nombre(identidad[0])
        assert a
        base, mascara = self.prefijo(a)
        return base | (identidad[1] & mascara)

    def identidad(self, formid: int) -> tuple[str, int] | None:
        for a in self.archivos:
            base, mascara = self.prefijo(a)
            if formid & ~mascara & 0xFFFFFFFF == base:
                return a.nombre, formid & mascara
        return None

    def cadena(self, identidad: tuple[str, int]) -> list[Registro]:
        versiones = [r for a in self.archivos for r in a.registros if r.identidad == identidad]
        return sorted(versiones, key=lambda r: r.archivo.nombre != identidad[0])

    def buscar(self, identidad: tuple[str, int]) -> Registro | None:
        versiones = self.cadena(identidad)
        return versiones[-1] if versiones else None


# --------------------------------------------------------------------------- funciones


class Motor:
    """Responde las llamadas del script. Cada método público es una función de xEdit."""

    def __init__(self, modelo: Modelo, indice_edid: bool = True):
        self.m = modelo
        self.indice_edid = indice_edid
        self.objetos: dict[int, Any] = {}
        self.llamadas: list[str] = []

    def ref(self, objeto: Any) -> Any:
        if objeto is None:
            return None
        self.objetos[id(objeto)] = objeto
        return {"h": id(objeto) % 2**31}

    def de(self, valor_rpc: Any) -> Any:
        if isinstance(valor_rpc, dict) and "h" in valor_rpc:
            for clave, objeto in self.objetos.items():
                if clave % 2**31 == valor_rpc["h"]:
                    return objeto
        return None

    def atender(self, pedido: dict) -> dict:
        nombre, args = pedido["f"], pedido["a"]
        self.llamadas.append(nombre)
        objetos = [self.de(a) if isinstance(a, dict) and "h" in a else a for a in args]
        try:
            respuesta = getattr(self, f"f_{nombre.lower()}")(*objetos)
        except ErrorMotor as exc:
            return {"error": str(exc)}
        if isinstance(respuesta, dict):
            return respuesta
        return {"r": respuesta}

    # -- sesión y archivos
    def f_sleep(self, ms):
        import time

        assert 0 < ms <= 200
        time.sleep(ms / 1000)

    def f_wbappname(self):
        return "SSEEdit"

    def f_wbversionnumber(self):
        return 0x04010506

    def f_wbgamename(self):
        return "Skyrim Special Edition"

    def f_wbgamemasteresm(self):
        return "Skyrim.esm"

    def f_datapath(self):
        return "Data\\"

    def f_scriptspath(self):
        return "scripts\\"

    def f_filecount(self):
        return len(self.m.archivos)

    def f_filebyindex(self, i):
        return {"r": self.ref(self.m.archivos[i])}

    def f_filebyname(self, nombre):
        return {"r": self.ref(self.m.por_nombre(nombre))}

    def f_getfilename(self, a):
        return a.nombre if isinstance(a, Archivo) else None

    def f_getloadorder(self, a):
        return self.m.archivos.index(a)

    def f_getloadorderfileid(self, a):
        inicio, mascara = self.m.prefijo(a)
        if mascara == 0xFFF:
            return f"FE {(inicio >> 12) & 0xFFF:03X}"
        return f"{inicio >> 24:02X}"

    def f_canbeesl(self, a):
        # En la revisión 4.1.5f se consulta exclusivamente LoadOrderFileID.IsLightSlot.
        return self.m.prefijo(a)[1] == 0xFFF

    def f_getisesm(self, a):
        return a.esm

    def f_getisesl(self, a):
        return a.ligero

    def f_recordcount(self, a):
        return len(a.registros)

    def f_mastercount(self, a):
        return len(a.masters)

    def f_recordbyindex(self, a, i):
        return {"r": self.ref(a.registros[i])}

    def f_masterbyindex(self, a, i):
        return {"r": self.ref(self.m.por_nombre(a.masters[i]))}

    def f_hasmaster(self, a, nombre):
        return nombre.lower() in [x.lower() for x in a.masters]

    def f_addnewfilename(self, nombre, ligero=False):
        a = self.m.archivo(nombre, ligero=bool(ligero), editable=True)
        return {"r": self.ref(a)}

    def _master(self, a: Archivo, nombre: str) -> None:
        otro = self.m.por_nombre(nombre)
        if otro is None or self.m.archivos.index(otro) >= self.m.archivos.index(a):
            raise ErrorMotor(f'The required master "{nombre}" can not be added')
        if nombre not in a.masters:
            a.masters.append(otro.nombre)

    def f_addmasterifmissing(self, a, nombre, ordenar=True):
        self._master(a, nombre)

    def _requeridos(self, e: Any, como_nuevo: bool) -> list[str]:
        nombres = {r[0] for r in e.referencias()}
        if isinstance(e, Registro):
            if como_nuevo:
                nombres = {r[0] for hijo in e.hijos[1:] for r in hijo.referencias()}
            else:
                nombres |= {e.identidad[0], e.archivo.nombre}
        return sorted(nombres)

    def f_reportrequiredmasters(self, e, _sl, como_nuevo, _recursivo):
        return {"r": None, "sl": self._requeridos(e, como_nuevo)}

    def f_addmasters(self, a, sl):
        for nombre in sl["sl"]:
            if nombre != a.nombre:
                self._master(a, nombre)

    def f_addrequiredelementmasters(self, e, a, como_nuevo, silencioso=False):
        if not silencioso:
            raise AssertionError("abriría un diálogo")
        for nombre in self._requeridos(e, como_nuevo):
            if nombre != a.nombre:
                self._master(a, nombre)
        return True

    def f_cleanmasters(self, a):
        usados = {r[0] for reg in a.registros for r in [reg.identidad, *reg.referencias()]}
        a.masters = [n for n in a.masters if n in usados]

    def f_sortmasters(self, a):
        orden = [x.nombre for x in self.m.archivos]
        a.masters.sort(key=orden.index)

    def f_filewritetostream(self, a, _flujo, _modo):
        return {"r": None, "stream": a.guardar().hex()}

    def f_fileformidtoloadorderformid(self, a, formid):
        i = formid >> 24
        nombre = a.masters[i] if i < len(a.masters) else a.nombre
        if formid & 0xFFFFFF < 0x800:
            return formid & 0xFFFFFF
        return self.m.formid((nombre, formid & 0xFFFFFF))

    # -- búsqueda
    def f_recordbyformid(self, a, formid, _inyectados):
        """Como el motor: numeración del archivo. Un índice ajeno se toma como propio."""
        indice = min(formid >> 24, len(a.masters))
        nombre = a.nombre if indice == len(a.masters) else a.masters[indice]
        identidad = (nombre, formid & 0xFFFFFF)
        visibles = [a, *(self.m.por_nombre(n) for n in a.masters)]
        versiones = [r for x in visibles if (r := x.propio(identidad))]
        versiones.sort(key=lambda r: self.m.archivos.index(r.archivo))
        return {"r": self.ref(versiones[-1] if versiones else None)}

    def f_recordbyeditorid(self, a, edid):
        # Sin -TrackAllEditorID el motor real solo indexa los GMST.
        if self.indice_edid:
            for archivo in (a, *(self.m.por_nombre(n) for n in a.masters)):
                for r in archivo.registros:
                    if r.edid.lower() == edid.lower():
                        return {"r": self.ref(r)}
        return {"r": None}

    def f_groupbysignature(self, a, firma):
        return {
            "r": self.ref(
                Grupo(a, firma)
                if any(r.firma == firma and not r.contenedores for r in a.registros)
                else None
            )
        }

    def f_childrenof(self, g):
        return {"r": self.ref(getattr(g, "contenedor", None))}

    def f_getrecorddefnames(self, sl):
        return {"r": None, "sl": [f"{k} - Tipo simulado {k}" for k in ESQUEMA]}

    def f_iseditable(self, e):
        return bool(e.dueno and e.dueno.archivo.editable)

    def f_isinjected(self, r):
        return r.identidad[0] != self.m.cadena(r.identidad)[0].archivo.nombre

    def f_grouplabel(self, g):
        return int.from_bytes(g.firma.encode("ascii"), "little")

    # -- registros
    def f_getfile(self, e):
        if isinstance(e, (Registro, Grupo)):
            return {"r": self.ref(e.archivo)}
        return {"r": self.ref(e.dueno.archivo if e.dueno else e)}

    def f_signature(self, e):
        if isinstance(e, Grupo):
            return "GRUP"
        return e.firma if isinstance(e, Registro) else getattr(e, "d", CABECERA_REGISTRO).firma

    def f_editorid(self, r):
        return r.edid if isinstance(r, Registro) else None

    def f_seteditorid(self, r, edid):
        e = r.hijo("EDID") or r.agregar("EDID")
        e.v = edid

    def f_formid(self, r):
        a = r.archivo
        i = a.masters.index(r.identidad[0]) if r.identidad[0] in a.masters else len(a.masters)
        return i << 24 | r.identidad[1]

    def f_fixedformid(self, r):
        # El modelo genera solo índices válidos en la tabla de masters.
        return self.f_formid(r)

    def f_getformvcs1(self, r):
        return 0

    def f_getformvcs2(self, r):
        return 0

    def f_getloadorderformid(self, r):
        return r.formid if isinstance(r, Registro) else None

    def f_masterorself(self, r):
        return {"r": self.ref(self.m.cadena(r.identidad)[0])}

    def f_winningoverride(self, r):
        return {"r": self.ref(self.m.cadena(r.identidad)[-1])}

    def f_iswinningoverride(self, r):
        return self.m.cadena(r.identidad)[-1] is r

    def f_overridecount(self, r):
        return len(self.m.cadena(r.identidad)) - 1

    def f_overridebyindex(self, r, i):
        return {"r": self.ref(self.m.cadena(r.identidad)[i + 1])}

    def f_getformversion(self, r):
        return 44

    def f_ismaster(self, r):
        return self.m.cadena(r.identidad)[0] is r

    def f_getisinitiallydisabled(self, r):
        return str(r.ruta(r"Record Header\Record Flags").v)[2:3] == "1"

    def f_getispersistent(self, r):
        return False

    def f_getisvisiblewhendistant(self, r):
        return False

    def f_baserecord(self, r):
        return self.f_linksto(r.hijo("NAME"))

    def f_getisdeleted(self, r):
        return r.eliminado if isinstance(r, Registro) else False

    def _nivel(self, r: Registro) -> int:
        def huella(x: Registro) -> str:
            return json.dumps([e.guardar() for e in x.hijos[1:]])

        cadena = [huella(x) for x in self.m.cadena(r.identidad)]
        if len(cadena) == 1:
            return 1
        distintas = len(set(cadena))
        return 2 if distintas == 1 else 4 if len(cadena) == 2 or distintas == 2 else 5

    def f_conflictallformainrecord(self, r):
        return self._nivel(r)

    def f_conflictthisformainrecord(self, r):
        cadena = self.m.cadena(r.identidad)
        igual = [e.guardar() for e in r.hijos[1:]] == [e.guardar() for e in cadena[0].hijos[1:]]
        if r is not cadena[0] and igual:
            return 9 if r is cadena[-1] and self._nivel(r) >= 4 else 3
        return 8

    def f_buildref(self, a):
        self.m.referencias_listas.add(a.nombre)

    def _apuntan(self, r: Registro) -> list[Registro]:
        return [
            x
            for a in self.m.archivos
            if a.nombre in self.m.referencias_listas
            for x in a.registros
            if r.identidad in [v for e in x.hijos[1:] for v in e.referencias()]
        ]

    def _salientes(self, r):
        assert r.archivo.nombre in self.m.referencias_listas
        return [
            self.m.buscar(v) for v in dict.fromkeys(v for e in r.hijos[1:] for v in e.referencias())
        ]

    def f_referencescount(self, r):
        return len(self._salientes(r))

    def f_referencesbyindex(self, r, i):
        return {"r": self.ref(self._salientes(r)[i])}

    def f_referencedbycount(self, r):
        return len(self._apuntan(r))

    def f_referencedbyindex(self, r, i):
        return {"r": self.ref(self._apuntan(r)[i])}

    def f_wbcopyelementtofile(self, r, a, como_nuevo, _profundo):
        if not como_nuevo and a.propio(r.identidad):
            return {"r": self.ref(a.propio(r.identidad))}
        for nombre in self._requeridos(r, como_nuevo):
            if nombre != a.nombre and nombre not in a.masters and nombre != r.archivo.nombre:
                raise ErrorMotor(f"master {nombre} missing in target file")
        nuevo = a.nuevo(r.firma) if como_nuevo else a.nuevo(r.firma, r.identidad[1], r.identidad[0])
        nuevo.contenedores = list(r.contenedores)
        cabecera = nuevo.hijos[0]
        nuevo.copiar_de(r)
        nuevo.hijos[0] = cabecera
        for e in nuevo.hijos[1:]:
            self._fijar_textos(e)
        if como_nuevo:
            nuevo.hijo("EDID").v += "DUPLICATE001"
        return {"r": self.ref(nuevo)}

    def _fijar_textos(self, e: Elemento) -> None:
        # Un parche no localizado guarda el texto que el motor pudo resolver.
        if e.d.tipo == "lstring":
            e.v = e.texto()
        for hijo in e.hijos:
            self._fijar_textos(hijo)

    # -- elementos
    def f_name(self, e):
        return e.etiqueta if isinstance(e, Grupo) else e.nombre

    def f_path(self, e):
        partes = []
        while e is not None:
            if isinstance(e, Registro):
                partes.append(e.firma)
                break
            partes.append(e.nombre)
            e = e.padre
        return " \\ ".join(reversed(partes))

    def f_shortname(self, e):
        return self.f_name(e)

    f_basename = f_shortname
    f_displayname = f_shortname
    f_pathname = f_path

    def f_fullpath(self, e):
        return e.dueno.archivo.nombre + " \\ " + self.f_path(e)

    def f_indexedpath(self, e, incluir_archivo):
        partes = []
        while e.padre is not None:
            partes.append(f"[{e.padre.hijos.index(e)}]")
            e = e.padre
        return "\\".join(reversed(partes))

    def f_getsummary(self, e):
        return e.texto()

    def f_elementtypeastext(self, e):
        return {"valor": "etValue", "registro": "etMainRecord", "lista": "etSubRecordArray"}.get(
            e.d.clase, "etStruct"
        )

    def f_assigntemplatecount(self, e, indice):
        return int(indice == ALTO and e.d.clase == "lista" and not e.d.firma)

    def f_assigntemplatebyindex(self, e, indice, k):
        plantilla = e.d.entrada if 0 <= k < self.f_assigntemplatecount(e, indice) else None
        return {"r": self.ref(plantilla)}

    def f_issorted(self, e):
        return bool(e.d.ordenada)

    def f_cancontainformids(self, e):
        return e.d.tipo == "ref" or any(self.f_cancontainformids(h) for h in e.hijos)

    def f_getelementnativevalues(self, r, path):
        e = r.ruta(path)
        return self.f_getnativevalue(e) if e is not None else None

    def f_getnativevalue(self, e):
        return 0 if e.v is None else e.v

    def f_elementcount(self, e):
        return len(e.hijos) if e is not None else 0

    def f_elementbyindex(self, e, i):
        if not 0 <= i < len(e.hijos):
            raise ErrorMotor("index out of range")
        return {"r": self.ref(e.hijos[i])}

    def f_elementbypath(self, e, ruta):
        return {"r": self.ref(e.ruta(ruta) if isinstance(e, Elemento) else None)}

    def f_elementexists(self, e, ruta):
        return isinstance(e, Elemento) and e.ruta(ruta) is not None

    def f_equals(self, a, b):
        return a is not None and a is b

    def f_getcontainer(self, e):
        if isinstance(e, Registro) and e.contenedores:
            grupo = None
            for clave in reversed(e.contenedores):
                g = Grupo(e.archivo, e.firma)
                g.contenedor = self.m.buscar(clave)
                g.padre = grupo
                grupo = g
            return {"r": self.ref(grupo)}
        return {"r": self.ref(e.padre)}

    def f_geteditvalue(self, e):
        return e.texto() if isinstance(e, Elemento) and not isinstance(e, Registro) else ""

    def f_seteditvalue(self, e, texto):
        if e is not None:
            self._editable(e)
            e.poner(str(texto))

    def f_getelementeditvalues(self, e, ruta):
        destino = e.ruta(ruta) if isinstance(e, Elemento) else None
        return destino.texto() if destino else ""

    def f_setelementeditvalues(self, e, ruta, texto):
        destino = e.ruta(ruta)
        if destino:
            self._editable(destino)
            destino.poner(str(texto))

    def _editable(self, e: Elemento) -> None:
        if e.dueno and not e.dueno.archivo.editable:
            raise ErrorMotor("can not be edited")

    def f_linksto(self, e):
        ok = isinstance(e, Elemento) and e.d.clase == "valor" and e.d.tipo == "ref" and e.v
        return {"r": self.ref(self.m.buscar(e.v) if ok else None)}

    def f_check(self, e):
        return e.revisar() if isinstance(e, Elemento) else ""

    def f_enumvalues(self, e):
        return "\r\n".join(e.d.opciones) if e.d.tipo == "enum" else ""

    def f_flagvalues(self, e):
        return "\r\n".join(e.d.opciones) if e.d.tipo == "flags" else ""

    def f_deftype(self, e):
        # KWDA es un subregistro cuyo valor es una lista; "Items" es una lista de subregistros.
        return 16 if e.d.clase == "lista" and e.d.firma else 0

    def f_deftypeastext(self, e):
        if e.d.clase == "valor":
            return {"decimal": "dtFloat", "lstring": "dtLString", "texto": "dtString"}.get(
                e.d.tipo, "dtInteger"
            )
        return "dtArray" if e.d.clase == "lista" else "dtStruct"

    def f_elementtype(self, e):
        if isinstance(e, Registro):
            return 1
        return 5 if isinstance(e, Elemento) and e.d.clase == "lista" and not e.d.firma else 3

    def f_add(self, e, nombre, _silencioso):
        if isinstance(e, Archivo):
            return {"r": self.ref(Grupo(e, nombre[:4]) if nombre[:4] in ESQUEMA else None)}
        if isinstance(e, Grupo):
            return {"r": self.ref(e.archivo.nuevo(e.firma) if e.firma == nombre[:4] else None)}
        return {"r": self.ref(e.agregar(nombre))}

    def f_settodefault(self, e):
        self._editable(e)
        if e.d.clase != "valor":
            raise ErrorMotor("not a scalar")
        e.v = Elemento(e.d, e.padre, e.dueno, vacio=True).v

    def f_elementassign(self, e, indice, otro, _clave):
        self._editable(e)
        if indice == ALTO and (otro is None or otro is e.d.entrada):
            return {"r": self.ref(e.nueva() if e.d.clase == "lista" else None)}
        if indice == BAJO:
            faltan = {r[0] for r in otro.referencias()} - {e.dueno.archivo.nombre}
            if faltan - set(e.dueno.archivo.masters):
                raise ErrorMotor("missing masters for assignment")
            e.copiar_de(otro)
            self._fijar_textos(e)
            return {"r": self.ref(e)}
        raise ErrorMotor("can not be assigned")

    def f_canmoveup(self, e):
        self._editable(e)
        return not e.padre.d.ordenada and e.padre.hijos.index(e) > 0

    def f_canmovedown(self, e):
        self._editable(e)
        return not e.padre.d.ordenada and e.padre.hijos.index(e) < len(e.padre.hijos) - 1

    def f_moveup(self, e):
        if self.f_canmoveup(e):
            hijos = e.padre.hijos
            i = hijos.index(e)
            hijos.insert(i - 1, hijos.pop(i))

    def f_movedown(self, e):
        if self.f_canmovedown(e):
            hijos = e.padre.hijos
            i = hijos.index(e)
            hijos.insert(i + 1, hijos.pop(i))

    def f_remove(self, e):
        e.quitar()

    def f_removeelement(self, e, hijo):
        hijo.quitar()
        return {"r": self.ref(hijo)}
