"""Índice de exteriores de Skyrim sobre la versión consultada y sus contenedores."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_lectura_ampliada import anidados
from xedit_bridge import config, mcp_server


def situar(registro, *coords):
    data = registro.agregar("DATA")
    for eje, valor in zip("XYZ", coords, strict=True):
        data.ruta("Position\\" + eje).v = valor


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Exteriores(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config(
            Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(), {}
        )
        mundo = anidados()
        base = mundo.por_nombre("Skyrim.esm")
        mod = mundo.por_nombre("Armas.esp")
        exterior = base.propio(("Skyrim.esm", 0x1235))
        casilla = exterior.agregar("XCLC")
        casilla.hijo("X").v = -1
        casilla.hijo("Y").v = 1
        situar(base.propio(("Skyrim.esm", 0x2000)), -4096.5, 0, 50)
        situar(mod.propio(("Skyrim.esm", 0x2000)), -4096, 4096, 50.25)
        situar(mod.propio(("Skyrim.esm", 0x2002)), -0.25, 8191.75, -1)
        interior = base.nuevo("REFR", 0x2221)
        interior.contenedores = [("Skyrim.esm", 0x1236)]
        situar(interior, -4096, 4096, 50)
        otro = base.nuevo("WRLD", 0x7777)
        celda = base.nuevo("CELL", 0x7778)
        celda.contenedores = [otro.identidad]
        ref = base.nuevo("REFR", 0x7779)
        ref.contenedores = [celda.identidad, otro.identidad]
        situar(ref, -1000, 5000, 0)
        vacio = base.nuevo("REFR", 0x7790)
        vacio.contenedores = ref.contenedores
        self.prof = perfil(self.cfg, mundo)
        self.sim = self.enterContext(simulado(self.cfg, self.prof))
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()
        self.addCleanup(self.server.close)
        self.consulta = {"parent": "Skyrim.esm:1234", "where": {"grid": {"x": -1, "y": 1}}}

    def rpc(self, nombre, ok=True, **args):
        resp = self.server.dispatch("xedit_" + nombre, args)
        self.assertEqual(not resp["isError"], ok, str(resp["structuredContent"])[:800])
        return resp["structuredContent"].get("untrusted_data", {})

    def test_celda_y_referencias_por_posicion_incluido_el_borde_negativo(self):
        datos = self.rpc("scan", **self.consulta)
        registros = {r["sig"]: r for r in datos["records"]}
        self.assertEqual(set(registros), {"CELL", "REFR", "ACHR"})
        self.assertEqual(len(datos["records"]), 3)
        self.assertEqual(registros["CELL"]["grid_source"], "XCLC")
        self.assertEqual(registros["ACHR"]["grid_source"], r"DATA\Position")
        self.assertEqual(registros["ACHR"]["grid"], {"x": -1, "y": 1})
        self.assertEqual(registros["REFR"]["position"], [-4096, 4096, 50.25])
        misma_posicion = self.rpc("scan", where=self.consulta["where"])
        self.assertEqual(misma_posicion["count"], 4)

    def test_no_se_mezclan_la_version_anterior_el_interior_y_la_posicion_ausente(self):
        antes = self.rpc("scan", plugin="Skyrim.esm", where={"grid": {"x": -2, "y": 0}})
        self.assertEqual([r["record_key"] for r in antes["records"]], ["Skyrim.esm:002000"])
        self.assertEqual(self.rpc("scan", where={"grid": {"x": 0, "y": 0}})["count"], 0)
        interno = self.rpc("record", ident="Skyrim.esm:2221")["record"][0]
        self.assertEqual(interno["position"], [-4096, 4096, 50])
        self.assertNotIn("grid", interno)
        vacio = self.rpc("record", ident="Skyrim.esm:7790")["record"][0]
        self.assertNotIn("position", vacio)
        self.assertNotIn("grid", vacio)

    def test_el_lote_en_memoria_aplica_el_mismo_filtro_antes_de_paginar(self):
        req = {"op": "scan", **self.consulta, "limit": 1, "offset": 1}
        simple = self.rpc("batch_read", requests=[req], timeout=5)["results"][0]
        sid = self.rpc("session", action="open", timeout=5)["session_id"]
        en_vivo = self.rpc("batch_read", requests=[req], session_id=sid, timeout=5)["results"][0]
        self.assertEqual(len(en_vivo["records"]), 1)
        self.assertEqual(en_vivo["records"], simple["records"])
        self.assertTrue(en_vivo["truncated"])
        self.rpc("session", action="close", session_id=sid, timeout=5)

    def test_limites_de_la_grilla_y_tipos_estrictos(self):
        for grid in (
            [],
            {},
            {"x": 1},
            {"x": True, "y": 0},
            {"x": 0, "y": 32768},
            {"x": -32769, "y": 1},
            {"x": 0, "y": 0.0},
            {"x": 0, "y": 1, "z": 2},
        ):
            with self.subTest(grid=grid):
                self.rpc("scan", False, where={"grid": grid})
                self.rpc("batch_read", False, requests=[{"op": "scan", "where": {"grid": grid}}])
        self.assertEqual(self.sim.sesiones, [])

    def test_ningun_campo_de_la_solicitud_puede_pisar_las_coordenadas(self):
        for campo in ("grid", "Grid_Source", "position"):
            with self.subTest(campo=campo):
                self.rpc("scan", False, fields=[campo])
                self.rpc("batch_read", False, requests=[{"op": "scan", "fields": [campo]}])
        self.assertEqual(self.sim.sesiones, [])
