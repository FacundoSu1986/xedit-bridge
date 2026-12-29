"""Sesiones de lectura por lotes, sin ejecutar instrucciones del cliente."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import DANO, mundo
from xedit_bridge import config, mcp_server


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Lotes(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = config.Config(root, {})
        self.prof = perfil(self.cfg, mundo())
        self.sim = self.enterContext(simulado(self.cfg, self.prof))
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()

    def lote(self, *requests, ok=True, **params):
        resp = self.server.dispatch("xedit_batch_read", dict(requests=list(requests), **params))
        self.assertEqual(not resp["isError"], ok, str(resp["structuredContent"])[:800])
        return resp["structuredContent"].get("untrusted_data", {})

    def test_una_sesion_mixta_y_un_solo_orden(self):
        datos = self.lote(
            {"op": "resolve", "ident": "Skyrim.esm:12EB7"},
            {"op": "record", "ident": "IronSword", "max_nodes": 2},
            {"op": "element", "ident": "IronSword", "path": DANO},
            {"op": "schema", "ident": "IronSword", "path": DANO},
            {"op": "query", "signature": "WEAP", "limit": 1},
            {"op": "scan", "signature": "WEAP", "fields": [DANO]},
            {"op": "references", "ident": "Skyrim.esm:12EB7", "direction": "outgoing"},
            {"op": "conflict", "ident": "IronSword", "fields": [DANO]},
            {"op": "conflicts", "signature": "WEAP"},
            {"op": "plugin_contents", "plugin": "Armas.esp"},
            {"op": "plugins"},
            {"op": "schema", "signature": "WEAP"},
            snapshot_id=self.prof.snapshot_id,
        )
        self.assertEqual(len(self.sim.sesiones), 1)
        self.assertEqual(datos["snapshot_id"], self.prof.snapshot_id)
        self.assertTrue(datos["order_matches"])
        items = datos["results"]
        self.assertEqual(len(items), 12)
        self.assertTrue(all(i["ok"] for i in items))
        self.assertEqual(items[0]["resolved"]["winner_file"], "Armas.esp")
        self.assertEqual(items[1]["next_offset"], 2)
        self.assertEqual(items[2]["value"], "9")
        self.assertEqual(items[3]["constraints"]["maximum"], 65535)
        self.assertIn("next_cursor", items[4])
        self.assertEqual(items[5]["count"], 2)
        self.assertEqual(items[6]["references"][0]["sig"], "KYWD")
        self.assertEqual(items[7]["diff"][0]["winner_value"], "9")
        self.assertEqual(items[8]["count"], 1)
        self.assertEqual(items[9]["type_counts"]["WEAP"], 1)
        self.assertEqual(items[11]["definitions"][0]["signature"], "WEAP")

    def test_error_en_un_item_no_oculta_los_demas(self):
        datos = self.lote(
            {"op": "record", "ident": "NoExiste"},
            {"op": "element", "ident": "IronSword", "path": DANO},
            ok=False,
        )
        self.assertEqual(len(self.sim.sesiones), 1)
        self.assertFalse(datos["results"][0]["ok"])
        self.assertEqual(datos["results"][1]["value"], "9")
        self.assertFalse(datos["complete"])

    def test_pedido_desconocido_no_inicia_motor(self):
        for malo in (
            {"op": "patch_create"},
            {"op": "run_pascal"},
            {"op": "record", "ident": "algo", "code": "x"},
            {"op": "record", "ident": "algo", "snapshot_id": "b" * 16},
            {"op": "query", "signature": "WEAP", "limit": 0},
        ):
            self.lote({"op": "record", "ident": "IronSword"}, malo, ok=False)
        self.lote(*([{"op": "plugins"}] * 33), ok=False)
        self.lote(ok=False)
        self.assertEqual(self.sim.sesiones, [])

    def test_texto_es_dato_en_todas_las_operaciones_del_lote(self):
        entrada = "s'; XB_Fail('bad'); // @OUT@ \\ @BODY@"
        datos = self.lote(
            {"op": "query", "signature": "WEAP", "edid_contains": entrada},
            {"op": "resolve", "ident": "IronSword"},
        )
        self.assertEqual(datos["results"][0]["records"], [])
        self.assertEqual(datos["results"][1]["resolved"]["record_key"], "Skyrim.esm:012EB7")

    def test_una_respuesta_incompleta_o_reordenada_se_rechaza(self):
        for defecto in ("results", "loaded_order"):

            def fallo(*args, **kwargs):
                result = self.sim.run(*args, **kwargs)
                result.data[defecto].pop()
                return result

            with patch.object(self.server.ops.bridge, "run", side_effect=fallo):
                self.lote({"op": "plugins"}, {"op": "resolve", "ident": "IronSword"}, ok=False)
