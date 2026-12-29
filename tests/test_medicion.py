"""Comparación de aperturas independientes y lotes en memoria sin fabricar tiempos."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import medir
from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import mundo
from xedit_bridge import config, ops
from xedit_bridge.read_session import ReadSession


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Medicion(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = config.Config(root, {})
        self.prof = perfil(self.cfg, mundo())
        self.sim = self.enterContext(simulado(self.cfg, self.prof))
        self.api = ops.Ops(self.cfg)

    def test_mismo_contenido_midiendo_apertura_y_lotes(self):
        informe = medir.ejecutar(self.api, self.prof.snapshot_id, 3, 5, medir.CONSULTAS)
        self.assertEqual(len(self.sim.sesiones), 4)
        self.assertTrue(informe["resultados_identicos"] and informe["integridad_final"])
        self.assertEqual(informe["snapshot_id"], self.prof.snapshot_id)
        self.assertEqual(informe["consultas_por_lote"], len(medir.CONSULTAS))
        self.assertGreaterEqual(informe["apertura_s"], 0)
        for key in ("sesion", "independiente"):
            self.assertEqual(informe[key]["samples"], 3)
            self.assertLessEqual(informe[key]["p50_s"], informe[key]["p95_s"])
            self.assertIsNone(informe[key]["peak_job_memory_bytes"])
        self.assertTrue(informe["advertencias"])
        self.assertEqual(list((self.cfg.work_dir / "read").iterdir()), [])

    def test_una_respuesta_distinta_falla_y_cierra_el_worker(self):
        leer = ReadSession.read

        def alterada(*a, **kw):
            respuesta = leer(*a, **kw)
            respuesta.data["results"][0]["inesperado"] = True
            return respuesta

        with (
            patch.object(ReadSession, "read", alterada),
            self.assertRaisesRegex(ValueError, "contenido"),
        ):
            medir.ejecutar(self.api, None, 1, 5, medir.CONSULTAS)
        self.assertEqual(list((self.cfg.work_dir / "read").iterdir()), [])

    def test_prohibe_operaciones_que_escriben_y_tamanos_invalidos(self):
        for n, lote in [(0, medir.CONSULTAS), (33, medir.CONSULTAS), (1, [{"op": "patch"}])]:
            with self.assertRaises(ValueError):
                medir.ejecutar(self.api, None, n, 5, lote)
        self.assertFalse(self.sim.sesiones)
