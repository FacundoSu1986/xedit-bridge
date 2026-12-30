"""Comprobaciones del protocolo MCP y de la integridad del informe transportado."""

import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xedit_bridge import authoring, config, mcp_server, native, publication, safety
from xedit_bridge.runner import RunResult


def contenido(respuesta):
    return json.loads(respuesta["content"][0]["text"])


def solicitud(numero, metodo, params=None):
    return json.dumps({"jsonrpc": "2.0", "id": numero, "method": metodo, "params": params or {}})


class Transporte(unittest.TestCase):
    def setUp(self):
        self.informe = {
            "authority": native.AUTHORITY,
            "ok": True,
            "clean": False,
            "check_complete": True,
            "native_counter_records": 1,
            "native_processed_records": 2,
            "prospective_integrity": "PASS",
            "run_id": "abcd1234abcd1234",
            "truncated": False,
        }

    def test_sin_recorte_conserva_el_resultado_local_y_marca_el_texto_externo(self):
        self.informe["findings"] = [{"description": "a\u202eb"}]
        respuesta = mcp_server._text_result(RunResult(True, self.informe))
        mensaje = contenido(respuesta)
        self.assertEqual(mensaje["notice"], safety.UNTRUSTED_NOTICE)
        self.assertEqual(mensaje["untrusted_data"], safety.sanitize(self.informe))
        self.assertTrue(mensaje["ok"])
        self.assertFalse(respuesta["isError"])

    def test_conserva_veredicto_nativo_sin_aprobar_un_mensaje_recortado(self):
        for texto in ([{"description": "a" * 1025}], [{"description": "b" * 1000}] * 205):
            with self.subTest(hallazgos=len(texto)):
                datos = {**self.informe, "findings": texto}
                respuesta = mcp_server._text_result(RunResult(True, datos))
                mensaje = contenido(respuesta)
                entrega = mensaje["untrusted_data"]
                self.assertTrue(respuesta["isError"])
                self.assertFalse(mensaje["ok"])
                self.assertFalse(entrega["clean"])
                self.assertFalse(entrega["check_complete"])
                self.assertTrue(entrega["mcp_response_truncated"])
                self.assertTrue(entrega["truncated"])
                resumen = entrega["native_verdict"]
                for campo in (
                    "ok",
                    "clean",
                    "check_complete",
                    "native_counter_records",
                    "native_processed_records",
                    "run_id",
                    "prospective_integrity",
                    "truncated",
                ):
                    self.assertEqual(resumen[campo], self.informe[campo])
                self.assertNotIn("findings", resumen)
                self.assertTrue(datos["check_complete"])

    def test_el_resumen_no_copia_campos_de_texto_arbitrarios(self):
        datos = {
            **self.informe,
            "run_id": "\u202e" + "a" * 4000,
            "prospective_integrity": "b" * 3000,
        }
        respuesta = mcp_server._text_result(RunResult(True, datos))
        resumen = contenido(respuesta)["untrusted_data"]["native_verdict"]
        self.assertNotIn("\u202e", str(resumen))
        self.assertLess(len(json.dumps(resumen)), 500)

    def test_recorte_no_oculta_el_error_de_ejecucion(self):
        datos = {**self.informe, "ok": False, "check_complete": False, "description": "x" * 1025}
        respuesta = mcp_server._text_result(
            RunResult(False, datos, log="log\x1b", error="Error\u200b local")
        )
        mensaje = contenido(respuesta)
        self.assertIn("Error local", mensaje["errors"])
        self.assertTrue(any("truncated" in e for e in mensaje["errors"]))
        self.assertEqual(mensaje["log_tail"], "log")
        self.assertFalse(mensaje["untrusted_data"]["native_verdict"]["check_complete"])


