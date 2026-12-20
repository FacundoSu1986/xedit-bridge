"""Llegar al supervisor de la consola sin un motor ni ventanas reales."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xedit_bridge import config, labgate, locks, runner


@unittest.skipUnless(sys.platform == "win32", "La sesión usa un directorio físico de Windows")
class Supervisor(unittest.TestCase):
    def setUp(self):
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.root = Path(carpeta.name)
        self.cfg = config.Config(self.root, {})
        self.bridge = runner.Bridge(self.cfg)
        self.perfil = config.Profile(
            "Mod.esp", self.root / "admissions" / ("a" * 16) / "Data", ["Mod.esp"], {}
        )
        self.sesion = self.bridge._prepare(self.perfil)

    def ejecutar(self, resultado, codigo=0, tiempo=10, activo=False):
        proceso = Mock(pid=100, returncode=codigo)
        proceso.poll.return_value = None if activo else codigo
        trabajo = Mock()
        if resultado is not None:
            (self.sesion / "result.json").write_bytes(
                resultado if isinstance(resultado, bytes) else json.dumps(resultado).encode()
            )
        (self.sesion / "run.log").write_text("ok", encoding="ascii")
        with (
            patch.object(self.bridge, "_launch", return_value=(proceso, trabajo)),
            patch.object(runner.dialog_policy, "watch"),
            patch.object(runner.win32gui, "dialog_text", return_value=[]),
            patch.object(runner.win32gui, "request_main_close", return_value=False),
            patch.object(runner.time, "monotonic", side_effect=range(0, 10000)),
            patch.object(runner.time, "sleep"),
        ):
            salida = self.bridge._run_locked("", self.perfil, tiempo, self.sesion, None)
            trabajo.close.assert_called_once()
            if activo:
                proceso.kill.assert_called_once()
            return salida

    def test_sentinela_de_sesion_y_codigo_de_salida(self):
        base = {"ok": True, "run_id": self.sesion.name, "done": True}
        for cambios, codigo, ok in [
            ({}, 0, True),
            ({"done": False}, 0, False),
            ({"run_id": "otra"}, 0, False),
            ({}, 2, False),
            ({"ok": "false"}, 0, False),
            ({"errors": "inesperado"}, 1, False),
        ]:
            with self.subTest(cambios=cambios, codigo=codigo):
                salida = self.ejecutar({**base, **cambios}, codigo)
                self.assertIs(salida.ok, ok)
                self.assertEqual(salida.returncode, codigo)
                if not ok:
                    self.assertFalse(salida.data.get("ok"))

    def test_salida_ausente_truncada_o_invalidamente_codificada(self):
        for salida in (None, b"\xff", b"{}", b"{", b"[]"):
            with self.subTest(salida=salida):
                resultado = self.ejecutar(salida)
                self.assertFalse(resultado.ok)
                self.assertTrue(resultado.errors)
                self.assertEqual(resultado.session, self.sesion)

    def test_agotamiento_y_cierre_forzado_invalidan_incluso_un_resultado(self):
        for tiempo in (1, 100):
            with self.subTest(tiempo=tiempo):
                salida = self.ejecutar(
                    {"run_id": self.sesion.name, "done": True, "ok": True},
                    tiempo=tiempo,
                    activo=True,
                )
                self.assertFalse(salida.ok)
                self.assertFalse(salida.data["ok"])
                self.assertTrue(salida.data["shutdown"]["forced"])
                if tiempo == 1:
                    self.assertIn("timeout", salida.error)

    def test_fallo_de_integridad_final_conserva_evidencia_e_invalida_el_resultado(self):
        previo = runner.RunResult(
            True,
            data={"ok": True, "records": [1]},
            session=self.sesion,
            log="evidencia",
            returncode=0,
        )
        with (
            patch.object(locks, "ProcessMutex"),
            patch.object(self.bridge, "_prepare", return_value=self.sesion),
            patch.object(self.bridge, "_run_locked", return_value=previo),
            patch.object(labgate, "check_product"),
            patch.object(
                labgate, "check_admitted", side_effect=[None, labgate.IntegrityChanged("cambió")]
            ),
        ):
            resultado = self.bridge.run("", self.perfil)
        self.assertFalse(resultado.ok)
        self.assertFalse(resultado.data["ok"])
        self.assertEqual(resultado.log, "evidencia")
        self.assertEqual(resultado.session, self.sesion)
        self.assertEqual(resultado.returncode, 0)
        self.assertIn("cambió", resultado.error)
