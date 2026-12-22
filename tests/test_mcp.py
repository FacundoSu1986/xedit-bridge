"""Comprobaciones del protocolo MCP y de la integridad del informe transportado."""

import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xedit_bridge import config, mcp_server, native, safety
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
                set(herramientas), set(self.OPERACIONES) | {"xedit_status", "xedit_job"}
            )
            self.assertNotIn("timeout", herramientas["xedit_status"])
            for nombre, (metodo, argumentos) in self.OPERACIONES.items():
                with self.subTest(nombre=nombre):
                    operacion = getattr(self.servidor.ops, metodo)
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