class Servidor(unittest.TestCase):
    OPERACIONES = {
        "xedit_compare": ("compare", {"left": {"ident": "IronSword"}, "right": {"ident": "Daga"}}),
        "xedit_batch_read": ("batch_read", {"requests": [{"op": "plugins"}]}),
        "xedit_resolve": ("resolve", {"ident": "Prueba.esp:000804"}),
        "xedit_scan": ("query", {}),
        "xedit_schema": ("schema", {}),
        "xedit_patch_preview": (
            "patch",
            {"name": "A.esp", "records": [{"record": "IronSword", "from": "Skyrim.esm"}]},
        ),
        "xedit_merge": (
            "patch",
            {
                "name": "Mi",
                "changes": [{"record": "IronSword", "path": "FULL", "from": "Skyrim.esm"}],
            },
        ),
        "xedit_redirect": (
            "patch",
            {
                "name": "Mi",
                "changes": [
                    {
                        "record": "Skyrim.esm:009100",
                        "path": r"Items\[0]\CNTO\Item",
                        "expected_ref": "Skyrim.esm:012EB7",
                        "ref": "Ultimo.esp:000800",
                    }
                ],
            },
        ),
        "xedit_translate": (
            "patch",
            {
                "name": "Mi",
                "translations": [
                    {"record": "IronSword", "path": "FULL", "expected": "Sword", "text": "Espada"}
                ],
            },
        ),
        "xedit_leveled_list": (
            "patch",
            {
                "name": "Mi",
                "entries": [{"record": "LItemSword", "item": "IronSword", "level": 1, "count": 2}],
            },
        ),
        "xedit_recipe": (
            "patch",
            {
                "name": "Mi",
                "recipes": [
                    {
                        "editor_id": "MiReceta",
                        "product": "IronSword",
                        "workbench": "Forja",
                        "count": 1,
                        "ingredients": [{"item": "Iron", "count": 1}],
                    }
                ],
            },
        ),
        "xedit_list_cycles": ("list_cycles", {}),
        "xedit_verify_patch": ("verify_patch", {"name": "Mi.esp"}),
        "xedit_plugins": ("plugins", {}),
        "xedit_plugin_contents": ("contents", {"plugin": "Prueba.esp"}),
        "xedit_element": ("element", {"ident": "Prueba.esp:000804"}),
        "xedit_references": ("references", {"ident": "Prueba.esp:000804"}),
        "xedit_query": ("query", {"signature": "WEAP"}),
        "xedit_record": ("record", {"ident": "Prueba.esp:000804"}),
        "xedit_check": ("check", {}),
        "xedit_conflict": ("conflict", {"ident": "Prueba.esp:000804"}),
        "xedit_conflicts": ("conflicts", {"signature": "WEAP"}),
        "xedit_snapshot": ("snapshot", {}),
        "xedit_proposal": (
            "propose",
            {
                "ident": "Prueba.esp:000804",
                "choices": [{"path": "DATA - Game Data\\Damage", "value": "15"}],
            },
        ),
    }

    def setUp(self):
        cfg = config.Config(Path("prueba"), {})
        with patch.object(config, "load", return_value=cfg):
            self.servidor = mcp_server.Server()
        self.servidor.ops = Mock(spec=mcp_server.Ops)

    def test_cada_herramienta_de_motor_publica_y_aplica_el_mismo_timeout(self):
        with patch.object(config.Config, "max_timeout", 83):
            herramientas = {
                t["name"]: t["inputSchema"]["properties"] for t in self.servidor.tools()
            }
            self.assertEqual(
                set(herramientas),
                set(self.OPERACIONES)
                | {
                    "xedit_status",
                    "xedit_job",
                    "xedit_capabilities",
                    "xedit_dependencies",
                    "xedit_snapshot_diff",
                    "xedit_patch_details",
                    "xedit_jobs",
                    "xedit_session",
                    "xedit_cancel_job",
                    "xedit_result",
                },
            )
            self.assertNotIn("timeout", herramientas["xedit_status"])
            for nombre, (metodo, argumentos) in self.OPERACIONES.items():
                with self.subTest(nombre=nombre):
                    operacion = getattr(self.servidor.ops, metodo)
                    operacion.reset_mock()
                    operacion.return_value = RunResult(True)
                    campo = herramientas[nombre]["timeout"]
                    self.assertEqual((campo["minimum"], campo["maximum"]), (5, 83))
                    for invalido in (4, 84, True, "xx", 5.5):
                        respuesta = self.servidor.dispatch(
                            nombre, dict(argumentos, timeout=invalido)
                        )
                        self.assertTrue(respuesta["isError"])
                    operacion.assert_not_called()
                    for valido in (5, 83):
                        respuesta = self.servidor.dispatch(nombre, dict(argumentos, timeout=valido))
                        self.assertFalse(respuesta["isError"])
                        self.assertEqual(operacion.call_args.kwargs["timeout"], valido)
        self.assertTrue(self.servidor.dispatch("xedit_status", {"timeout": 60})["isError"])

    def test_enteros_compatibles_y_errores_de_tipo(self):
        for valor in (5, "5", " +5 ", 5.0):
            self.assertEqual(mcp_server._int_arg({"a": valor}, "a", None), 5)
        for valor in (True, False, 3.9, "3.0", "dos", [], {}):
            with self.assertRaises(ValueError):
                mcp_server._int_arg({"a": valor}, "a", 1)
        self.assertEqual(mcp_server._int_arg({}, "a", 10), 10)

    def test_argumentos_invalidos_se_rechazan_antes_de_llegar_al_motor(self):
        for argumentos in (
            [],
            None,
            {},
            {"signature": 10},
            {"signature": "WEAP", "extra": 1},
            {"signature": "WEAP", "fields": False},
            {"signature": "WEAP", "fields": [0]},
        ):
            with self.subTest(argumentos=argumentos):
                respuesta = self.servidor.dispatch("xedit_query", argumentos)
                self.assertTrue(respuesta["isError"])
                self.assertTrue(contenido(respuesta)["errors"])
        self.servidor.ops.query.assert_not_called()

    def intercambiar(self, lineas):
        entrada = io.StringIO("\n".join(lineas) + "\n")
        salida = io.StringIO()
        with (
            patch.object(sys, "stdin", entrada),
            patch.object(sys, "stdout", salida),
            patch.object(mcp_server, "_OUT", None),
            patch.object(mcp_server, "Server", return_value=self.servidor),
        ):
            self.assertEqual(mcp_server.serve(), 0)
            self.assertIs(sys.stdout, salida)
            self.assertIsNone(mcp_server._OUT)
        return [json.loads(linea) for linea in salida.getvalue().splitlines()]

    def test_stdio_llama_herramienta_y_omite_notificaciones(self):
        self.servidor.ops.record.return_value = RunResult(True, data={"name": "Lápiz\u200b"})
        llamada = {
            "name": "xedit_record",
            "arguments": {"ident": "Prueba.esp:000804", "timeout": 75},
        }
        respuestas = self.intercambiar(
            [
                '{"jsonrpc":"2.0","method":"notifications/initialized"}',
                solicitud(12, "tools/call", llamada),
                solicitud(13, "tools/call", {"name": "xedit_record", "arguments": {}}),
            ]
        )
        self.assertEqual([r["id"] for r in respuestas], [12, 13])
        self.assertEqual(contenido(respuestas[0]["result"])["untrusted_data"], {"name": "Lápiz"})
        self.assertTrue(respuestas[1]["result"]["isError"])
        self.servidor.ops.record.assert_called_once()
        self.assertEqual(self.servidor.ops.record.call_args.kwargs["timeout"], 75)

    def test_stdio_drena_la_linea_larga_y_continua_tras_errores(self):
        with patch.object(mcp_server, "MAX_REQUEST_CHARS", 180):
            respuestas = self.intercambiar(
                [
                    "x" * 2000,
                    "{",
                    "[]",
                    solicitud(True, "ping"),
                    solicitud(1, "inexistente"),
                    solicitud(2, "tools/call", {"name": "xedit_save"}),
                    solicitud(3, "tools/call", {"name": False}),
                    solicitud(4, "ping"),
                ]
            )
        self.assertEqual(
            [r["error"]["code"] for r in respuestas[:-1]],
            [-32600, -32700, -32600, -32600, -32601, -32602, -32602],
        )
        self.assertEqual(respuestas[-1], {"jsonrpc": "2.0", "id": 4, "result": {}})

    def test_los_limites_del_decodificador_json_no_cierran_la_sesion(self):
        # Los límites de enteros y anidamiento cambian entre intérpretes.
        decodificar = json.loads

        def simular_limite(linea):
            if linea == "[[]]":
                raise RecursionError("profundidad")
            if linea == "999":
                raise ValueError("demasiados dígitos")
            return decodificar(linea)

        with patch.object(mcp_server.json, "loads", side_effect=simular_limite):
            respuestas = self.intercambiar(["[[]]", "999", solicitud(8, "ping")])
        self.assertEqual([r["error"]["code"] for r in respuestas[:2]], [-32700, -32700])
        self.assertEqual(respuestas[2]["result"], {})

    def test_una_falla_de_arranque_restaura_la_salida(self):
        salida = io.StringIO()
        with (
            patch.object(sys, "stdin", io.StringIO()),
            patch.object(sys, "stdout", salida),
            patch.object(mcp_server, "_OUT", None),
            patch.object(config, "load", side_effect=ValueError("config")),
        ):
            with self.assertRaisesRegex(ValueError, "config"):
                mcp_server.serve()
            self.assertIs(sys.stdout, salida)
            self.assertIsNone(mcp_server._OUT)


