"""Filtros sobre registros y campos, con paginación aplicada al resultado."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_lectura_ampliada import anidados
from xedit_bridge import config, mcp_server


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Filtros(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config(
            Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(), {}
        )
        m = anidados()
        mod = m.por_nombre("Armas.esp")
        mod.propio(("Skyrim.esm", 0x2000)).agregar("NAME").v = ("Skyrim.esm", 0x12EB7)
        mod.propio(("Skyrim.esm", 0x2002)).agregar("NAME").v = ("Skyrim.esm", 0x12EB7)
        m.por_nombre("Ultimo.esp").nuevo("ACHR", 0x2002, "Skyrim.esm")
        self.prof = perfil(self.cfg, m)
        self.sim = self.enterContext(simulado(self.cfg, self.prof))
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()
        self.addCleanup(self.server.close)

    def rpc(self, nombre, ok=True, **args):
        resp = self.server.dispatch("xedit_" + nombre, args)
        self.assertEqual(not resp["isError"], ok, str(resp["structuredContent"])[:500])
        return resp["structuredContent"].get("untrusted_data", {})

    def test_escaneo_filtra_por_registro_base_y_enlace_con_clave_estable(self):
        filtro = {
            "base_key": "Skyrim.esm:12eb7",
            "base_signature": "WEAP",
            "deleted": False,
            "fields": [{"path": "NAME", "op": "links_to", "value": "SKYRIM.esm:$12EB7"}],
        }
        datos = self.rpc("scan", parent="Skyrim.esm:1235", where=filtro)
        self.assertEqual([r["sig"] for r in datos["records"]], ["REFR"])
        self.assertEqual(self.rpc("scan", where={**filtro, "base_signature": "MISC"})["count"], 0)

    def test_filtros_sobre_la_version_solicitada_antes_de_paginar(self):
        filtro = {
            "wins": False,
            "has_overrides": True,
            "is_master": True,
            "injected": False,
            "fields": [
                {"path": r"DATA\Damage", "op": "eq", "value": "7"},
                {"path": "EDID", "op": "contains", "value": "SWORd"},
            ],
        }
        r = self.rpc("scan", plugin="Skyrim.esm", where=filtro, signature="WEAP")
        self.assertEqual([fila["edid"] for fila in r["records"]], ["IronSword"])
        self.assertEqual(self.rpc("scan", signature="WEAP", where=filtro)["count"], 0)
        consulta = {
            "signature": "WEAP",
            "limit": 1,
            "where": {"scripted": False, "fields": [{"path": "FULL", "op": "absent"}]},
        }
        sin_nombre = self.rpc("scan", **consulta)
        self.assertEqual(sin_nombre["records"][0]["edid"], "Daga")
        self.assertFalse(sin_nombre["truncated"])
        consulta["where"] = {
            "initially_disabled": False,
            "persistent": False,
            "visible_when_distant": False,
        }
        cursor = self.rpc("scan", **consulta)["next_cursor"]
        siguiente = self.rpc("scan", **consulta, cursor=cursor)
        self.assertEqual(siguiente["records"][0]["edid"], "Daga")
        self.rpc("scan", False, **{**consulta, "where": {"deleted": False}}, cursor=cursor)

    def test_filtro_igual_en_lote_y_sesion_persistente(self):
        q = {
            "op": "scan",
            "signature": "WEAP",
            "where": {
                "fields": [
                    {"path": "FULL", "op": "exists"},
                    {"path": "EDID", "op": "ne", "value": "Daga"},
                ]
            },
        }
        lote = self.rpc("batch_read", requests=[q, {"op": "scan", "signature": "WEAP"}])
        sesion = self.rpc("session", action="open", timeout=5)["session_id"]
        vivo = self.rpc(
            "batch_read", requests=[q, {"op": "scan", "signature": "WEAP"}], session_id=sesion
        )
        self.assertEqual(lote["results"], vivo["results"])
        self.assertEqual([r["count"] for r in vivo["results"]], [1, 2])
        self.rpc("session", action="close", session_id=sesion)

    def test_propiedades_desconocidas_o_tipos_invalidos_no_se_ignoran(self):
        for where in (
            None,
            {"fields": [{"path": "EDID\u200b", "op": "exists"}]},
            {"base_signature": "WEAP\n"},
            {"deleted": "true"},
            {"deleted": 1},
            {"inventado": True},
            {"base_key": "IronSword"},
            {"fields": [{"path": "EDID", "op": "eval", "value": "x"}]},
            {"base_key": "Desconocido.esp:00801"},
            {"fields": [{"path": "EDID", "op": "exists", "value": ""}]},
            {"fields": [{"path": "EDID", "op": "eq"}]},
        ):
            with self.subTest(where=where):
                self.rpc("scan", False, where=where)
                self.rpc("batch_read", False, requests=[{"op": "scan", "where": where}])
        self.assertEqual(self.sim.sesiones, [])

    def test_vuelta_al_master_que_gana_un_conflicto(self):
        datos = self.rpc("scan", signature="ACHR", where={"identical_to_master": True})
        self.assertEqual(datos["count"], 1)
        self.assertTrue(
            self.rpc("conflicts", signature="ACHR")["conflicts"][0]["identical_to_master"]
        )
