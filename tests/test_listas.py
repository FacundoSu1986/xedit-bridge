"""Operaciones por posición, integridad de lecturas y protección de listas ordenadas."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.modelo import ErrorMotor, Motor
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import cambio, plan
from tests.test_lectura_ampliada import anidados
from xedit_bridge import authoring, ops
from xedit_bridge.config import Config

RESPUESTAS = "Responses"
NIVELES = "Leveled List Entries"
DIALOGO = "Skyrim.esm:002003"


def mover(indice, destino):
    return {"action": "move", "path": RESPUESTAS, "index": indice, "to_index": destino}


class Contrato(unittest.TestCase):
    def test_indices_ambiguos_ausentes_o_invalidos_se_rechazan(self):
        quitar = {"action": "remove", "path": NIVELES, "index": 1}
        for edicion in (
            mover(0, 0),
            mover(0, True),
            mover(-1, 3),
            mover(1, "0"),
            mover(1, None),
            {**quitar, "index": False},
            {**quitar, "ref": "Daga"},
            {**quitar, "all_matches": True},
            {**quitar, "path": NIVELES + r"\[1]"},
        ):
            with self.subTest(edicion=edicion), self.assertRaises(authoring.PlanError):
                authoring.compile_plan(plan({"record": DIALOGO, "edits": [edicion]}))

    def test_eleccion_de_plantilla_limitada_al_alta_de_una_entrada(self):
        for edicion in [
            {"path": "FULL", "value": "Otro", "template": "Item"},
            {"action": "add", "path": "Items", "value": "a", "template": ""},
            {"action": "add", "path": "Items", "value": "a", "template": False},
            {"action": "add", "path": "Items", "value": "a", "template": " \n "},
        ]:
            with self.subTest(edicion=edicion), self.assertRaises(authoring.PlanError):
                authoring.compile_plan(plan({"record": DIALOGO, "edits": [edicion]}))

    def test_no_se_autoriza_un_cambio_en_el_padre_de_un_subcampo(self):
        registro = authoring.compile_plan(plan(cambio()))["records"][0]
        self.assertFalse(authoring._planned("DATA - Game Data", registro))
        self.assertTrue(authoring._planned(r"DATA - Game Data\Damage", registro))

    def test_los_caracteres_invisibles_no_pueden_ocultar_un_cambio(self):
        for char in ("\u202e", "\u200b", "\u2066", "\u0085"):
            with self.subTest(char=char), self.assertRaises(authoring.PlanError):
                authoring.compile_plan(plan(cambio("FULL", "La" + char + "nza")))


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Listas(unittest.TestCase):
    def setUp(self):
        raiz = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = Config(raiz / "root", {})
        self.cfg.root.mkdir()
        self.destino = raiz / "pruebas" / "Prueba.esp"
        authoring.enable(self.cfg, self.destino.parent)
        self.m = anidados()
        info = self.m.por_nombre("Armas.esp").propio(("Skyrim.esm", 0x2003))
        respuestas = info.agregar(RESPUESTAS)
        for i, texto in enumerate(("Uno", "Dos", "Tres")):
            entrada = respuestas.nueva() if i else respuestas.hijos[0]
            entrada.agregar("NAM1").v = texto
        lista = self.m.por_nombre("Skyrim.esm").propio(("Skyrim.esm", 0x9000))
        entradas = lista.agregar(NIVELES)
        for i in range(3):
            en = entradas.nueva() if i else entradas.hijos[0]
            en.ruta(r"LVLO\Level").v = i + 1
            en.ruta(r"LVLO\Count").v = 1
            en.ruta(r"LVLO\Reference").v = ("Skyrim.esm", 0x12EB7)
        self.sim = self.enterContext(simulado(self.cfg, perfil(self.cfg, self.m)))

    def aplicar(self, registro, edicion, ok=True):
        r = authoring.build(self.cfg, plan({"record": registro, "edits": [edicion]}), preview=ok)
        self.assertEqual(r["ok"], ok, r.get("errors"))
        self.assertFalse(self.destino.exists())
        return r

    def test_valor_por_defecto_requiere_un_campo_existente_y_el_valor_revisado(self):
        pedido = {"path": r"DATA\Damage", "action": "default", "expected": "9"}
        r = self.aplicar("IronSword", pedido)
        self.assertEqual(r["records"][0]["changes"][0]["after"], "0")
        self.aplicar("IronSword", {**pedido, "expected": "7"}, False)
        self.aplicar("IronSword", {**pedido, "path": "DATA", "expected": ""}, False)
        self.aplicar("IronSword", {**pedido, "path": "DESC", "expected": ""}, False)
        with patch.object(Motor, "f_settodefault", return_value=None):
            self.aplicar("IronSword", pedido, False)
        with self.assertRaises(authoring.PlanError):
            authoring.compile_plan(
                plan({"record": "IronSword", "edits": [{"action": "default", "path": "FULL"}]})
            )

    def test_la_inspeccion_recupera_nombres_y_rutas_para_cotejar_con_la_ventana(self):
        api = ops.Ops(self.cfg)
        r = api.element("IronSword", r"DATA\Damage")
        self.assertTrue(r.ok, r.errors)
        self.assertEqual(r.data["name"], "Damage")
        self.assertEqual(api.element("IronSword", "DATA").data["element_signature"], "DATA")
        self.assertRegex(r.data["indexed_path"], r"^\[\d+\]\\\[\d+\]$")
        self.assertEqual(api.element("IronSword", r.data["indexed_path"]).data["value"], "9")
        self.assertIn("Armas.esp", r.data["full_path"])
        self.assertEqual(r.data["element_type"], "etValue")
        self.assertNotIn("add_templates", r.data)

    def test_plantilla_de_la_lista_elegida_antes_de_asignar_campos(self):
        api = ops.Ops(self.cfg)
        r = api.schema(ident="LItemSword", path=NIVELES)
        self.assertTrue(r.ok, r.errors)
        self.assertEqual(r.data["add_templates"], ["Leveled List Entry"])
        nuevo = {
            "action": "add",
            "path": NIVELES,
            "template": r.data["add_templates"][0],
            "fields": {r"LVLO\Count": 1, r"LVLO\Level": 23, r"LVLO\Reference": "Skyrim.esm:012EB7"},
        }
        creado = self.aplicar("LItemSword", nuevo)
        self.assertTrue(any(c["after"] == "23" for c in creado["records"][0]["changes"]))
        self.aplicar("LItemSword", {**nuevo, "template": "Otro tipo"}, False)
        with patch.object(Motor, "f_assigntemplatecount", return_value=2):
            self.aplicar("LItemSword", nuevo, False)
            self.aplicar("LItemSword", {k: v for k, v in nuevo.items() if k != "template"}, False)

    def test_mover_en_ambos_sentidos_respeta_el_orden_al_reabrir(self):
        for origen, destino, esperado in [
            (0, 2, ["Dos", "Tres", "Uno"]),
            (2, 0, ["Tres", "Uno", "Dos"]),
        ]:
            with self.subTest(origen=origen):
                informe = self.aplicar(DIALOGO, mover(origen, destino))
                cambios = informe["records"][0]["changes"]
                textos = [c["after"] for c in cambios if "NAM1" in c["path"]]
                self.assertEqual(textos, esperado)

    def test_no_reordenar_listas_que_ordena_el_motor_ni_posiciones_inexistentes(self):
        self.aplicar("LItemSword", {**mover(1, 0), "path": NIVELES}, False)
        self.aplicar(DIALOGO, mover(2, 3), False)
        self.aplicar("IronSword", {**mover(0, 1), "path": "DATA"}, False)
        self.aplicar(DIALOGO, {"action": "remove", "path": RESPUESTAS, "index": 3}, False)

    def test_el_motor_tiene_que_mover_la_entrada_solicitada(self):
        with patch.object(Motor, "f_movedown", return_value=None):
            self.aplicar(DIALOGO, mover(0, 1), False)
        with patch.object(Motor, "f_canmoveup", return_value=False):
            self.aplicar(DIALOGO, mover(1, 0), False)

    def test_quitar_una_sola_entrada_de_tres_que_apuntan_al_mismo_registro(self):
        for pedido in ({"path": NIVELES, "index": 1}, {"path": NIVELES + r"\[1]"}):
            with self.subTest(pedido=pedido):
                resultado = self.aplicar("LItemSword", {"action": "remove", **pedido})
                cambios = resultado["records"][0]["changes"]
                self.assertEqual(next(c["after"] for c in cambios if "LLCT" in c["path"]), "2")
                self.assertEqual(
                    next(
                        c["after"]
                        for c in cambios
                        if c["path"].endswith("Level") and "[1]" in c["path"]
                    ),
                    "3",
                )

    def test_una_lectura_fallida_no_equivale_a_texto_vacio(self):
        leer = Motor.f_geteditvalue

        def incompleto(motor, e):
            if e.nombre == "Weight":
                raise ErrorMotor("valor ilegible")
            return leer(motor, e)

        with patch.object(Motor, "f_geteditvalue", incompleto):
            lectura = ops.Ops(self.cfg).record("IronSword")
            self.assertFalse(lectura.ok)
            self.assertTrue(any(n.get("read_error") for n in lectura.data["record"][0]["tree"]))
            self.aplicar("IronSword", {"path": r"DATA\Damage", "value": 17}, False)
