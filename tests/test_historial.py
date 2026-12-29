"""Limpieza voluntaria del historial MCP, incluidas sus respuestas paginadas."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from xedit_bridge import config, fsx, jobs, labgate, locks, maintenance


class Historial(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config(
            Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(), {}
        )
        self.enterContext(patch.object(labgate, "check_product"))
        if os.name != "nt":
            self.enterContext(patch.object(locks.ProcessMutex, "acquire", return_value=True))

    def crear(self, n):
        identificador = f"{n:012x}"
        registro = jobs.Journal(self.cfg, identificador, "xedit_plugins")
        with registro.active(jobs.Control()):
            pagina = jobs.store_result(
                self.cfg, {"ok": True, "untrusted_data": {"texto": "a" * 1500}}
            )
            registro.finish(
                {"ok": False, "job_id": identificador, "result_id": pagina, "status": "failed"}
            )
        carpeta = registro.root
        archivo = self.cfg.work_dir / "responses" / (pagina + ".json")
        for ruta in [carpeta, archivo]:
            os.utime(ruta, (n, n))
        return carpeta, archivo

    def limpiar(self, conservar=0, aplicar=True):
        return maintenance.clean(self.cfg, conservar, False, aplicar, mcp_history=True)

    def test_solo_los_terminados_fuera_del_plazo_y_solo_con_permiso(self):
        anterior, pagina = self.crear(5)
        actual, reciente = self.crear(10)
        recibo = self.cfg.root / "receipts" / "uno.json"
        respaldo = self.cfg.work_dir / "patches" / ("e" * 16) / "previous.esp"
        for ruta in [recibo, respaldo]:
            fsx.write(ruta, {"preservar": True})
        self.assertEqual(maintenance.clean(self.cfg, 0, False, True)["candidates"], [])
        previa = self.limpiar(1, False)
        self.assertTrue(anterior.is_dir() and pagina.is_file())
        self.assertTrue(previa["bytes"] > 0)
        aplicada = self.limpiar(1)
        self.assertEqual(aplicada["bytes"], previa["bytes"])
        self.assertFalse(anterior.exists() or pagina.exists())
        self.assertTrue(actual.is_dir() and reciente.is_file())
        self.assertTrue(recibo.is_file() and respaldo.is_file())
        self.assertEqual(jobs.recover(self.cfg, actual.name)["result_id"], reciente.stem)

    def test_no_limpia_un_trabajo_activo_danado_o_con_archivos_externos(self):
        con_extra, externa = self.crear(5)
        (con_extra / "usuario.txt").write_text("mío", encoding="utf-8")
        corrupta, pagina = self.crear(10)
        fsx.replace(corrupta / "state.json", {"job_id": "otro"})
        activa = jobs.Journal(self.cfg, "f" * 12, "xedit_query")
        with activa.active(jobs.Control()):
            resultado = jobs.store_result(self.cfg, {"ok": True})
            informe = self.limpiar()
            self.assertFalse(informe["candidates"])
            self.assertTrue(informe["skipped"])
            self.assertTrue((activa.root / "state.json").is_file())
            self.assertIsNotNone(jobs.page(self.cfg, resultado, None))
        self.assertTrue(pagina.is_file() and externa.is_file())
        self.assertTrue(con_extra.is_dir() and corrupta.is_dir())

    def test_respuesta_inmediata_y_archivos_ajenos(self):
        identificador = jobs.store_result(self.cfg, {"ok": True})
        carpeta = self.cfg.work_dir / "responses"
        ajeno = carpeta / ("b" * 32 + ".json")
        fsx.write(ajeno, {"id": ajeno.stem, "otra": "cosa"})
        self.limpiar()
        self.assertFalse((carpeta / (identificador + ".json")).exists())
        self.assertTrue(ajeno.is_file())
