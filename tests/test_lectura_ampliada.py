"""Cobertura por índice, identidad, esquemas y paginación sin perder registros."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import DANO, mundo
from xedit_bridge import admission, config, mcp_server, ops


def anidados():
    m = mundo()
    base = m.por_nombre("Skyrim.esm")
    exterior = base.nuevo("WRLD", 0x1234)
    celda = base.nuevo("CELL", 0x1235)
    celda.contenedores = [exterior.identidad]
    base.nuevo("CELL", 0x1236)
    tema = base.nuevo("DIAL", 0x1333)
    for indice, firma in enumerate(("REFR", "NAVM", "ACHR", "INFO")):
        orig = base.nuevo(firma, 0x2000 + indice)
        orig.contenedores = (
            [tema.identidad] if firma == "INFO" else [celda.identidad, exterior.identidad]
        )
        copia = m.por_nombre("Armas.esp").nuevo(firma, 0x2000 + indice, "Skyrim.esm")
        copia.contenedores = orig.contenedores
    return m


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Lectura(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = config.Config(self.raiz / "root", {})
        self.cfg.root.mkdir()
        self.orden = mundo()
        self.api = ops.Ops(self.cfg)
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()

    def conectar(self, m=None):
        self.prof = perfil(self.cfg, m or self.orden)
        self.sim = self.enterContext(simulado(self.cfg, self.prof))

    def pedir(self, operacion, *args, **kwargs):
        r = getattr(self.api, operacion)(*args, **kwargs)
        self.assertTrue(r.ok, r.errors)
        return r.data

    def mcp(self, name, ok=True, **args):
        r = self.server.dispatch("xedit_" + name, args)
        self.assertEqual(not r["isError"], ok, r["structuredContent"])
        return r["structuredContent"].get("untrusted_data", {})

    def test_indice_encuentra_exteriores_dialogos_referencias_y_sus_conflictos(self):
        self.conectar(anidados())
        for firma in ("REFR", "ACHR", "NAVM", "INFO"):
            with self.subTest(firma):
                datos = self.pedir("query", firma)
                self.assertEqual(len(datos["records"]), 1)
                r = datos["records"][0]
                self.assertEqual(r["file"], "Armas.esp")
                self.assertEqual(r["parents"][0]["sig"], "DIAL" if firma == "INFO" else "CELL")
                conflicto = self.pedir("conflicts", firma)
                self.assertEqual(conflicto["conflicts"][0]["record_key"], r["record_key"])
        self.assertEqual(self.pedir("query", "CELL")["count"], 2)
        celdas = self.mcp("scan", parent="Skyrim.esm:1234")
        self.assertEqual({x["sig"] for x in celdas["records"]}, {"CELL", "REFR", "ACHR", "NAVM"})
        self.assertTrue(celdas["coverage_complete"])
        self.assertEqual(self.pedir("contents", "Skyrim.esm")["type_counts"]["INFO"], 1)

    def test_las_dos_direcciones_respetan_version_offset_y_clave_estable(self):
        base = self.orden.por_nombre("Skyrim.esm")
        for i in range(3):
            base.nuevo("CONT", 0xA000 + i).agregar("Items").hijos[0].ruta("CNTO\\Item").v = (
                "Skyrim.esm",
                0x12EB7,
            )
        self.conectar()
        uno = self.pedir("references", "IronSword", limit=2)
        dos = self.pedir("references", "IronSword", limit=2, offset=uno["next_offset"])
        self.assertEqual(uno["total"], 4)
        self.assertFalse(dos["truncated"])
        self.assertEqual(len({a["record_key"] for a in uno["references"] + dos["references"]}), 4)
        salientes = self.pedir(
            "references", "Skyrim.esm:12EB7", plugin="Armas.esp", direction="outgoing"
        )
        self.assertEqual(salientes["file"], "Armas.esp")
        self.assertEqual(salientes["references"][0]["record_key"], "Skyrim.esm:01E711")
        self.assertFalse(self.api.references("Skyrim.esm:12EB7", plugin="Ligero.esp").ok)
        self.assertFalse(self.api.references("IronSword", direction="otra").ok)

    def test_pagina_de_arbol_y_de_hijos(self):
        self.conectar()
        for op, limite, campo in [
            ("record", "max_nodes", "tree"),
            ("element", "max_children", "children"),
            ("conflict", "max_nodes", "winner_tree"),
        ]:

            def nodos(datos):
                return datos["record"][0][campo] if op == "record" else datos[campo]

            esperado = nodos(self.pedir(op, "IronSword"))
            datos = self.pedir(op, "IronSword", **{limite: 3})
            juntos = nodos(datos)
            while datos.get("truncated"):
                datos = self.pedir(op, "IronSword", offset=datos["next_offset"], **{limite: 3})
                juntos += nodos(datos)
            self.assertEqual(esperado, juntos)

    def test_cursor_fija_captura_y_argumentos(self):
        self.conectar()
        uno = self.mcp("query", signature="WEAP", limit=1)
        cursor = uno["next_cursor"]
        self.mcp("query", False, signature="CONT", limit=1, cursor=cursor)
        self.mcp("query", False, signature="WEAP", limit=1, cursor=cursor, offset=1)
        self.mcp("query", False, signature="WEAP", limit=1, cursor=cursor, snapshot_id="0" * 16)
        dos = self.mcp("query", signature="WEAP", limit=1, cursor=cursor)
        self.assertNotEqual(uno["records"], dos["records"])
        self.assertEqual(dos["snapshot_id"], uno["snapshot_id"])
        with patch.object(admission, "snapshot_for", side_effect=ValueError("copia retirada")):
            self.mcp("query", False, signature="WEAP", limit=1, cursor=cursor)

    def test_resuelve_version_y_enumera_colisiones_sin_elegir_sola(self):
        self.orden.por_nombre("Ultimo.esp").nuevo("WEAP", 0x810).agregar("EDID").v = "IronSword"
        self.conectar()
        datos = self.mcp("resolve", ident="IronSword")
        self.assertTrue(datos["ambiguous"])
        self.assertEqual(
            {c["record_key"] for c in datos["candidates"]},
            {"Skyrim.esm:012EB7", "Ultimo.esp:000810"},
        )
        self.assertNotIn("resolved", datos)
        datos = self.mcp("resolve", ident="Skyrim.esm:12EB7", plugin="Armas.esp")
        self.assertEqual(datos["resolved"]["file"], "Armas.esp")
        self.assertEqual(datos["resolved"]["origin_file"], "Skyrim.esm")
        self.mcp("resolve", False, ident="Skyrim.esm:12EB7", plugin="Ligero.esp")

    def test_esquema_distingue_fuente_de_definiciones_y_observacion_real(self):
        self.conectar()
        catalogo = self.mcp("schema")
        self.assertIn("WEAP", [r["signature"] for r in catalogo["definitions"]])
        campo = self.mcp("schema", ident="IronSword", path="DNAM - Data\\Animation Type")
        self.assertEqual(campo["options"][7], "Bow")
        self.assertTrue(campo["engine_observed"])
        campo = self.mcp("schema", ident="IronSword", path=DANO)
        self.assertEqual(campo["constraints"]["maximum"], 65535)
        self.assertFalse(campo["constraints"]["engine_observed"])
        campo = self.mcp("schema", ident="IronSword", path="CNAM - Template")
        self.assertFalse(campo["exists"])
        self.assertEqual(campo["constraints"]["targets"], ["WEAP"])
        self.assertTrue(campo["constraints"]["optional"])
        self.assertTrue(self.mcp("schema", ident="IronSword", path="KWDA")["can_contain_formids"])
        self.mcp("schema", False, path="DATA")
