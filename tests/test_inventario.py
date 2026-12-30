"""Los mapas de 4.1.5f deben coincidir con las plantillas y el catálogo MCP actual."""

import csv
import unittest
from pathlib import Path

from scripts import inventario
from xedit_bridge import mcp_server


def leer(nombre):
    with (Path(__file__).resolve().parents[1] / "docs" / nombre).open(
        encoding="utf-8-sig", newline=""
    ) as archivo:
        return list(csv.DictReader(archivo))


class Inventario(unittest.TestCase):
    def test_las_referencias_estaticas_corresponden_al_codigo_actual(self):
        filas = leer("COBERTURA-xEdit.csv")
        self.assertEqual(len(filas), 290)
        self.assertEqual(len({r["identificador"].lower() for r in filas}), 290)
        usados = inventario.referencias()
        for r in filas:
            self.assertIn(inventario.COMMIT, r["url"])
            presente = r["identificador"].casefold() in usados
            self.assertEqual(presente, r["referencia_en_plantillas"] == "sí", r)
        self.assertTrue({"assigntemplatebyindex", "recordbyindex", "childrenof"} <= usados)
        self.assertFalse({"executecaptureconsoleoutput", "removefilter", "jumpto"} & usados)

    def test_cotejo_de_funciones_del_host_adaptador_y_enumeraciones(self):
        datos = {
            inventario.ADAPTADOR: [
                "AddFunction(cUnit, 'Consultar', Leer, 2, [varEmpty, varEmpty], varEmpty);",
                "AddConst(cUnit, 'etEjemplo', ord(etEjemplo));",
            ],
            inventario.HOST: [
                "if SameText(Identifier, 'ConOpciones') and (Args.Count in [3, 4]) then begin",
                "else if SameText(Identifier, 'PorIndice') then begin",
                "  if (Args.Count = 1) and VarIsNumeric(Args.Values[0]) then begin",
            ],
            inventario.AUXILIAR: [],
            inventario.TIPOS: ["TwbElementType = (etFile, etEjemplo);"],
        }
        tabla = {
            "funciones": {"Consultar": [2], "ConOpciones": [3, 4], "PorIndice": [1]},
            "nativas": {},
            "constantes": {"etEjemplo": 1},
        }
        self.assertEqual(inventario.verificar_firmas(datos, tabla), (3, 1))
        for grupo, nombre, nuevo in (
            ("funciones", "Consultar", [1]),
            ("funciones", "ConOpciones", [2, 3]),
            ("funciones", "PorIndice", [2]),
            ("funciones", "Desconocida", [1]),
            ("constantes", "etEjemplo", 2),
        ):
            with self.subTest(nombre=nombre), self.assertRaisesRegex(ValueError, nombre):
                inventario.verificar_firmas(
                    datos, {**tabla, grupo: {**tabla[grupo], nombre: nuevo}}
                )

    def test_ventana_principal_sin_herramientas_inventadas(self):
        filas = leer("INTERFAZ-xEdit.csv")
        self.assertEqual(len(filas), 161)
        self.assertEqual(len(set(r["handler"] for r in filas)), 114)
        self.assertEqual(len(set(r["control"] for r in filas)), len(filas))
        catalogo = [*mcp_server.TOOLS, *mcp_server.WRITE_TOOLS, mcp_server.REFRESH_TOOL]
        validas = {t["name"] for t in catalogo}
        for fila in filas:
            with self.subTest(control=fila["control"]):
                self.assertIn(inventario.COMMIT, fila["url"])
                self.assertTrue(fila["alcance"])
                self.assertTrue(fila["detalle"])
                self.assertEqual(fila["alcance"] in ("datos", "parcial"), bool(fila["herramienta"]))
                if fila["herramienta"]:
                    self.assertIn(fila["herramienta"], validas)
                if fila["handler"] == "mniNavApplyScriptClick":
                    self.assertEqual(fila["alcance"], "excluido")
