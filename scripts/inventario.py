"""Comparar el código con fuentes locales de SSEEdit 4.1.5f sin ejecutar el editor.

Desde el repositorio, usar python -B -m scripts.inventario RUTA_A_TES5EDIT [--check].
El análisis de identificadores es léxico. Las equivalencias de interfaz se revisan a mano.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
from collections import Counter
from pathlib import Path

from tests.simulador import construir
from tests.simulador.ejecutar import TABLA, expresiones
from tests.test_simulador import extra_de, programas
from xedit_bridge import pascal, schema

DOCS = Path(__file__).resolve().parents[1] / "docs"
COMMIT = "f5c00f3fa3ee39511185515802647246c807f759"
BASE = f"https://github.com/TES5Edit/TES5Edit/blob/{COMMIT}/"
ADAPTADOR = "xEdit/JvI/xejviScriptAdapter.pas"
HOST = "xEdit/JvI/xejviScriptHost.pas"
AUXILIAR = "xEdit/JvI/xejviScriptAdapterMisc.pas"
VENTANA = "xEdit/xeMainForm.dfm"
TIPOS = "Core/wbInterface.pas"
FUENTES = {
    TIPOS: "d4fc435ff634cdbd30fc7f191e81c0c13974e0a08fb0dd29d134ad2bfe0feb7c",
    ADAPTADOR: "d715b47b4607c547654312c45c341042eb696a1226ddb5ed515b090ed95fb651",
    HOST: "8a159ad7a4a00bac0194998a5616d8f210165ceb5188ed7d22cb449247744b7d",
    AUXILIAR: "a291499831ef7c5385e526fd730e471bf791a3696294f2968b1e437f58cd7965",
    VENTANA: "94274a8a38e37acba8801a7b7559e450c8c87480da51d337314299dd47aa261f",
    "Core/wbDefinitionsTES5.pas": "c0682fa93939993bd959956c2c53a3a1a0564c09cb3ba9b83a8e6a378ffb7986",
    "Core/wbDefinitionsCommon.pas": "3633352c78091dbd139f4b99294ee3b15bfbff5403ec83d50d5c3e8daa4922e3",
}


def fuentes(raiz: Path) -> dict[str, list[str]]:
    textos = {}
    for nombre, huella in FUENTES.items():
        datos = (raiz / nombre).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(datos).hexdigest() != huella:
            raise ValueError(f"Versión distinta de xedit-4.1.5f en {nombre}")
        textos[nombre] = datos.decode("cp1252" if nombre == TIPOS else "utf-8-sig").splitlines()
    return textos


def referencias() -> set[str]:
    """Llamadas explícitas y nombres sin argumentos presentes en el registro de pruebas."""
    unidades = [
        pascal.render(cuerpo, "salida.json", "0" * 16, extra_de(nombre))
        for nombre, cuerpo in programas().items()
    ]
    codigo = expresiones("\n".join(unidades)).lower()
    llamadas = set(re.findall(r"(?<![.\w])(\w+)\s*\(", codigo))
    nombres = set(re.findall(r"(?<![.\w])(\w+)\b", codigo))
    sin_args = {n.lower() for n, aridades in TABLA["funciones"].items() if 0 in aridades}
    return llamadas | (sin_args & nombres)


def verificar_firmas(textos, tabla=TABLA, jvcl=None):
    """Cotejar el registro del simulador con el adaptador y el host de la versión fijada."""
    motores = "\n".join([*textos[ADAPTADOR], *textos[AUXILIAR]])
    if jvcl is not None:
        for unidad in ("JvInterpreter_System", "JvInterpreter_SysUtils"):
            motores += "\n" + construir._git(
                jvcl, "show", f"{construir.REVISION}:jvcl/run/{unidad}.pas"
            ).decode("cp1252")
    firmas = {}
    for nombre, cantidad in re.findall(
        r"^\s*AddFunction\((?:\w+|'[^']+'),\s*'(\w+)',\s*\w+,\s*(-?\d+)", motores, re.I | re.M
    ):
        if int(cantidad) >= 0:
            firmas.setdefault(nombre.lower(), set()).add(int(cantidad))
        elif nombre.lower() == "addmasterifmissing":
            # El adaptador declara -1 y comprueba la sobrecarga en el cuerpo.
            firmas[nombre.lower()] = {
                int(n)
                for n in re.findall(
                    r"^\s*(\d+):\s*_File\.AddMasterIfMissing\(", motores, re.I | re.M
                )
            }
    for nombre, un_arg, lista in re.findall(
        r"SameText\(Identifier,\s*'(\w+)'\)(?:\s+and\s+|\s+then\s+begin\s+if\s+)"
        r"\(Args\.Count\s*(?:=\s*(\d+)|in\s*\[([0-9,\s]+)\])",
        "\n".join(textos[HOST]),
        re.I,
    ):
        firmas.setdefault(nombre.lower(), set()).update(
            int(n) for n in (un_arg or lista).split(",")
        )
    esperadas = dict(tabla["funciones"])
    for nombre, n in tabla["nativas"].items():
        if jvcl is not None or nombre.lower() in firmas:
            esperadas[nombre] = [n]
    for nombre, cantidades in esperadas.items():
        if set(cantidades) != firmas.get(nombre.lower()):
            raise ValueError(f"La cantidad de argumentos de {nombre} difiere del motor")

    tipos = "\n".join(textos[TIPOS])
    valores = {}
    for enum in re.findall(
        r"\b(?:TConflictAll|TConflictThis|TwbElementType|TwbDefType)\s*=\s*\(([^)]+)\)", tipos
    ):
        for indice, nombre in enumerate(enum.split(",")):
            valores[nombre.strip().lower()] = indice
    registrados = {
        nombre.lower()
        for nombre in re.findall(
            r"^\s*AddConst\(cUnit,\s*'(\w+)',\s*ord\(\1\)\)",
            motores,
            re.M | re.I,
        )
    }
    for extremo, limite in (("Low", -(2**31)), ("High", 2**31 - 1)):
        nombre = extremo + "Integer"
        if f"AddConst('SysUtils', '{nombre}', {extremo}(Integer))" in motores:
            registrados.add(nombre.lower())
            valores[nombre.lower()] = limite
    for nombre, valor in tabla["constantes"].items():
        if nombre.lower() not in registrados or valores.get(nombre.lower()) != valor:
            raise ValueError(f"La constante {nombre} difiere del motor")
    return len(esperadas), len(tabla["constantes"])


def inventariar_api(textos, usados):
    registros = {}
    for fuente in (ADAPTADOR, HOST):
        origen = "adaptador" if fuente == ADAPTADOR else "host, lectura o llamada"
        for i, linea in enumerate(textos[fuente], 1):
            if linea.startswith("procedure TxejviScript.JvInterpreterProgramSetValue("):
                origen = "host, asignación"
            if linea.lstrip().startswith("//"):
                continue
            patron = (
                r"^\s*AddFunction\((?:cUnit|cInterface),\s*'(\w+)'"
                if fuente == ADAPTADOR
                else r"\bSameText\(Identifier,\s*'(\w+)'\)"
            )
            m = re.search(patron, linea)
            if not m:
                continue
            key = m[1].lower()
            r = registros.setdefault(
                key,
                {
                    "identificador": m[1],
                    "origen": [],
                    "referencia_en_plantillas": "sí" if key in usados else "no",
                    "lineas": [],
                    "url": f"{BASE}{fuente}#L{i}",
                },
            )
            if origen not in r["origen"]:
                r["origen"].append(origen)
            r["lineas"].append(str(i))
    return [
        {**r, "origen": " / ".join(r["origen"]), "lineas": ", ".join(r["lineas"])}
        for _, r in sorted(registros.items())
    ]


def equivalencia(control, handler):
    """Operación de datos relacionada con cada control. El puente nunca hace clic."""
    if handler == "btnCancelClick":
        return (
            "parcial",
            "xedit_cancel_job",
            "Solicita cancelar el trabajo del puente antes de la publicación.",
        )
    if handler.startswith("mniCopy") and handler.endswith("ToClipboardClick"):
        return (
            "datos",
            "xedit_element",
            "Devuelve nombres, firma y rutas como datos. El portapapeles queda intacto.",
        )
    if handler in ("mniNavCheckForErrorsClick", "mniNavCheckForCircularLeveledListsClick"):
        if "Circular" in handler:
            return (
                "parcial",
                "xedit_list_cycles",
                "Analiza listas ganadoras y declara límites y enlaces sin resolver.",
            )
        return "datos", "xedit_check", "Ejecuta el chequeo nativo sobre un plugin capturado."
    if handler == "mniNavBuildRefClick":
        return (
            "datos",
            "xedit_references",
            "Construye el índice y permite consultar referencias en ambas direcciones.",
        )
    if handler in (
        "mniNavBatchChangeReferencingRecordsClick",
        "mniNavChangeReferencingRecordsClick",
    ):
        return (
            "parcial",
            "xedit_redirect",
            "Pide rutas y destinos explícitos y genera un parche revisable.",
        )
    if handler == "mniNavCellChild":
        return (
            "parcial",
            "xedit_patch_preview",
            "Permite solicitar banderas de persistencia y visibilidad si la estructura sigue siendo verificable.",
        )
    if handler in ("mniNavFilterApplyClick", "edViewFilterChange", "mniNavFilterForCleaningClick"):
        return (
            "parcial",
            "xedit_scan",
            "Combina filtros por campos, firma, nombres, contenedor, banderas y base.",
        )
    if handler in ("mniNavFilterConflictsClick", "mniViewHideNoConflictClick"):
        return (
            "parcial",
            "xedit_conflicts",
            "Filtra conflictos por firma con clasificación del motor.",
        )
    if handler in (
        "mniNavCompareSelectedClick",
        "mniRefByCompareSelectedClick",
        "mniSpreadsheetCompareSelectedClick",
        "mniNavCompareToClick",
        "mniViewCompareReferencedRowClick",
    ):
        return (
            "parcial",
            "xedit_compare",
            "Compara dos registros del mismo tipo ya presentes en la captura.",
        )
    if handler == "mniMasterAndLeafsClick":
        return "parcial", "xedit_conflict", "Muestra la cadena completa y la versión ganadora."
    if handler in ("mniNavCopyIntoClick", "mniViewHeaderCopyIntoClick", "mniRefByCopyIntoClick"):
        if any(t in control for t in ("SpawnRate", "Wrapper", "DeepCopy", "WithOverwr")):
            return "manual", "", "Esta variante especial de copia no está implementada."
        return (
            "parcial",
            "xedit_patch_preview",
            "Copia como override o registro nuevo en un parche verificado.",
        )
    if handler in ("mniNavAddClick", "mniCreateNewFileClick"):
        return (
            "parcial",
            "xedit_patch_preview",
            "Crea registros compatibles dentro de un ESP nuevo con contenido.",
        )
    if handler in ("mniViewMoveDownClick", "mniViewMoveUpClick"):
        return (
            "parcial",
            "xedit_patch_preview",
            "Mueve entradas por índice en listas de orden manual.",
        )
    if handler in (
        "mniViewAddClick",
        "mniViewEditClick",
        "mniViewRemoveClick",
        "mniViewRemoveFromSelectedClick",
    ):
        return (
            "parcial",
            "xedit_patch_preview",
            "Edita campos y listas en overrides, con verificación posterior.",
        )
    if handler in (
        "mniViewCopyMultipleToSelectedRecordsClick",
        "mniViewCopyToSelectedRecordsClick",
    ):
        return (
            "parcial",
            "xedit_patch_preview",
            "Copia campos mediante acciones copy en registros explícitos.",
        )
    if handler == "mniNavCreateMergedPatchClick":
        return (
            "parcial",
            "xedit_merge",
            "Fusiona campos elegidos explícitamente por registro y versión.",
        )
    if handler == "mniMainLocalizationEditorClick":
        return (
            "parcial",
            "xedit_translate",
            "Lee textos resueltos y escribe traducciones en un parche independiente.",
        )
    if handler in ("mniNavAddMastersClick", "mniNavSortMastersClick", "mniNavCleanMastersClick"):
        return (
            "parcial",
            "xedit_patch_preview",
            "El puente gestiona masters del parche. Los originales permanecen intactos.",
        )
    if handler == "mniMainSaveClick":
        return (
            "parcial",
            "xedit_patch_commit",
            "Publica exclusivamente el ESP revisado y autorizado.",
        )
    if handler == "mniViewSetToDefaultClick":
        return (
            "parcial",
            "xedit_patch_preview",
            "Restablece campos simples existentes con comprobación del valor anterior.",
        )
    if handler in (
        "mniViewClearClick",
        "mniViewNextMemberClick",
        "mniViewPreviousMemberClick",
        "mniViewSortClick",
    ):
        return "manual", "", "La acción de edición completa de la ventana sigue siendo manual."
    if handler == "mniSpreadsheetRebuildClick":
        return "parcial", "xedit_query", "Genera filas estructuradas con los campos elegidos."
    if handler in (
        "mniNavApplyScriptClick",
        "mniNavRemoveClick",
        "mniRefByRemoveClick",
        "mniViewHeaderRemoveClick",
        "mniNavChangeFormIDClick",
        "mniNavRenumberFormIDsFromClick",
        "mniNavRemoveIdenticalToMasterClick",
        "mniNavUndeleteAndDisableReferencesClick",
        "mniNavCleanupInjectedClick",
        "mniNavCleaningObsoleteClick",
    ):
        return (
            "excluido",
            "",
            "Operación fuera de las plantillas autorizadas o sobre archivos originales.",
        )
    if handler.startswith("bn") or handler in ("mniMainPluggyLinkClick", "mniViewClipboardClick"):
        return "interfaz", "", "Navegación o interacción de escritorio."
    if handler.startswith(("mniView", "mniMessages", "mniBtn", "vst")) or handler in (
        "mniNavHeaderFilesClick",
        "mniNavHeaderINFOClick",
        "mniNavOptionsClick",
        "mniNavHiddenClick",
        "mniNavFilterRemoveClick",
    ):
        return "interfaz", "", "Control local de la presentación o del estado de la aplicación."
    return "manual", "", "Sin equivalente directo en las herramientas del puente."


def interfaz(textos):
    controles = {}
    filas = []
    for i, linea in enumerate(textos[VENTANA], 1):
        if m := re.fullmatch(r"( *)(?:object|inherited|inline) (\w+): .*", linea):
            controles[len(m[1])] = m[2]
        if m := re.fullmatch(r"( *)OnClick = (\w+)", linea):
            control = controles[len(m[1]) - 2]
            alcance, tool, detalle = equivalencia(control, m[2])
            filas.append(
                {
                    "control": control,
                    "handler": m[2],
                    "alcance": alcance,
                    "herramienta": tool,
                    "detalle": detalle,
                    "url": f"{BASE}{VENTANA}#L{i}",
                }
            )
    return filas


def verificar_campos(textos):
    total = 0
    for sig, campos in schema._FIELDS.items():
        for ruta, regla in campos.items():
            url = regla["source"]
            archivo, linea = url.removeprefix(BASE).split("#L")
            etiqueta = ruta.replace(r"\[]", "").split("\\")[-1]
            if etiqueta not in textos[archivo][int(linea) - 1]:
                raise ValueError(f"No coincide la fuente de {sig} {ruta} en {url}")
            total += 1
    return total


def guardar(nombre, filas, verificar):
    out = io.StringIO(newline="")
    escritor = csv.DictWriter(out, fieldnames=list(filas[0]), lineterminator="\n")
    escritor.writeheader()
    escritor.writerows(filas)
    destino = DOCS / nombre
    if verificar:
        if destino.read_text(encoding="utf-8") != out.getvalue():
            raise ValueError(f"Mapa desactualizado en {destino}")
    else:
        destino.write_bytes(out.getvalue().encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raiz", type=Path)
    parser.add_argument("--check", action="store_true", help="comparar sin sobrescribir los CSV")
    parser.add_argument(
        "--jvcl",
        type=Path,
        help="Clon de JVCL de la compilación para cotejar también las funciones nativas",
    )
    args = parser.parse_args()
    textos = fuentes(args.raiz)
    usados = referencias()
    api = inventariar_api(textos, usados)
    ventana = interfaz(textos)
    campos = verificar_campos(textos)
    firmas, constantes = verificar_firmas(textos, jvcl=args.jvcl)
    auxiliares = {
        m[1].lower()
        for linea in textos[AUXILIAR]
        if (m := re.search(r"^\s*AddFunction\('[^']+',\s*'(\w+)'", linea))
    }
    guardar("COBERTURA-xEdit.csv", api, args.check)
    guardar("INTERFAZ-xEdit.csv", ventana, args.check)
    print(
        json.dumps(
            {
                "commit": COMMIT,
                "plantillas": len(programas()),
                "jvcl": construir.REVISION if args.jvcl else None,
                "funciones_con_argumentos_cotejados": firmas,
                "constantes_cotejadas": constantes,
                "identificadores": len(api),
                "referencias_en_plantillas": sum(
                    r["referencia_en_plantillas"] == "sí" for r in api
                ),
                "funciones_auxiliares_separadas": len(auxiliares),
                "campos_cotejados": campos,
                "firmas": len(schema._FIELDS),
                "controles": len(ventana),
                "handlers": len({r["handler"] for r in ventana}),
                "alcance_por_control": dict(Counter(r["alcance"] for r in ventana)),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
