"""Consultas de solo lectura en el intérprete auténtico de SSEEdit con un modelo del motor."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from tests.simulador.ejecutar import TABLA, host, llamadas
from tests.simulador.modelo import Modelo
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import DANO, mundo
from xedit_bridge import authoring_pas, leveled, ops, pascal, worker_pas
from xedit_bridge import patch as patch_mod
from xedit_bridge.config import Config

CAMPOS = [(DANO, DANO), ("DATA\\Dano", "DATA\\Dano")]


def programas():
    """Todos los programas que el puente puede enviar al motor."""
    formid = ("12EB7", "formid", "Skyrim.esm")
    return {
        "selftest": pascal.body_selftest(),
        "active": pascal.body_active("P.esp"),
        "list_cycles": leveled.BODY,
        "worker": worker_pas.body("directorio/"),
        "batch": pascal.body_batch(
            [("plugins", pascal.body_plugins()), ("resolve", pascal.body_resolve(*formid))]
        ),
        "plugins": pascal.ORDER_PROBE + pascal.body_plugins(),
        "load_order": pascal.body_load_order(),
        "contents": pascal.body_contents("Skyrim.esm"),
        "query": pascal.body_query("WEAP", None, "iron", 10, CAMPOS, "espada", 2),
        "query_plugin": pascal.body_query("WEAP", "Skyrim.esm"),
        "record": pascal.body_record(*formid),
        "record_edid": pascal.body_record("IronSword", "edid", None),
        "record_version": pascal.body_record(*formid, 10, "Armas.esp"),
        "element": pascal.body_element(*formid, "DNAM - Data\\Flags"),
        "references": pascal.body_references(*formid),
        "outgoing": pascal.body_references(*formid, direction="outgoing"),
        "resolve": pascal.body_resolve(*formid),
        "resolve_edid": pascal.body_resolve("IronSword", "edid", None),
        "schema": pascal.body_definitions(),
        "scan": pascal.body_query(
            "REFR", None, indexed=True, parent=("Skyrim.esm", "formid", "1234")
        ),
        "conflict": pascal.body_conflict(*formid, CAMPOS, 10),
        "conflicts": pascal.body_conflicts_scan("WEAP", None, 10, CAMPOS, True, 1),
        "patch_create": pascal.body_patch_create(
            "P.esp", "p.esp", "Skyrim.esm", "formid", "12EB7", "Skyrim.esm", [(DANO, "9")]
        ),
        "patch_verify": pascal.body_patch_verify(
            "P.esp", "Skyrim.esm", "formid", "12EB7", "Skyrim.esm", "Mod.esp", [(DANO, "9")]
        ),
        "create": authoring_pas.body_create("plan.json", "p.esp"),
        "verify": authoring_pas.body_verify("P.esp", ["00012EB7"], 100),
        "verify_lists": authoring_pas.body_verify("P.esp", ["00012EB7"], 100, True),
    }


def extra_de(nombre):
    if nombre == "worker":
        return worker_pas.prelude()
    if nombre == "list_cycles":
        return leveled.PRELUDE
    if nombre == "verify_lists":
        return authoring_pas.PRELUDE + leveled.PRELUDE
    return authoring_pas.PRELUDE if nombre in ("create", "verify") else ""


class Estatico(unittest.TestCase):
    """El intérprete no avisa de una función inexistente hasta que la ejecuta."""

    def test_los_apostrofos_del_comentario_no_ocultan_llamadas(self):
        codigo = """
        function MiFuncion(x: Integer; var y: String): Boolean;
        { aFile's own record or a master }
        begin
          t := FileByIndex(0);
          Comprobar(Enlace(t, 'valor, con '' y { }'), Otro(x), ['texto', '()']);
          (* Borrar(x) ' *)
          // skipped quotation '
          Result := MiFuncion(1, y);
        end;"""
        self.assertEqual(
            llamadas(codigo),
            [("FileByIndex", 1), ("Comprobar", 3), ("Enlace", 2), ("Otro", 1), ("MiFuncion", 2)],
        )

    def test_cada_llamada_existe_y_recibe_la_cantidad_correcta_de_argumentos(self):
        for nombre, cuerpo in programas().items():
            codigo = pascal.render(cuerpo, "salida.json", "0" * 16, extra_de(nombre))
            conocidas = {n.lower(): a for n, a in TABLA["funciones"].items()}
            conocidas |= {n.lower(): [a] for n, a in TABLA["nativas"].items()}
            for funcion, args in re.findall(
                r"(?:function|procedure)\s+(\w+)\s*\(([^)]*)\)", codigo
            ):
                nombres = [n for grupo in args.split(";") for n in grupo.split(":")[0].split(",")]
                conocidas[funcion.lower()] = [len(nombres)]
            for funcion, cantidad in llamadas(codigo):
                clave = funcion.lower()
                with self.subTest(programa=nombre, funcion=funcion):
                    self.assertIn(clave, conocidas)
                    self.assertIn(cantidad, conocidas[clave])


@unittest.skipUnless(host(), "Requiere el intérprete compilado (ver tests/simulador)")
class Consultas(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.cfg = Config(Path(temporal.name).resolve() / "root", {})
        self.cfg.root.mkdir()
        self.modelo = mundo()

    def pedir(self, operacion, *args, **kwargs):
        prof = perfil(self.cfg, self.modelo)
        with simulado(self.cfg, prof):
            resultado = getattr(ops.Ops(self.cfg), operacion)(*args, **kwargs)
        return resultado

    def datos(self, operacion, *args, **kwargs):
        resultado = self.pedir(operacion, *args, **kwargs)
        self.assertTrue(resultado.ok, resultado.errors)
        return resultado.data

    def test_consulta_en_todo_el_orden_devuelve_las_versiones_ganadoras(self):
        datos = self.datos("query", "WEAP", fields=CAMPOS)
        self.assertEqual(datos["scope"], "load_order")
        self.assertEqual(
            {(r["edid"], r["file"], r[DANO]) for r in datos["records"]},
            {("IronSword", "Armas.esp", "9"), ("Daga", "Ultimo.esp", "0")},
        )
        self.assertEqual(datos["records"][0]["absent"], ["DATA\\Dano"])

    def test_consulta_respeta_el_plugin_pedido(self):
        datos = self.datos("query", "WEAP", plugin="skyrim.esm", fields=CAMPOS)
        self.assertEqual([r["file"] for r in datos["records"]], ["Skyrim.esm"])
        self.assertEqual(datos["records"][0][DANO], "7")
        self.assertIn("order", self.pedir("query", "WEAP", plugin="Fantasma.esp").error)

    def test_filtros_y_paginas(self):
        self.assertEqual(self.datos("query", "WEAP", edid_contains="DAG")["count"], 1)
        self.assertEqual(self.datos("query", "WEAP", name_contains="texto RES")["count"], 1)
        primera = self.datos("query", "WEAP", limit=1)
        self.assertTrue(primera["truncated"])
        self.assertEqual(primera["next_offset"], 1)
        segunda = self.datos("query", "WEAP", limit=1, offset=1)
        self.assertFalse(segunda["truncated"])
        self.assertNotEqual(primera["records"], segunda["records"])

    def test_registro_con_rutas_reutilizables(self):
        datos = self.datos("record", "Ultimo.esp:800")
        rutas = [n["p"] for n in datos["record"][0]["tree"]]
        self.assertIn("KWDA - Keywords\\[0]", rutas)
        for ruta in rutas:
            self.assertTrue(self.datos("element", "Ultimo.esp:800", ruta)["exists"], ruta)

    def test_registro_de_un_plugin_que_usa_un_master_ligero(self):
        # RecordByFormID usa la numeración del archivo, distinta de la del orden de carga.
        for ident in ("Ultimo.esp:000800", "Daga", "02000800"):
            with self.subTest(ident=ident):
                registro = self.datos("record", ident)["record"][0]
                self.assertEqual((registro["edid"], registro["file"]), ("Daga", "Ultimo.esp"))
        clave = self.datos("record", "Ligero.esp:802")["record"][0]
        self.assertEqual(clave["formid"], "FE000802")
        self.assertEqual(self.datos("record", "FE000802")["record"][0]["edid"], "ClaveLigera")

    def test_formid_en_disco_y_en_orden_de_carga_de_una_version(self):
        ligera = self.datos("record", "Ligero.esp:802")["record"][0]
        self.assertEqual(ligera["file_formid"], "01000802")
        self.assertEqual(ligera["fixed_formid"], "01000802")
        self.assertEqual(ligera["formid"], "FE000802")
        self.assertEqual(ligera["record_key"], "Ligero.esp:000802")
        override = self.datos("record", "IronSword")["record"][0]
        self.assertEqual(override["file"], "Armas.esp")
        self.assertEqual(override["file_formid"], "00012EB7")
        self.assertEqual(override["vcs1"], "00000000")
        self.assertEqual(override["vcs2"], "00000000")

    def test_posicion_efectiva_es_distinta_del_indice_y_del_bit_esl(self):
        for datos, clave in (
            (self.datos("plugins"), "plugins"),
            (self.datos("snapshot"), "load_order"),
        ):
            archivos = datos[clave]
            self.assertEqual([x["file_slot"] for x in archivos], ["00", "01", "FE 000", "02"])
            self.assertEqual([x["light_slot"] for x in archivos], [False, False, True, False])
            self.assertEqual(archivos[-1]["load_order"], 3)
            self.assertNotIn("can_be_esl", archivos[-1])
        ligero = self.datos("contents", "Ligero.esp")
        self.assertTrue(ligero["light"])
        self.assertTrue(ligero["light_slot"])
        self.assertEqual(ligero["file_slot"], "FE 000")

    def test_un_formid_ajeno_no_devuelve_otro_registro(self):
        # 01012EB7 comparte los seis dígitos locales con Skyrim.esm:012EB7.
        for ident in ("01012EB7", "02012EB7", "Armas.esp:0ABCDE", "FE0FF800"):
            with self.subTest(ident=ident):
                self.assertFalse(self.pedir("record", ident).ok)

    def test_un_numero_local_exige_su_plugin(self):
        for ident in ("12EB7", "012EB7"):
            self.assertIn("needs its plugin", self.pedir("record", ident).error)
            self.assertTrue(self.pedir("record", ident, plugin="Skyrim.esm").ok)

    def test_version_de_un_plugin_que_modifica_un_registro_ajeno(self):
        for ident in ("Skyrim.esm:012EB7", "IronSword"):
            registro = self.datos("record", ident, plugin="Armas.esp")["record"][0]
            self.assertEqual(registro["file"], "Armas.esp")
            self.assertNotIn("note", registro)
        original = self.datos("record", "Skyrim.esm:012EB7")["record"][0]
        self.assertEqual(original["file"], "Skyrim.esm")
        self.assertIn("plugin='Armas.esp'", original["note"])
        valor = self.datos("element", "Skyrim.esm:12EB7", DANO, plugin="Armas.esp")
        self.assertEqual(valor["value"], "9")
        self.assertIn(
            "does not change",
            self.pedir("record", "Skyrim.esm:12EB7", plugin="Ligero.esp").errors[0],
        )

    def test_editor_id_repetido_se_informa(self):
        copia = self.modelo.por_nombre("Ultimo.esp").nuevo("WEAP", 0x850)
        copia.agregar("EDID").v = "IronSword"
        resultado = self.pedir("record", "IronSword")
        self.assertIn("Ultimo.esp", json.dumps([resultado.errors, resultado.data]))

    def test_conflicto_compara_versiones_y_detecta_rutas_mal_escritas(self):
        datos = self.datos("conflict", "Skyrim.esm:12EB7", fields=CAMPOS)
        dano, mal = datos["diff"]
        self.assertEqual((dano["status"], dano["winner_value"]), ("modified", "9"))
        self.assertEqual([v["value"] for v in dano["values"]], ["7", "9"])
        self.assertEqual(mal["status"], "not_found")

    def test_conflictos_del_orden_completo(self):
        datos = self.datos("conflicts", "WEAP")
        self.assertEqual([c["edid"] for c in datos["conflicts"]], ["IronSword"])
        self.assertEqual(datos["conflicts"][0]["winner_file"], "Armas.esp")

    def test_elemento_muestra_opciones_y_enlaces(self):
        opciones = self.datos("element", "IronSword", "DNAM - Data\\Animation Type")
        self.assertIn("Bow", json.dumps(opciones))
        marcas = self.datos("element", "IronSword", "DNAM - Data\\Flags")
        self.assertIn("Non-playable", json.dumps(marcas))
        clave = self.datos("element", "IronSword", "KWDA - Keywords\\[0]")
        self.assertIn("WeapTypeSword", json.dumps(clave))

    def test_un_enlace_a_otro_elemento_no_se_presenta_como_registro(self):
        from unittest.mock import patch

        from tests.simulador.modelo import Motor

        normal = Motor.f_linksto

        def local(motor, e):
            if e and e.d.firma == "FULL":
                return {"r": motor.ref(e.dueno.hijo("EDID"))}
            return normal(motor, e)

        with patch.object(Motor, "f_linksto", local):
            datos = self.datos("element", "IronSword", "FULL")
            self.assertIn("EDID", datos["linked_path"])
            self.assertNotIn("links_to", datos)
            arbol = self.datos("record", "IronSword")["record"][0]["tree"]
            self.assertTrue(any("EDID" in n.get("linked_path", "") for n in arbol))

    def test_referencias(self):
        datos = self.datos("references", "Skyrim.esm:12EB7")
        self.assertEqual([r["edid"] for r in datos["references"]], ["Cofre"])
        datos = self.datos("references", "Ligero.esp:802")
        self.assertEqual([r["edid"] for r in datos["references"]], ["Daga"])

    def test_contenido_y_orden(self):
        datos = self.datos("contents", "ultimo.ESP")
        self.assertEqual(datos["master_list"], ["Skyrim.esm", "Ligero.esp"])
        self.assertEqual(datos["groups"], [{"signature": "WEAP", "records": 1}])
        orden = self.datos("snapshot")
        self.assertTrue(orden["order_matches"])

    def test_exportar_una_propuesta_aprobada(self):
        # Fase 4 completa: el arma usa una keyword de un plugin ligero que no es su master.
        salida = Path(self.cfg.root).parent / "salida"
        salida.mkdir()
        armas = self.modelo.por_nombre("Armas.esp")
        armas.masters.append("Ligero.esp")
        self.modelo.archivos.remove(armas)
        self.modelo.archivos.append(armas)
        clave = armas.registros[0].hijo("KWDA").hijos[0]
        clave.v = ("Ligero.esp", 0x802)
        prof = perfil(self.cfg, self.modelo)
        with simulado(self.cfg, prof):
            api = ops.Ops(self.cfg)
            propuesta = api.propose("Skyrim.esm:12EB7", [f"{DANO}=7"], persist=True)
            self.assertTrue(propuesta.ok, propuesta.errors)
            self.assertTrue(api.show_proposal(None, approve=True).ok)
            informe = patch_mod.export(self.cfg, salida, name="Exportado.esp")
        self.assertTrue(informe["ok"], informe["errors"])
        datos = prof.data_path
        (datos / "Exportado.esp").write_bytes((salida / "Exportado.esp").read_bytes())
        nuevo = Modelo.desde(datos, [*prof.plugins, "Exportado.esp"]).archivos[-1]
        self.assertEqual(nuevo.masters, ["Skyrim.esm", "Ligero.esp", "Armas.esp"])
        self.assertEqual(nuevo.registros[0].ruta(DANO).v, 7)

    def test_una_celda_interior_se_encuentra_dentro_de_sus_bloques(self):
        self.modelo.por_nombre("Armas.esp").nuevo("CELL", 0x900).agregar("EDID").v = "MiCelda"
        self.assertEqual(self.datos("query", "CELL")["records"][0]["edid"], "MiCelda")


if __name__ == "__main__":
    unittest.main()
