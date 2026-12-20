"""Comprobar generación de Pascal y fronteras de las entradas públicas."""

import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from xedit_bridge import cli, config, labgate, ops, pascal, runner

ROOT = Path(__file__).resolve().parents[1]


class Literales(unittest.TestCase):
    def test_escapa_comillas_y_emite_bytes_sin_perder_el_texto(self):
        for texto, esperado in [
            ("", "''"),
            ("a'b", "'a''b'"),
            ("ñ\n", "#241 + #10"),
            ("A\tB", "'A' + #9 + 'B'"),
        ]:
            with self.subTest(texto=texto):
                self.assertEqual(pascal.pliteral(texto), esperado)
        with self.assertRaises(ValueError):
            pascal.pliteral("🚗")

    def test_un_dato_no_se_reinterpreta_como_plantilla(self):
        dato = "@PRELUDE@@BODY@@OUT@@RUNID@"
        for cuerpo in (
            pascal.body_query("LVLI", "Mod.esp", fields=[("ruta", dato)]),
            pascal.body_record(dato, "edid", "Mod.esp", 10),
        ):
            codigo = pascal.render(cuerpo, dato, dato)
            self.assertEqual(codigo.count("XB_OUT ="), 1)
            self.assertIn("XB_RUN_ID = '" + dato + "'", codigo)
            self.assertIn("XB_OUT = '" + dato + "'", codigo)
            self.assertIn(cuerpo.strip().split(dato)[0].splitlines()[-1].strip() + dato, codigo)
            self.assertTrue(codigo.isascii())

    def test_identificador_ambiguo_se_rechaza_antes_de_seleccionar_copia(self):
        api = ops.Ops(config.Config(Path("."), {}))
        with patch.object(api, "_profile") as elegir, patch.object(api.bridge, "run") as ejecutar:
            for valor in (
                "A.esp:1234567",
                "A.esp:$1234567",
                "A.esp:0X1234567",
                "0x1234567",
                "$1234567",
                "0xZZ",
                "A.esp:123456789",
                "A.esp:ZZZ",
                "",
            ):
                with self.subTest(valor=valor):
                    self.assertFalse(api.record(valor).ok)
            elegir.assert_not_called()
            ejecutar.assert_not_called()
        for valor in ("1", "08Fd67", "fe001800", "$000808", "0X000008"):
            self.assertEqual(ops.parse_ident("A.esp:" + valor)[:2], ("A.esp", "formid"))
        self.assertEqual(ops.parse_ident("1234567")[1], "edid")


class Entrada(unittest.TestCase):
    def test_ayuda_y_errores_de_arranque(self):
        for orden in [["bridge.py"], ["-m", "xedit_bridge"], ["run_admit.py"], ["run_mcp.py"]]:
            with self.subTest(orden=orden):
                ayuda = subprocess.run(
                    [sys.executable, "-B", *orden, "--help"],
                    capture_output=True,
                    cwd=ROOT,
                    timeout=15,
                )
                self.assertEqual(ayuda.returncode, 0, ayuda.stderr)
                self.assertIn(b"usage:", ayuda.stdout)
        for orden in [
            ["bridge.py", "status", "--config"],
            ["-m", "xedit_bridge", "status", "--config"],
            ["run_mcp.py"],
        ]:
            with self.subTest(orden=orden):
                fallo = subprocess.run(
                    [sys.executable, "-B", *orden, "inexistente.json"],
                    capture_output=True,
                    cwd=ROOT,
                    timeout=15,
                )
                self.assertEqual(fallo.returncode, 1, fallo.stderr)
                self.assertNotIn(b"Traceback", fallo.stderr)
                self.assertTrue(fallo.stderr)
                self.assertFalse(fallo.stdout)

    def test_query_y_record_informan_exito_y_fallo_en_json(self):
        for orden, parametro in [("query", "LVLI"), ("record", "A.esp:000800")]:
            for ok in (False, True):
                out = io.StringIO()
                with (
                    self.subTest(orden=orden, ok=ok),
                    patch.object(config, "load"),
                    patch.object(
                        ops.Ops,
                        orden,
                        return_value=runner.RunResult(ok=ok, error=None if ok else "falló"),
                    ),
                    patch.object(sys, "stdout", out),
                ):
                    self.assertEqual(cli.main([orden, parametro, "--json"]), 0 if ok else 1)
                    self.assertEqual(json.loads(out.getvalue())["ok"], ok)

    def test_plataforma_se_valida_al_ejecutar(self):
        with (
            patch.object(sys, "platform", "linux"),
            self.assertRaisesRegex(RuntimeError, "Windows"),
        ):
            labgate.check_platform()

    def test_se_identifica_el_archivo_que_cambio_sin_reautorizarlo(self):
        cfg = config.Config(Path("."), {"bridge.py": "huella anterior"})
        with (
            patch.object(labgate, "check_platform"),
            patch.object(labgate, "physical"),
            patch.object(Path, "stat") as estado,
            patch.object(labgate, "sha", return_value=labgate.ENGINE_SHA),
            patch.object(labgate, "product_identity", return_value={"bridge.py": "nuevo"}),
            self.assertRaisesRegex(labgate.IntegrityChanged, r"bridge\.py"),
        ):
            estado.return_value.st_nlink = 1
            labgate.check_product(cfg)
