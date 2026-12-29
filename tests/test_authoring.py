"""Creación de parches: validación del plan, permiso local y ciclo completo simulado."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import plugin
from tests.simulador.ejecutar import host
from tests.simulador.modelo import Elemento, Modelo
from tests.simulador.puente import perfil, simulado
from xedit_bridge import authoring, fsx, ops
from xedit_bridge.config import Config

DANO = "DATA - Game Data\\Damage"


def plan(*registros, **extra):
    return {"name": "Prueba.esp", "records": list(registros), **extra}


def cambio(ruta=DANO, valor=12, registro="Skyrim.esm:012EB7", **extra):
    return {"record": registro, "edits": [{"path": ruta, "value": valor}], **extra}


class Plan(unittest.TestCase):
    def test_un_plan_minimo_recibe_los_valores_por_defecto(self):
        listo = authoring.compile_plan({"name": "Mi Parche", "records": [cambio()]})
        self.assertEqual(listo["patch"], "Mi Parche.esp")
        self.assertTrue(listo["light"])
        registro = listo["records"][0]
        self.assertEqual((registro["op"], registro["key"]), ("override", "r1"))
        self.assertEqual(
            registro["ident"], {"file": "Skyrim.esm", "kind": "formid", "value": "012EB7"}
        )
        self.assertEqual(registro["edits"][0]["segs"], ["DATA - Game Data", "Damage"])
        self.assertEqual(registro["edits"][0]["value"], "12")

    def test_las_referencias_escritas_como_valor_se_reconocen(self):
        nuevo = {"op": "new", "signature": "kywd", "editor_id": "MiClave", "key": "clave"}
        casos = {
            "@clave": {"key": "clave"},
            "Skyrim.esm:01E711": {"file": "Skyrim.esm", "kind": "formid", "value": "01E711"},
            None: {"null": True},
        }
        for valor, esperado in casos.items():
            with self.subTest(valor=valor):
                listo = authoring.compile_plan(plan(nuevo, cambio("BNAM", valor)))
                self.assertEqual(listo["records"][1]["edits"][0]["ref"], esperado)
        listo = authoring.compile_plan(plan(cambio("FULL - Name", "Skyrim: 01E711")))
        self.assertEqual(listo["records"][0]["edits"][0]["value"], "Skyrim: 01E711")

    def test_los_errores_del_plan_dicen_donde_estan(self):
        nuevo = {"op": "new", "signature": "WEAP", "editor_id": "A"}
        casos = [
            ("lista", [], "must be an object"),
            ("sin registros", {"name": "a.esp", "records": []}, "between 1 and 200"),
            ("nombre con ruta", plan(cambio(), name="..\\a.esp"), "plan.name"),
            ("extensión", plan(cambio(), name="a.esm"), "plan.name"),
            ("propiedad ajena", plan(cambio(), pascal="x"), "unknown properties"),
            ("op", plan(cambio(op="delete")), "op must be one of"),
            ("sin cambios", plan({"record": "IronSword"}), "changes nothing"),
            ("local sin plugin", plan(cambio(registro="12EB7")), "needs its plugin"),
            ("clave repetida", plan(cambio(key="a"), cambio(key="a")), "repeated"),
            ("clave desconocida", plan(cambio("BNAM", "@otra")), "unknown record key"),
            ("sin editor_id", plan({"op": "new", "signature": "WEAP"}), "editor_id"),
            ("renombrar", plan(cambio(editor_id="Otro")), "breaks scripts"),
            ("REFR suelta", plan({**nuevo, "signature": "REFR"}), "cannot be created"),
            ("cabecera", plan(cambio("Record Header\\FormID", 1)), "record header"),
            ("ruta relativa", plan(cambio("..\\DATA", 1)), "relative"),
            ("booleano", plan(cambio(valor=True)), "true/false"),
            ("control", plan(cambio("FULL", "a\x00b")), "control characters"),
            (
                "acción",
                plan({"record": "A", "edits": [{"action": "run", "path": "A"}]}),
                "action must be one of",
            ),
            (
                "valor y ref",
                plan({"record": "A", "edits": [{"path": "A", "value": 1, "ref": "B"}]}),
                "exactly one",
            ),
            (
                "quitar por valor",
                plan({"record": "A", "edits": [{"action": "remove", "path": "A", "value": "x"}]}),
                "only its path",
            ),
            (
                "borrar registro",
                plan(
                    {
                        "record": "A",
                        "edits": [
                            {
                                "action": "flags",
                                "path": "Record Header\\Record Flags",
                                "on": ["Deleted"],
                            }
                        ],
                    }
                ),
                "Initially Disabled",
            ),
            ("demasiados", plan(*[cambio()] * 201), "between 1 and 200"),
        ]
        for nombre, dato, mensaje in casos:
            with self.subTest(nombre), self.assertRaisesRegex(authoring.PlanError, mensaje):
                authoring.compile_plan(dato)


class Comparaciones(unittest.TestCase):
    def nodos(self, *pares):
        return [{"p": p, "v": v} for p, v in pares]

    def test_lista_ordenada_por_el_motor_admite_permutar_sin_mezclar(self):
        antes = self.nodos(("L\\[0]\\A", "1"), ("L\\[0]\\B", "x"), ("L\\[1]\\A", "2"))
        igual = self.nodos(("L\\[0]\\A", "2"), ("L\\[1]\\A", "1"), ("L\\[1]\\B", "x"))
        otro = self.nodos(("L\\[0]\\A", "2"), ("L\\[0]\\B", "x"), ("L\\[1]\\A", "1"))

        def arbol(nodos):
            return authoring._canonical(authoring._content(nodos), frozenset({"L"}))

        self.assertEqual(arbol(antes), arbol(igual))
        self.assertNotEqual(arbol(antes), arbol(otro))
        lista = {"p": "L", "v": "", "sorted": True}
        self.assertEqual(authoring.changes([lista, *antes], [lista, *igual]), [])
        self.assertTrue(authoring.changes([lista, *antes], [lista, *otro]))

    def test_cambios_informan_antes_y_despues(self):
        antes = self.nodos(("A", "1"), ("B", "x"), ("Record Header\\FormID", "a"))
        despues = self.nodos(("A", "2"), ("C", "y"), ("Record Header\\FormID", "b"))
        self.assertEqual(
            authoring.changes(antes, despues),
            [
                {"path": "A", "before": "1", "after": "2"},
                {"path": "C", "after": "y"},
                {"path": "B", "before": "x"},
            ],
        )

    def test_valores_equivalentes_para_el_motor(self):
        self.assertFalse(authoring._accepted("OneHandSword", "0"))
        self.assertFalse(authoring._accepted("Otro texto", "7"))
        self.assertFalse(authoring._accepted("100001", "100000"))
        for guardado, pedido, igual in [
            ("1.100000", "1.1", True),
            ("OneHandSword", "onehandsword", True),
            ("OneHandSword", "0", True),
            ("12", "13", False),
            ("1.200000", "1.1", False),
            ("Bow", "Crossbow", False),
        ]:
            with self.subTest(pedido=pedido):
                info = (
                    {"enum": True, "native": "0"}
                    if guardado.isalpha()
                    else {"type": "dtFloat"}
                    if "." in guardado
                    else {"type": "dtInteger"}
                )
                self.assertEqual(authoring._accepted(guardado, pedido, info), igual)


class Permiso(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name).resolve()
        self.cfg = Config(self.raiz / "root", {})
        self.cfg.root.mkdir()

    def test_habilitar_y_deshabilitar(self):
        self.assertIsNone(authoring.settings(self.cfg))
        salida = self.raiz / "Parches IA"
        self.assertTrue(authoring.enable(self.cfg, salida)["enabled"])
        self.assertTrue(salida.is_dir())
        self.assertEqual(authoring.settings(self.cfg)["output"], str(salida))
        authoring.disable(self.cfg)
        authoring.disable(self.cfg)
        self.assertIsNone(authoring.settings(self.cfg))

    def test_no_acepta_carpetas_del_juego_ni_de_otros_mods(self):
        juego, ajeno = self.raiz / "Data", self.raiz / "Mod"
        for carpeta, nombre in ((juego, "Skyrim.esm"), (ajeno, "Otro.esp")):
            carpeta.mkdir()
            (carpeta / nombre).write_bytes(plugin())
        for carpeta, mensaje in [
            (juego, "carpeta Data del juego"),
            (ajeno, "otro origen"),
            (self.cfg.root / "x", "dentro de .bridge"),
            (Path("relativa"), "absoluta"),
        ]:
            with self.subTest(mensaje), self.assertRaisesRegex(ValueError, mensaje):
                authoring.enable(self.cfg, carpeta)
        self.assertIsNone(authoring.settings(self.cfg))

    def test_un_permiso_alterado_no_habilita(self):
        fsx.write(self.cfg.root / authoring.SETTINGS, {"format": 1, "output": "relativa"})
        with self.assertRaisesRegex(ValueError, "inválido"):
            authoring.settings(self.cfg)

    def test_sin_permiso_no_se_abre_el_motor(self):
        with patch("xedit_bridge.runner.Bridge.run") as run:
            informe = authoring.build(self.cfg, plan(cambio()))
        self.assertFalse(informe["ok"])
        self.assertIn("enable-ai", informe["errors"][0])
        run.assert_not_called()


def mundo():
    """Skyrim.esm, un mod que cambia la espada, un plugin ligero y una receta de prueba."""
    m = Modelo()
    base = m.archivo("Skyrim.esm", esm=True)
    clave = base.nuevo("KYWD", 0x1E711)
    clave.agregar("EDID").v = "WeapTypeSword"
    espada = base.nuevo("WEAP", 0x12EB7)
    espada.agregar("EDID").v = "IronSword"
    espada.agregar("FULL").v = "@"
    espada.ruta(DANO).v = 7
    espada.agregar("KWDA").hijos[0].v = clave.identidad
    lista = base.nuevo("LVLI", 0x9000)
    lista.agregar("EDID").v = "LItemSword"
    cofre = base.nuevo("CONT", 0x9100)
    cofre.agregar("EDID").v = "Cofre"
    cofre.agregar("Items").hijos[0].ruta("CNTO\\Item").v = espada.identidad
    mod = m.archivo("Armas.esp", ["Skyrim.esm"])
    otra = mod.nuevo("WEAP", 0x12EB7, "Skyrim.esm")
    otra.copiar_de(espada)
    otra.ruta(DANO).v = 9
    ligero = m.archivo("Ligero.esp", ["Skyrim.esm"], ligero=True)
    lingote = ligero.nuevo("MISC", 0x801)
    lingote.agregar("EDID").v = "LingoteRaro"
    propia = ligero.nuevo("KYWD", 0x802)
    propia.agregar("EDID").v = "ClaveLigera"
    ultimo = m.archivo("Ultimo.esp", ["Skyrim.esm", "Ligero.esp"])
    daga = ultimo.nuevo("WEAP", 0x800)
    daga.agregar("EDID").v = "Daga"
    daga.agregar("KWDA").hijos[0].v = propia.identidad
    return m


@unittest.skipUnless(host(), "Requiere el intérprete compilado (ver tests/simulador)")
class Creacion(unittest.TestCase):
    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name).resolve()
        self.cfg = Config(self.raiz / "root", {})
        self.cfg.root.mkdir()
        self.salida = self.raiz / "salida"
        authoring.enable(self.cfg, self.salida, allow_replace=True)
        self.modelo = mundo()

    def crear(self, *registros, textos=True, **opciones):
        extra = opciones.pop("extra", {})
        self.prof = perfil(self.cfg, self.modelo, textos)
        with simulado(self.cfg, self.prof) as sim:
            sim.alterar = opciones.pop("alterar", None)
            informe = authoring.build(self.cfg, plan(*registros, **extra), **opciones)
        self.assertFalse(list((self.cfg.work_dir / "patches").glob("*/Data")), "quedó una copia")
        return informe

    def leer(self):
        """Abrir el plugin publicado junto con el resto del orden de carga."""
        datos = self.prof.data_path
        (datos / "Prueba.esp").write_bytes((self.salida / "Prueba.esp").read_bytes())
        return Modelo.desde(datos, [*self.prof.plugins, "Prueba.esp"])

    def ok(self, informe):
        self.assertTrue(informe["ok"], json.dumps(informe["errors"], ensure_ascii=False))

    def test_override_parte_de_la_version_ganadora_y_conserva_el_resto(self):
        informe = self.crear(cambio(valor=12))
        self.ok(informe)
        registro = informe["records"][0]
        self.assertEqual(registro["based_on"], "Armas.esp")
        self.assertEqual(registro["changes"], [{"path": DANO, "before": "9", "after": "12"}])
        self.assertEqual(informe["masters"], ["Skyrim.esm"])
        self.assertEqual(informe["must_load_after"], ["Skyrim.esm", "Armas.esp"])
        modelo = self.leer()
        espada = modelo.por_nombre("Prueba.esp").propio(("Skyrim.esm", 0x12EB7))
        self.assertEqual(espada.ruta(DANO).v, 12)
        self.assertEqual(espada.hijo("FULL").v, "Texto resuelto")
        self.assertTrue(modelo.por_nombre("Prueba.esp").ligero)

    def test_la_vista_previa_verifica_todo_y_no_guarda(self):
        informe = self.crear(cambio(), preview=True)
        self.ok(informe)
        self.assertIn("native_check", informe["stages"])
        self.assertNotIn("publish", informe["stages"])
        self.assertEqual(list(self.salida.iterdir()), [])

    def test_registros_nuevos_enlazados_entre_si(self):
        informe = self.crear(
            {
                "op": "copy",
                "key": "arma",
                "record": "IronSword",
                "editor_id": "MiEspada",
                "edits": [
                    {"path": "FULL - Name", "value": "Espada ñandú 🚗"},
                    {"action": "add", "path": "KWDA - Keywords", "value": "@clave"},
                ],
            },
            {"op": "new", "key": "clave", "signature": "KYWD", "editor_id": "MiClave"},
            {
                "op": "new",
                "signature": "COBJ",
                "editor_id": "MiReceta",
                "edits": [
                    {"path": "CNAM - Created Object", "value": "@arma"},
                    {"path": "BNAM", "ref": "WeapTypeSword"},
                    {
                        "action": "add",
                        "path": "Items",
                        "fields": {"CNTO - Item\\Item": "Ligero.esp:801", "CNTO - Item\\Count": 2},
                    },
                ],
            },
            {
                "record": "LItemSword",
                "edits": [
                    {
                        "action": "add",
                        "path": "Leveled List Entries",
                        "fields": {
                            "LVLO - Base Data\\Level": 1,
                            "LVLO - Base Data\\Reference": "@arma",
                            "LVLO - Base Data\\Count": 1,
                        },
                    }
                ],
            },
        )
        self.ok(informe)
        self.assertEqual(informe["masters"], ["Skyrim.esm", "Ligero.esp"])
        arma, clave, receta, _lista = informe["records"]
        self.assertEqual(arma["record"], "Prueba.esp:000800")
        self.assertEqual(clave["formid"], "FE001801")
        modelo = self.leer()
        parche = modelo.por_nombre("Prueba.esp")
        nueva = parche.propio(("Prueba.esp", 0x800))
        self.assertEqual(nueva.hijo("FULL").v, "Espada ñandú 🚗")
        self.assertIn(("Prueba.esp", 0x801), nueva.referencias())
        cobj = parche.propio(("Prueba.esp", 0x802))
        self.assertEqual(cobj.ruta("Items\\[0]\\CNTO\\Item").v, ("Ligero.esp", 0x801))
        self.assertEqual(len(cobj.hijo("Items").hijos), 1)
        self.assertEqual(cobj.ruta("COCT").v, 1)
        entradas = parche.propio(("Skyrim.esm", 0x9000)).hijo("Leveled List Entries").hijos
        self.assertEqual(entradas[0].ruta("LVLO\\Reference").v, ("Prueba.esp", 0x800))

    def test_los_masters_de_referencias_internas_se_agregan(self):
        informe = self.crear(cambio(registro="Ultimo.esp:800"))
        self.ok(informe)
        self.assertEqual(informe["masters"], ["Skyrim.esm", "Ligero.esp", "Ultimo.esp"])

    def test_quitar_copiar_y_opciones(self):
        informe = self.crear(
            {
                "record": "IronSword",
                "edits": [
                    {"action": "remove", "path": "KWDA", "ref": "WeapTypeSword"},
                    {"action": "copy", "path": "DATA - Game Data", "from": "Skyrim.esm"},
                    {"action": "flags", "path": "DNAM - Data\\Flags", "on": ["Non-playable"]},
                    {"path": "DNAM - Data\\Animation Type", "value": "Bow"},
                ],
            }
        )
        self.ok(informe)
        espada = self.leer().por_nombre("Prueba.esp").propio(("Skyrim.esm", 0x12EB7))
        self.assertEqual(espada.ruta(DANO).v, 7)
        self.assertEqual(espada.ruta("DNAM\\Flags").v, "00000001")
        self.assertEqual(espada.ruta("DNAM\\Animation Type").texto(), "Bow")
        self.assertEqual(espada.ruta("DNAM\\Animation Type").v, 7)
        self.assertNotIn(("Skyrim.esm", 0x1E711), espada.referencias())

    def test_un_error_explica_como_corregirlo_y_no_publica(self):
        casos = [
            (cambio("DATA - Game Data\\Danio", 1), "Available here: Value | Weight | Damage"),
            (cambio("DNAM - Data\\Animation Type", "Laser"), "Options: HandToHandMelee"),
            (cambio("DNAM - Data\\Flags", "1"), 'use action "flags"'),
            (cambio("DATA - Game Data", "1"), "is a group"),
            (cambio("CNAM - Template", "WeapTypeSword:1"), "WeapTypeSword"),
            (
                {
                    "record": "IronSword",
                    "edits": [{"path": "CNAM - Template", "ref": "WeapTypeSword"}],
                },
                "not valid for this field",
            ),
            (cambio(registro="Skyrim.esm:0ABCDE"), "not found"),
            (cambio(registro="NoExiste"), "NoExiste"),
            (cambio(registro="Fantasma.esp:800"), "not loaded"),
            (
                {"op": "copy", "record": "IronSword", "editor_id": "LItemSword"},
                "already in use in Skyrim.esm",
            ),
        ]
        for registro, mensaje in casos:
            with self.subTest(mensaje):
                informe = self.crear(registro)
                self.assertFalse(informe["ok"])
                self.assertIn(mensaje, " ".join(informe["errors"]))
                self.assertEqual(list(self.salida.iterdir()), [])

    def test_un_formid_de_otro_plugin_no_se_confunde(self):
        # 01012EB7 no existe: antes se obtenía Skyrim.esm:012EB7 por tener el mismo número local.
        informe = self.crear(cambio(registro="01012EB7"))
        self.assertFalse(informe["ok"])

    def test_sin_textos_no_se_guarda_un_nombre_danado(self):
        informe = self.crear(cambio(), textos=False)
        self.assertFalse(informe["ok"])
        self.assertIn("FULL", " ".join(informe["errors"]))
        self.assertEqual(list(self.salida.iterdir()), [])

    def test_errores_previos_del_registro_se_informan_pero_no_bloquean(self):
        espada = self.modelo.por_nombre("Armas.esp").registros[0]
        espada.agregar("TNAM").v = ("Skyrim.esm", 0x777777)
        informe = self.crear(cambio())
        self.ok(informe)
        self.assertEqual(len(informe["inherited_errors"]), 1)
        self.assertTrue(any("ya estaban" in w for w in informe["warnings"]))

    def test_un_archivo_distinto_del_planeado_no_se_publica(self):
        def alterar(crudo):
            return crudo.replace(b'["Damage", 12]', b'["Damage", 13]')

        informe = self.crear(cambio(), alterar=alterar)
        self.assertFalse(informe["ok"])
        self.assertIn("not stored as planned", informe["errors"][0])
        self.assertEqual(list(self.salida.iterdir()), [])

    def test_un_contador_equivocado_no_se_publica(self):
        agrega = {"action": "add", "path": "KWDA - Keywords", "ref": "ClaveLigera"}
        pedido = {"record": "Skyrim.esm:012EB7", "edits": [agrega]}
        with patch.object(Elemento, "contar", lambda self: None):
            informe = self.crear(pedido)
        self.assertFalse(informe["ok"])
        self.assertIn("the list has 2 entries", informe["errors"][0])
        self.assertEqual(list(self.salida.iterdir()), [])

    def test_rehacer_solo_lo_propio_y_sin_cambios_ajenos(self):
        self.ok(self.crear(cambio(valor=12)))
        self.assertIn("replace=true", self.crear(cambio(valor=13))["errors"][0])
        informe = self.crear(cambio(valor=13), replace=True)
        self.ok(informe)
        self.assertTrue(Path(informe["backup"]).is_file())
        destino = self.salida / "Prueba.esp"
        destino.write_bytes(destino.read_bytes() + b" ")
        informe = self.crear(cambio(valor=14), replace=True)
        self.assertIn("was edited", informe["errors"][0])

    def test_rehacer_un_parche_ya_activado_parte_del_original(self):
        self.ok(self.crear(cambio(valor=12)))
        # La persona lo activó en MO2 y actualizó el snapshot.
        self.modelo = self.leer()
        informe = self.crear(cambio(valor=20), replace=True)
        self.ok(informe)
        registro = informe["records"][0]
        self.assertEqual(registro["based_on"], "Armas.esp")
        self.assertEqual(registro["changes"][0]["before"], "9")

    def test_un_plugin_ajeno_con_el_mismo_nombre_no_se_toca(self):
        self.modelo.archivo("Prueba.esp", ["Skyrim.esm"])
        informe = self.crear(cambio())
        self.assertIn("was not created here", informe["errors"][0])

    def test_la_consola_y_ops_usan_el_mismo_camino(self):
        self.prof = perfil(self.cfg, self.modelo)
        with simulado(self.cfg, self.prof):
            resultado = ops.Ops(self.cfg).patch(plan(cambio()), preview=True)
        self.assertTrue(resultado.ok, resultado.errors)
        self.assertFalse(ops.Ops(self.cfg).patch(plan(cambio()), preview="si").ok)


if __name__ == "__main__":
    unittest.main()