class Trabajos(unittest.TestCase):
    """Los clientes MCP cortan una llamada larga; la operación debe sobrevivir."""

    def setUp(self):
        self.enterContext(patch.object(mcp_server, "WAIT_SECONDS", 0.05))
        with patch.object(config, "load", return_value=config.Config(Path("prueba"), {})):
            self.servidor = mcp_server.Server()
        self.servidor.ops = Mock(spec=mcp_server.Ops)
        self.seguir = threading.Event()
        self.addCleanup(self.seguir.set)

        def lento(*_args, **_kwargs):
            self.seguir.wait(20)
            return RunResult(True, data={"listo": 1})

        self.servidor.ops.plugins.side_effect = lento

    def terminar(self, trabajo):
        self.seguir.set()
        self.assertTrue(self.servidor.jobs[-1].done.wait(20))
        return contenido(self.servidor.call("xedit_job", {"job_id": trabajo}))

    def test_una_operacion_larga_se_retoma_con_su_identificador(self):
        inicio = contenido(self.servidor.call("xedit_plugins", {}))
        self.assertEqual(inicio["status"], "running")
        self.assertEqual(contenido(self.servidor.call("xedit_job", {}))["job_id"], inicio["job_id"])
        self.assertEqual(self.terminar(inicio["job_id"])["untrusted_data"], {"listo": 1})
        self.servidor.ops.plugins.assert_called_once()

    def test_repetir_la_llamada_no_abre_otra_sesion(self):
        primero = contenido(self.servidor.call("xedit_plugins", {}))
        segundo = contenido(self.servidor.call("xedit_plugins", {}))
        self.assertEqual(primero["job_id"], segundo["job_id"])
        self.seguir.set()
        self.servidor.jobs[-1].done.wait(20)
        final = contenido(self.servidor.call("xedit_plugins", {}))
        self.assertEqual(final["untrusted_data"], {"listo": 1})
        self.servidor.ops.plugins.assert_called_once()
        # Entregado el resultado, la misma llamada es una consulta nueva.
        self.servidor.call("xedit_plugins", {})
        self.assertEqual(self.servidor.ops.plugins.call_count, 2)

    def test_otra_operacion_espera_su_turno_y_el_estado_responde_siempre(self):
        trabajo = contenido(self.servidor.call("xedit_plugins", {}))["job_id"]
        ocupado = self.servidor.call("xedit_query", {"signature": "WEAP"})
        self.assertTrue(ocupado["isError"])
        self.assertIn(trabajo, contenido(ocupado)["errors"][0])
        self.servidor.ops.query.assert_not_called()
        with patch.object(config.Config, "status", return_value={"game": "sse"}):
            self.assertFalse(self.servidor.call("xedit_status", {})["isError"])

    def test_errores_de_trabajos(self):
        self.assertTrue(self.servidor.call("xedit_job", {})["isError"])
        self.assertTrue(self.servidor.call("xedit_job", {"job_id": "x"})["isError"])
        self.servidor.ops.record.side_effect = ZeroDivisionError("interno")
        with (
            patch.object(mcp_server, "WAIT_SECONDS", 20),
            patch.object(sys, "stderr", io.StringIO()),
        ):
            respuesta = self.servidor.call("xedit_record", {"ident": "A"})
        self.assertTrue(respuesta["isError"])
        self.assertIn("interno", contenido(respuesta)["errors"][0])


