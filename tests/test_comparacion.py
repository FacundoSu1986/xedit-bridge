"""Comparar árboles y manifiestos sin inferir un contexto distinto al elegido."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import Simulacion, perfil, simulado
from tests.test_authoring import DANO, mundo
from xedit_bridge import admission, config, mcp_server


class Diferencias(unittest.TestCase):
    def setUp(self):
        ruta = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = config.Config(ruta / "root", {})
        self.cfg.root.mkdir()
        self.m = mundo()
        self.primera = perfil(self.cfg, self.m)
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()

    def pedir(self, op, ok=True, **args):
        respuesta = self.server.dispatch("xedit_" + op, args)
        data = respuesta["structuredContent"]
        self.assertEqual(respuesta["isError"], not ok, str(data)[:600])
        return data.get("untrusted_data", {})

    def test_declaradas_directas_transitivas_e_inversas(self):
        self.m.archivo("Otro.esp", ["Ultimo.esp"])
        prof = perfil(self.cfg, self.m)
        with patch.object(admission, "snapshot_for", return_value=prof):
            datos = self.pedir("dependencies", plugin="ligero.esp")
            self.assertEqual(datos["direct_masters"], ["Skyrim.esm"])
            self.assertEqual(datos["direct_dependents"], ["Ultimo.esp"])
            self.assertEqual(datos["dependents"], ["Ultimo.esp", "Otro.esp"])
            self.assertEqual(
                self.pedir("dependencies", plugin="Otro.esp")["masters"],
                ["Skyrim.esm", "Ligero.esp", "Ultimo.esp"],
            )
            self.pedir("dependencies", False, plugin="Ausente.esp")

    def test_diferencia_de_capturas_distingue_cambios_de_posicion_y_de_bytes(self):
        m = self.m
        m.archivos[1:3] = reversed(m.archivos[1:3])
        m.archivos.pop()
        m.archivo("Nuevo.esp", ["Skyrim.esm"])
        m.por_nombre("Armas.esp").registros[0].ruta(DANO).v = 20
        otra = perfil(self.cfg, m)

        def obtener(cfg, snapshot_id=None):
            if snapshot_id == self.primera.snapshot_id:
                return self.primera
            if snapshot_id is None or snapshot_id == otra.snapshot_id:
                return otra
            raise ValueError("Captura ausente")

        with patch.object(admission, "snapshot_for", side_effect=obtener):
            base = self.primera.snapshot_id
            diff = self.pedir("snapshot_diff", base_snapshot_id=base)
            self.assertEqual(diff["snapshot_id"], otra.snapshot_id)
            self.assertEqual(diff["added"], ["Nuevo.esp"])
            self.assertEqual(diff["removed"], ["Ultimo.esp"])
            self.assertEqual([r["plugin"] for r in diff["changed"]], ["Armas.esp"])
            self.assertCountEqual(
                [r["plugin"] for r in diff["reordered"]], ["Armas.esp", "Ligero.esp"]
            )
            same = self.pedir("snapshot_diff", base_snapshot_id=base, snapshot_id=base)
            self.assertTrue(same["same_content"])
            self.pedir("snapshot_diff", False, base_snapshot_id="0" * 16)

    @unittest.skipUnless(host(), "Requiere intérprete")
    def test_comparacion_completa_en_una_sola_apertura_y_sin_campos_previos(self):
        with simulado(self.cfg, self.primera) as sim:
            izquierda = {"ident": "Skyrim.esm:012EB7"}
            derecha = {**izquierda, "plugin": "Armas.esp"}
            data = self.pedir("compare", left=izquierda, right=derecha)
            self.assertEqual(len(sim.sesiones), 1)
            self.assertTrue(data["same_record"])
            self.assertEqual(data["changes"], [{"path": DANO, "before": "7", "after": "9"}])
            self.assertEqual(data["right"]["file"], "Armas.esp")
            self.assertTrue(self.pedir("compare", left=derecha, right=derecha)["identical"])
            self.assertFalse(
                self.pedir("compare", left=derecha, right={"ident": "Daga"})["same_record"]
            )
            self.pedir("compare", False, left=izquierda, right={"ident": "Cofre"})
            self.pedir(
                "compare", False, left=izquierda, right={**izquierda, "plugin": "Ligero.esp"}
            )
            self.pedir("compare", False, left=izquierda, right={"ident": "Daga", "timeout": 5})

    @unittest.skipUnless(host(), "Requiere intérprete")
    def test_comparacion_incompleta_nunca_significa_igualdad(self):
        original = Simulacion.run

        def truncado(self, *args, **kw):
            res = original(self, *args, **kw)
            res.data["results"][1]["tree_truncated"] = True
            return res

        with patch.object(Simulacion, "run", truncado), simulado(self.cfg, self.primera):
            reg = {"ident": "IronSword"}
            self.pedir("compare", False, left=reg, right=reg)
