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
