"""Una escritura inequívoca o una explicación de por qué no lo es."""

import tempfile
import unittest
from pathlib import Path

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import DANO, cambio, mundo, plan
from xedit_bridge import authoring, ops, workflows
from xedit_bridge.config import Config


class Plan(unittest.TestCase):
    def test_receta_acepta_un_id_local_hexadecimal_con_prefijo(self):
        receta = {
            "editor_id": "HacerAlgo",
            "workbench": "Forja",
            "product": "Espada",
            "count": 1,
            "ingredients": [
                {"item": "Ligero.esp:$801", "count": 3},
                {"item": "ligero.esp:0801", "count": 4},
            ],
        }
        ediciones = workflows.plan("xedit_recipe", {"name": "Mi", "recipes": [receta]})["records"][
            0
        ]["edits"]
        self.assertEqual(len(ediciones), 4)
        self.assertEqual(ediciones[-1]["fields"][r"CNTO\Count"], 7)
        # Ocho cifras pertenecen al orden de carga. No sumar antes de resolver.
        receta["ingredients"][0]["item"] = "Ligero.esp:00000801"
        distintos = workflows.plan("xedit_recipe", {"name": "Mi", "recipes": [receta]})["records"][
            0
        ]["edits"]
        self.assertEqual(len(distintos), 5)

    def test_plan_bloquea_nombres_reservados_y_metadatos_con_nuls(self):
        for item in [
            {"name": "CON.esp"},
            {"name": "Lpt1.algo.esp"},
            {"author": "texto\x00perdido"},
            {"author": False},
            {"description": {}},
            {"records": [{"record": "IronSword", "edits": [{"path": "FULL", "text": "hola\x00"}]}]},
        ]:
            with self.subTest(item=item), self.assertRaises(authoring.PlanError):
                authoring.compile_plan({**plan(cambio()), **item})


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Ambiguedad(unittest.TestCase):
    def setUp(self):
        ruta = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = Config(ruta / "root", {})
        self.cfg.root.mkdir()
        self.m = mundo()

    def conectar(self):
        self.enterContext(simulado(self.cfg, perfil(self.cfg, self.m)))

    def parche(self, registro):
        return authoring.build(self.cfg, plan(registro), preview=True)

    def test_dos_registros_con_mismo_nombre_en_un_solo_archivo(self):
        self.m.por_nombre("Ultimo.esp").nuevo("WEAP", 0x802).agregar("EDID").v = "DAGA"
        self.conectar()
        api = ops.Ops(self.cfg)
        self.assertTrue(api.resolve("Daga").data["ambiguous"])
        for origen in (None, "Ultimo.esp"):
            self.assertFalse(api.record("Daga", plugin=origen).ok)
        self.assertFalse(self.parche(cambio(registro="Daga"))["ok"])
        self.assertTrue(self.parche(cambio(registro="Ultimo.esp:800"))["ok"])

    def test_usar_el_nombre_viejo_de_un_ganador_renombrado_requiere_clave(self):
        self.m.por_nombre("Armas.esp").registros[0].hijo("EDID").v = "EspadaSinNombre"
        self.conectar()
        self.assertFalse(self.parche(cambio(registro="IronSword"))["ok"])
        self.assertTrue(self.parche(cambio(registro="EspadaSinNombre"))["ok"])

    def test_quitar_una_referencia_no_debe_borrar_varios_niveles_por_error(self):
        lista = self.m.por_nombre("Skyrim.esm").propio(("Skyrim.esm", 0x9000))
        entradas = lista.agregar("Leveled List Entries")
        for i, en in enumerate((entradas.hijos[0], entradas.nueva())):
            en.ruta(r"LVLO\Level").v = i + 1
            en.ruta(r"LVLO\Count").v = 1
            en.ruta(r"LVLO\Reference").v = ("Skyrim.esm", 0x12EB7)
        self.conectar()
        quitar = {"action": "remove", "path": "Leveled List Entries", "ref": "IronSword"}
        registro = {"record": "LItemSword", "edits": [quitar]}
        fallo = self.parche(registro)
        self.assertFalse(fallo["ok"])
        self.assertIn("all_matches", " ".join(fallo["errors"]))
        quitar["all_matches"] = True
        bien = self.parche(registro)
        self.assertTrue(bien["ok"], bien["errors"])

    def test_la_copia_de_un_bloque_no_puede_anular_una_edicion_anterior(self):
        self.conectar()
        pedido = {
            "record": "IronSword",
            "edits": [
                {"path": DANO, "value": 13},
                {"action": "copy", "path": "DATA", "from": "Skyrim.esm"},
            ],
        }
        self.assertFalse(self.parche(pedido)["ok"])
