"""Pruebas de modding que atraviesan MCP, Pascal, publicación y recaptura."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.modelo import Modelo
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import DANO, mundo
from tests.test_confirmacion import solicitud
from tests.test_lectura_ampliada import anidados
from xedit_bridge import admission, authoring, config, mcp_server


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Flujos(unittest.TestCase):
    def setUp(self):
        self.raiz = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = config.Config(self.raiz / "root", {})
        self.cfg.root.mkdir()
        self.destino = self.raiz / "mod" / "Taller.esp"
        authoring.enable(self.cfg, self.destino.parent)
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()

    def conectar(self, modelo):
        self.prof = perfil(self.cfg, modelo)
        self.sim = self.enterContext(simulado(self.cfg, self.prof))

    def pedir(self, nombre, ok=True, **args):
        resp = self.server.dispatch("xedit_" + nombre, args)
        self.assertEqual(not resp["isError"], ok, str(resp["structuredContent"])[:1000])
        return resp["structuredContent"].get("untrusted_data", {})

    def publicar(self, vista):
        self.assertFalse(self.destino.exists())
        self.pedir("patch_commit", **solicitud(vista))
        datos = self.prof.data_path
        (datos / self.destino.name).write_bytes(self.destino.read_bytes())
        return Modelo.desde(datos, [*self.prof.plugins, self.destino.name])

    def test_seguir_y_redirigir_solo_el_enlace_revisado_con_claves_estables(self):
        self.conectar(mundo())
        quien = self.pedir("references", ident="IronSword")["references"][0]
        registro = self.pedir("record", ident=quien["record_key"], plugin=quien["winner_file"])[
            "record"
        ][0]
        enlaces = [
            n
            for n in registro["tree"]
            if n.get("links_to", {}).get("record_key") == "Skyrim.esm:012EB7"
        ]
        self.assertEqual(len(enlaces), 1)
        fila = {
            "record": registro["record_key"],
            "path": enlaces[0]["p"],
            "expected_ref": enlaces[0]["links_to"]["record_key"],
            "ref": "Ultimo.esp:800",
        }
        self.pedir(
            "redirect", False, name="Taller", changes=[{**fila, "expected_ref": "Ligero.esp:801"}]
        )
        self.pedir("redirect", False, name="Taller", changes=[{**fila, "path": "FULL"}])
        self.pedir("redirect", False, name="Taller", changes=[{**fila, "ref": "Skyrim.esm:01E711"}])
        vista = self.pedir("redirect", name="Taller", changes=[fila])
        self.assertEqual(len(vista["records"][0]["changes"]), 1)
        proyecto = self.publicar(vista)
        cofre = proyecto.por_nombre("Taller.esp").registros[0]
        self.assertEqual(cofre.ruta(fila["path"]).v, ("Ultimo.esp", 0x800))

    def test_redirigir_no_acepta_formid_de_sesion_nombres_o_cambios_vacios(self):
        self.conectar(mundo())
        fila = {
            "record": "Skyrim.esm:009100",
            "path": r"Items\[0]\CNTO\Item",
            "expected_ref": "Skyrim.esm:012EB7",
            "ref": "Ultimo.esp:800",
        }
        for prev in (
            "Daga",
            "Skyrim.esm:00012EB7",
            "NULL",
            "@espada",
            "",
            None,
            "Ultimo.esp:000800",
        ):
            with self.subTest(prev=prev):
                self.pedir(
                    "redirect", False, name="Taller", changes=[{**fila, "expected_ref": prev}]
                )
        self.assertFalse(self.sim.sesiones)

    def test_fusion_por_campo_y_verificacion_despues_de_activar(self):
        m = mundo()
        base = m.por_nombre("Armas.esp").registros[0]
        base.ruta("DATA\\Value").v = 33
        base.hijo("FULL").v = "Modificada"
        self.conectar(m)
        vista = self.pedir(
            "merge",
            name="Taller",
            changes=[
                {"record": "Skyrim.esm:12EB7", "path": DANO, "from": "Skyrim.esm"},
                {"record": "Skyrim.esm:12EB7", "path": "FULL", "from": "Skyrim.esm"},
            ],
        )
        self.assertEqual(vista["records"][0]["previous_winner"], "Armas.esp")
        self.assertEqual(len(vista["records"][0]["changes"]), 2)
        activo = self.publicar(vista)
        arma = activo.por_nombre("Taller.esp").registros[0]
        self.assertEqual(arma.ruta(DANO).v, 7)
        self.assertEqual(arma.ruta("DATA\\Value").v, 33)
        self.assertEqual(arma.hijo("FULL").v, "Texto resuelto")
        self.pedir("verify_patch", False, name="Taller.esp")
        nuevo = perfil(self.cfg, activo)
        with patch.object(admission, "snapshot_for", return_value=nuevo):
            informe = self.pedir("verify_patch", name="Taller.esp", snapshot_id=nuevo.snapshot_id)
            self.assertTrue(informe["all_win"])
            self.assertTrue(informe["artifact_matches"])
        activo.archivo("Despues.esp", ["Skyrim.esm"]).nuevo("WEAP", 0x12EB7, "Skyrim.esm")
        otro = perfil(self.cfg, activo)
        with patch.object(admission, "snapshot_for", return_value=otro):
            informe = self.pedir("verify_patch", False, name="Taller.esp")
            self.assertFalse(informe["all_win"])
            self.assertEqual(informe["lost"][0]["winner_file"], "Despues.esp")

    def test_fusion_no_borra_un_campo_por_ausencia_en_la_fuente(self):
        m = mundo()
        m.por_nombre("Armas.esp").registros[0].agregar("DESC").v = "Solo en el ganador"
        self.conectar(m)
        self.pedir(
            "merge",
            False,
            name="Taller",
            changes=[{"record": "IronSword", "path": "DESC", "from": "Skyrim.esm"}],
        )
        self.assertFalse(self.destino.exists())

    def test_lvli_no_duplica_la_tupla_y_admite_la_misma_arma_a_otro_nivel(self):
        m = mundo()
        lista = m.por_nombre("Skyrim.esm").propio(("Skyrim.esm", 0x9000))
        item = lista.agregar("Leveled List Entries").hijos[0]
        item.ruta("LVLO\\Level").v = 2
        item.ruta("LVLO\\Count").v = 1
        item.ruta("LVLO\\Reference").v = ("Skyrim.esm", 0x12EB7)
        self.conectar(m)
        original = {"record": "LItemSword", "item": "Skyrim.esm:012EB7", "level": 2, "count": 1}
        otra = dict(original, level=8)
        vista = self.pedir("leveled_list", name="Taller", entries=[original, otra, otra])
        salida = self.publicar(vista)
        guardada = salida.por_nombre("Taller.esp").registros[0]
        self.assertEqual(guardada.hijo("LLCT").v, 2)
        self.assertCountEqual(
            [e.ruta("LVLO\\Level").v for e in guardada.hijo("Leveled List Entries").hijos], [2, 8]
        )

    def test_receta_combina_las_cantidades_de_un_ingrediente(self):
        self.conectar(mundo())
        item = {"item": "Ligero.esp:000801", "count": 2}
        receta = {
            "editor_id": "HacerEspada",
            "workbench": "WeapTypeSword",
            "product": "IronSword",
            "count": 1,
            "ingredients": [item, item],
        }
        vista = self.pedir("recipe", name="Taller", recipes=[receta])
        activo = self.publicar(vista)
        nuevo = perfil(self.cfg, activo)
        with patch.object(admission, "snapshot_for", return_value=nuevo):
            informe = self.pedir("verify_patch", name="Taller.esp")
            self.assertTrue(informe["all_win"])
        resultado = activo.por_nombre("Taller.esp").registros[0]
        self.assertEqual(resultado.firma, "COBJ")
        self.assertEqual(resultado.hijo("COCT").v, 1)
        self.assertEqual(resultado.hijo("Items").hijos[0].ruta("CNTO\\Count").v, 4)
        self.assertEqual(resultado.hijo("CNAM").v, ("Skyrim.esm", 0x12EB7))

    def test_receta_resuelve_editorid_e_id_local_antes_de_acumular(self):
        self.conectar(mundo())
        receta = {
            "editor_id": "HacerEspadaExtendida" * 4,
            "workbench": "WeapTypeSword",
            "product": "IronSword",
            "count": 1,
            "ingredients": [
                {"item": "Ligero.esp:801", "count": 2},
                {"item": "LingoteRaro", "count": 4},
                {"item": "0XFE000801", "count": 1},
            ],
        }
        vista = self.pedir("recipe", name="Taller", recipes=[receta])
        activo = self.publicar(vista)
        registro = activo.por_nombre("Taller.esp").registros[0]
        self.assertEqual(registro.hijo("COCT").v, 1)
        self.assertEqual(registro.hijo("Items").hijos[0].ruta(r"CNTO\Count").v, 7)
        self.assertEqual(
            registro.hijo("Items").hijos[0].ruta(r"CNTO\Item").v, ("Ligero.esp", 0x801)
        )

    def test_rechaza_la_suma_de_ingredientes_fuera_del_rango_de_cnto(self):
        self.conectar(mundo())

        def ingrediente(item, count):
            return {
                "action": "add",
                "path": "Items",
                "combine_counts": True,
                "fields": {r"CNTO\Item": {"ref": item}, r"CNTO\Count": count},
            }

        receta = {
            "op": "new",
            "signature": "COBJ",
            "editor_id": "RecetaExcesiva",
            "edits": [ingrediente("LingoteRaro", 2**31 - 1), ingrediente("Ligero.esp:801", 1)],
        }
        self.pedir("patch_preview", False, name="Taller", records=[receta])
        self.assertFalse(self.destino.exists())

    def test_traducir_exige_texto_actual_y_no_convierte_la_arroba_en_referencia(self):
        self.conectar(mundo())
        fila = {
            "record": "IronSword",
            "path": "FULL",
            "expected": "Texto resuelto",
            "text": "@Filo de Ñandú",
        }
        self.pedir("translate", False, name="Taller", translations=[dict(fila, expected="Otro")])
        self.pedir(
            "translate",
            False,
            name="Taller",
            translations=[dict(fila, path=DANO, expected="9", text="10")],
        )
        vista = self.pedir("translate", name="Taller", translations=[fila])
        arma = self.publicar(vista).por_nombre("Taller.esp").registros[0]
        self.assertEqual(arma.hijo("FULL").v, "@Filo de Ñandú")

    def test_limites_y_tipos_invalidos_se_rechazan(self):
        self.conectar(mundo())
        for valor in (0, True, 65536, -1, "dos", 1.5):
            self.pedir(
                "leveled_list",
                False,
                name="Taller",
                entries=[{"record": "LItemSword", "item": "IronSword", "level": valor, "count": 1}],
            )
        self.pedir("recipe", False, name="Taller", recipes=[{"editor_id": "Nada"}])
        self.pedir(
            "merge",
            False,
            name="Taller",
            changes=[{"record": "IronSword", "path": "EDID", "from": "Skyrim.esm"}],
        )
        self.assertFalse(self.sim.sesiones)

    def test_armadura_npc_y_respuesta_de_dialogo_conservan_su_identidad(self):
        m = anidados()
        base = m.por_nombre("Skyrim.esm")
        armo = base.nuevo("ARMO", 0x3000)
        armo.agregar("EDID").v = "Coraza"
        npc = base.nuevo("NPC_", 0x3001)
        npc.agregar("EDID").v = "Guardia"
        info = m.por_nombre("Armas.esp").propio(("Skyrim.esm", 0x2003))
        info.agregar("Responses").hijos[0].agregar("NAM1").v = "Hello"
        self.conectar(m)
        vista = self.pedir(
            "patch_preview",
            name="Taller",
            records=[
                {"record": "Coraza", "edits": [{"path": "DATA\\Value", "value": 40}]},
                {"record": "Guardia", "edits": [{"path": "ACBS\\Health Offset", "value": 10}]},
                {
                    "record": "Skyrim.esm:002003",
                    "edits": [{"path": "Responses\\[0]\\NAM1", "value": "Hola"}],
                },
            ],
        )
        result = self.publicar(vista).por_nombre("Taller.esp")
        self.assertEqual(result.propio(armo.identidad).ruta("DATA\\Value").v, 40)
        self.assertEqual(result.propio(npc.identidad).ruta("ACBS\\Health Offset").v, 10)
        self.assertEqual(result.propio(info.identidad).ruta("Responses\\[0]\\NAM1").v, "Hola")
        self.assertEqual(result.propio(info.identidad).contenedores, info.contenedores)
