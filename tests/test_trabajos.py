"""Resultados duraderos, cancelación y entrega completa incluso al recortar."""

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xedit_bridge import config, fsx, jobs, mcp_server
from xedit_bridge.runner import RunResult


class TrabajosPersistentes(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config(
            Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(), {}
        )
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()
        self.server.ops = Mock(spec=mcp_server.Ops)
        self.server.ops.plugins.return_value = RunResult(
            True, {"plugins": [{"name": "Uno\u202e.esp"}]}
        )

    def test_se_recupera_el_resultado_saneado_en_otro_proceso(self):
        first = self.server.call("xedit_plugins", {})["structuredContent"]
        self.assertEqual(first["status"], "done")
        other = mcp_server.Server()
        recovered = other.call("xedit_job", {"job_id": first["job_id"]})["structuredContent"]
        self.assertEqual(first, recovered)
        self.assertNotIn("\u202e", str(recovered))
        self.server.ops.plugins.assert_called_once()
        history = other.call("xedit_jobs", {})["structuredContent"]["untrusted_data"]
        self.assertEqual(history["jobs"][0]["job_id"], first["job_id"])
        self.assertIn("p95_s", history["timings"]["xedit_plugins"])

    def test_un_resultado_largo_se_recupera_completo_incluso_tras_reiniciar(self):
        valor = ("a" * 1600 + "ñ\u200b") * 18
        self.server.ops.plugins.return_value = RunResult(True, {"texto": valor})
        recorte = self.server.call("xedit_plugins", {})["structuredContent"]
        self.assertEqual(recorte["error_code"], "RESPONSE_TRUNCATED")
        other = mcp_server.Server()
        args = {"result_id": recorte["result_id"]}
        self.assertTrue(other.call("xedit_result", dict(args, cursor="incorrecto"))["isError"])
        texto = ""
        for _ in range(10):
            pagina = other.call("xedit_result", args)["structuredContent"]["untrusted_data"]
            texto += pagina["chunk"]
            if not pagina["next_cursor"]:
                break
            args["cursor"] = pagina["next_cursor"]
        self.assertEqual(json.loads(texto)["untrusted_data"]["texto"], valor.replace("\u200b", ""))

    def test_la_recuperacion_no_recorta_claves_largas_de_rutas_distintas(self):
        ruta = "Estructura muy larga\\" * 13
        valores = {ruta + "Valor": 1, ruta + "Peso": 2, "C\u200bampo": "a\u202eb"}
        self.server.ops.plugins.return_value = RunResult(True, {"campos": valores})
        respuesta = self.server.call("xedit_plugins", {})["structuredContent"]
        self.assertEqual(respuesta["error_code"], "RESPONSE_TRUNCATED")
        pagina = self.server.call("xedit_result", {"result_id": respuesta["result_id"]})
        datos = json.loads(pagina["structuredContent"]["untrusted_data"]["chunk"])
        self.assertEqual(
            datos["untrusted_data"]["campos"], {ruta + "Valor": 1, ruta + "Peso": 2, "Campo": "ab"}
        )

    def test_informa_el_mayor_pico_de_los_motores_y_lo_conserva(self):
        def abrir(*args, **kwargs):
            for memoria in [None, 100, 0, 125, 80]:
                jobs.observe_peak(memoria)
            return RunResult(True, {})

        self.server.ops.plugins.side_effect = abrir
        respuesta = self.server.call("xedit_plugins", {})["structuredContent"]
        self.assertEqual(respuesta["peak_job_memory_bytes"], 125)
        otra = mcp_server.Server()
        resumen = otra.call("xedit_jobs", {})["structuredContent"]["untrusted_data"]
        self.assertEqual(resumen["jobs"][0]["peak_job_memory_bytes"], 125)
        self.assertEqual(resumen["timings"]["xedit_plugins"]["peak_job_memory_bytes"], 125)

    def test_cancelar_en_una_etapa_no_permite_llegar_a_publicar(self):
        self.enterContext(patch.object(mcp_server, "WAIT_SECONDS", 0))
        arrancado, seguir = threading.Event(), threading.Event()
        self.addCleanup(seguir.set)
        escribir = Mock()

        def preparar(_plan, progress, **opciones):
            progress("verify")
            arrancado.set()
            seguir.wait(10)
            progress("publish")
            escribir()
            return RunResult(True)

        self.server.ops.patch.side_effect = preparar
        inicio = self.server.call("xedit_patch_preview", {"name": "A", "records": []})[
            "structuredContent"
        ]
        self.assertTrue(arrancado.wait(2))
        trabajo = {"job_id": inicio["job_id"]}
        self.assertTrue(self.server.call("xedit_cancel_job", trabajo)["structuredContent"]["ok"])
        seguir.set()
        self.assertTrue(self.server.jobs[-1].done.wait(2))
        result = mcp_server.Server().call("xedit_job", trabajo)["structuredContent"]
        self.assertEqual(result["error_code"], "CANCELLED")
        self.assertEqual(result["status"], "cancelled")
        escribir.assert_not_called()

    def test_un_corte_sin_resultado_no_se_confunde_con_una_sesion_activa(self):
        ident = "f" * 12
        ruta = self.cfg.work_dir / "mcp_jobs" / ident / "state.json"
        fsx.write(
            ruta, {"job_id": ident, "tool": "xedit_plugins", "status": "running", "started_at": 1}
        )
        salida = self.server.call("xedit_job", {"job_id": ident})["structuredContent"]
        self.assertFalse(salida["ok"])
        self.assertEqual(salida["error_code"], "INTERRUPTED")
        self.assertEqual(salida["status"], "interrupted")
        self.assertTrue(self.server.call("xedit_job", {"job_id": "../otra"})["isError"])

    def test_no_anuncia_cancelacion_si_la_publicacion_ya_comenzo(self):
        self.enterContext(patch.object(mcp_server, "WAIT_SECONDS", 0))
        publicando, seguir = threading.Event(), threading.Event()
        self.addCleanup(seguir.set)

        def preparar(_plan, progress, **opciones):
            progress("publish")
            publicando.set()
            seguir.wait(10)
            return RunResult(True)

        self.server.ops.patch.side_effect = preparar
        inicio = self.server.call("xedit_patch_preview", {"name": "A", "records": []})[
            "structuredContent"
        ]
        self.assertTrue(publicando.wait(2))
        trabajo = {"job_id": inicio["job_id"]}
        result = self.server.call("xedit_cancel_job", trabajo)["structuredContent"]
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "TOO_LATE")
        seguir.set()
        self.assertTrue(self.server.jobs[-1].done.wait(2))
        self.assertTrue(self.server.call("xedit_job", trabajo)["structuredContent"]["ok"])