class Escritura(unittest.TestCase):
    PLAN = {"name": "A.esp", "records": [{"record": "IronSword", "from": "Skyrim.esm"}]}

    def setUp(self):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        self.raiz = Path(temporal.name).resolve()
        self.cfg = config.Config(self.raiz / "root", {})
        self.cfg.root.mkdir()
        with patch.object(config, "load", return_value=self.cfg):
            self.servidor = mcp_server.Server()
        self.servidor.ops = Mock(spec=mcp_server.Ops)
        self.servidor.ops.patch.return_value = RunResult(True)
        self.servidor.ops.refresh_snapshot.return_value = RunResult(True)

    def nombres(self):
        return {t["name"] for t in self.servidor.tools()}

    def test_capacidades_muestran_las_herramientas_y_limites_disponibles_ahora(self):
        for dar_permiso in (
            lambda: None,
            lambda: authoring.enable(self.cfg, self.raiz / "Salida"),
            lambda: publication.allow_refresh(self.cfg, True),
            lambda: authoring.disable(self.cfg),
        ):
            dar_permiso()
            estado = self.servidor.dispatch("xedit_capabilities", {})["structuredContent"][
                "untrusted_data"
            ]
            self.assertEqual(set(estado["tools"]), self.nombres())
            self.assertEqual(estado["permissions"], self.cfg.status()["permissions"])
            self.assertIn("xedit_recipe", estado["patch"]["workflows"])
            self.assertIn("schema", estado["batch_operations"])
            self.assertGreater(estado["read_session"]["max_batches"], 0)
            self.assertFalse(estado["constraints_complete"])

    def test_las_herramientas_de_escritura_siguen_al_permiso_de_la_persona(self):
        escritura = {t["name"] for t in mcp_server.WRITE_TOOLS}
        self.assertFalse(self.nombres() & escritura)
        self.assertTrue(self.servidor.dispatch("xedit_patch_create", self.PLAN)["isError"])
        self.servidor.ops.patch.assert_not_called()
        authoring.enable(self.cfg, self.raiz / "Parches")
        self.assertTrue(escritura <= self.nombres())
        self.assertFalse(self.cfg.status()["audit_only"])
        self.assertFalse(self.cfg.status()["permissions"]["replace"])
        self.assertTrue(self.servidor.dispatch("xedit_refresh", {})["isError"])
        publication.allow_refresh(self.cfg, True)
        self.assertFalse(self.servidor.dispatch("xedit_refresh", {})["isError"])
        self.assertIsNone(self.servidor.ops.refresh_snapshot.call_args.kwargs["keep"])
        for t in self.servidor.tools():
            if t["name"] in escritura | {"xedit_refresh"}:
                self.assertTrue(t["annotations"]["destructiveHint"])
        authoring.disable(self.cfg)
        self.assertFalse(self.nombres() & escritura)
        self.assertTrue(self.servidor.dispatch("xedit_refresh", {})["isError"])

    def test_el_plan_llega_completo_y_sin_argumentos_ajenos(self):
        authoring.enable(self.cfg, self.raiz / "Parches")
        self.servidor.dispatch("xedit_patch_preview", dict(self.PLAN, timeout=60))
        llamada = self.servidor.ops.patch.call_args
        self.assertEqual(llamada.args[0], self.PLAN)
        self.assertTrue(llamada.kwargs["preview"])
        como_texto = dict(self.PLAN, records=json.dumps(self.PLAN["records"]), replace=True)
        self.assertTrue(self.servidor.dispatch("xedit_patch_create", como_texto)["isError"])
        self.servidor.ops.patch.assert_called_once()
        self.servidor.dispatch("xedit_patch_preview", como_texto)
        llamada = self.servidor.ops.patch.call_args
        self.assertEqual(llamada.args[0], self.PLAN)
        self.assertEqual((llamada.kwargs["preview"], llamada.kwargs["replace"]), (True, True))

    def test_el_ejemplo_de_la_descripcion_es_un_plan_valido(self):
        ejemplo = json.loads(mcp_server._EXAMPLE.split("Example: ")[1])
        self.assertEqual(
            authoring.compile_plan(ejemplo)["records"][0]["edits"][0]["path"],
            "DATA - Game Data\\Damage",
        )
