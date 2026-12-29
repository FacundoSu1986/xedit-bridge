"""Listas ganadoras, detección de ciclos y verificación de parches reabiertos."""

import tempfile
import unittest
from pathlib import Path

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import mundo, plan
from xedit_bridge import authoring, leveled, ops
from xedit_bridge.config import Config


def incluir(lista, objetivo):
    series = lista.hijo("Leveled List Entries")
    en = series.nueva() if series else lista.agregar("Leveled List Entries").hijos[0]
    en.ruta(r"LVLO\Level").v = 1
    en.ruta(r"LVLO\Count").v = 1
    en.ruta(r"LVLO\Reference").v = objetivo.identidad


@unittest.skipUnless(host(), "Requiere intérprete")
class ListasCirculares(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = Config(base / "root", {})
        self.cfg.root.mkdir()
        self.destino = base / "salida" / "Prueba.esp"
        authoring.enable(self.cfg, self.destino.parent)
        self.m = mundo()
        src = self.m.por_nombre("Skyrim.esm")
        self.a = src.propio(("Skyrim.esm", 0x9000))
        self.b = src.nuevo("LVLI", 0x9001)
        self.b.agregar("EDID").v = "Segunda"
        self.c = src.nuevo("LVLI", 0x9002)
        self.c.agregar("EDID").v = "Tercera"
        self.arma = src.propio(("Skyrim.esm", 0x12EB7))
        incluir(self.a, self.b)
        incluir(self.b, self.c)
        incluir(self.c, self.arma)
        self.api = ops.Ops(self.cfg)

    def conectar(self):
        self.prof = perfil(self.cfg, self.m)
        self.sim = self.enterContext(simulado(self.cfg, self.prof))

    def consultar(self, **kwargs):
        r = self.api.list_cycles(snapshot_id=self.prof.snapshot_id, **kwargs)
        self.assertTrue(r.ok, r.errors)
        self.assertEqual(r.data["snapshot_id"], self.prof.snapshot_id)
        return r.data

    def parche(self, objetivo):
        return authoring.build(
            self.cfg,
            plan(
                {
                    "record": "Tercera",
                    "edits": [
                        {
                            "action": "add",
                            "path": "Leveled List Entries",
                            "fields": {
                                r"LVLO\Level": 2,
                                r"LVLO\Count": 1,
                                r"LVLO\Reference": {"ref": objetivo},
                            },
                        }
                    ],
                }
            ),
        )

    def test_misma_sublista_accesible_por_dos_caminos_es_valida(self):
        incluir(self.a, self.c)
        self.conectar()
        informe = self.consultar()
        self.assertTrue(informe["clean"])
        self.assertTrue(informe["coverage_complete"])
        self.assertEqual(informe["checked_lists"], 3)
        self.assertEqual(informe["cycles"], [])

    def test_detecta_una_vuelta_a_traves_de_un_override_y_devuelve_claves_estables(self):
        final = self.m.por_nombre("Armas.esp").nuevo("LVLI", 0x9002, "Skyrim.esm")
        final.copiar_de(self.c)
        incluir(final, self.a)
        self.conectar()
        informe = self.consultar()
        self.assertFalse(informe["clean"])
        self.assertTrue(informe["coverage_complete"])
        serie = informe["cycles"][0]
        self.assertEqual(serie[0], serie[-1])
        self.assertEqual(
            {x["record_key"] for x in serie},
            {"Skyrim.esm:009000", "Skyrim.esm:009001", "Skyrim.esm:009002"},
        )
        self.assertIn("Armas.esp", {x["winner_file"] for x in serie})

    def test_ignora_ciclo_en_version_que_perdio(self):
        incluir(self.c, self.a)
        final = self.m.por_nombre("Armas.esp").nuevo("LVLI", 0x9002, "Skyrim.esm")
        incluir(final, self.arma)
        self.conectar()
        self.assertTrue(self.consultar()["clean"])

    def test_informe_limitado_sigue_anunciando_todos_los_ciclos_encontrados(self):
        incluir(self.a, self.a)
        incluir(self.c, self.c)
        self.conectar()
        respuesta = self.consultar(limit=1)
        self.assertFalse(respuesta["clean"])
        self.assertTrue(respuesta["truncated"])
        self.assertEqual(len(respuesta["cycles"]), 1)
        self.assertGreaterEqual(respuesta["cycle_edges"], 2)

    def test_parche_bloquea_referencia_circular_directa_e_indirecta(self):
        self.conectar()
        for nombre in ["LItemSword", "Tercera"]:
            with self.subTest(nombre=nombre):
                informe = self.parche(nombre)
                self.assertFalse(informe["ok"])
                self.assertIn("circular", " ".join(informe["errors"]).lower())
                self.assertFalse(self.destino.exists())

    def test_no_se_bloquea_un_parche_por_otro_ciclo_ajeno(self):
        incluir(self.a, self.a)
        self.conectar()
        informe = self.parche("Daga")
        self.assertTrue(informe["ok"], informe.get("errors"))
        self.assertTrue(informe["leveled_lists"]["clean"])
        self.assertEqual(informe["leveled_lists"]["checked_lists"], 1)
        self.assertTrue(self.destino.exists())

    def test_un_enlace_roto_impide_declarar_el_recorrido_completo(self):
        self.c.hijo("Leveled List Entries").hijos[0].ruta(r"LVLO\Reference").v = (
            "Skyrim.esm",
            0x111111,
        )
        self.conectar()
        r = self.consultar()
        self.assertFalse(r["coverage_complete"])
        self.assertFalse(r["clean"])
        self.assertEqual(r["unresolved"], 1)


class Grafo(unittest.TestCase):
    def test_analisis_profundo_sin_recursion_y_rechazo_de_aristas_perdidas(self):
        nodes = [
            {
                "formid": f"{n:08X}",
                "record_key": f"A.esm:{n:06X}",
                "winner_file": "B.esp",
                "sig": "LVLI",
                "links": [f"{n + 1:08X}"],
            }
            for n in range(5000)
        ]
        graph = {
            "nodes": nodes,
            "count": len(nodes),
            "finished": True,
            "entries": len(nodes),
            "unresolved": 0,
        }
        with self.assertRaisesRegex(ValueError, "links"):
            leveled.analyze(graph, 1)
        nodes[-1]["links"] = [nodes[0]["formid"]] * 100
        graph["entries"] += 99
        lectura = leveled.analyze(graph, 100)
        self.assertEqual(lectura["cycle_edges"], 100)
        self.assertEqual(len(lectura["cycles"]), 1)
        self.assertTrue(lectura["truncated"])
        with self.assertRaisesRegex(ValueError, "nodes"):
            leveled.analyze({**graph, "nodes": []}, 3)
