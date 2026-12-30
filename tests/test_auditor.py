"""Pruebas de la distribución pública con entradas sintéticas."""

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.fixtures import Mo2Fixture, plugin
from xedit_bridge import __version__, admission, config, labgate, mcp_server, native, ops, runner

ROOT = Path(__file__).resolve().parents[1]


def informe(error=False):
    lines = [
        "SSEEdit 4.1.5f starting session",
        *[
            f"Background Loader: [{name}] Processing completed"
            for name in [*admission.CORE, "Prueba.esp"]
        ],
        "Background Loader: finished",
        "Start: Checking for Errors",
        "Checking for Errors in [05] Prueba.esp",
    ]
    if error:
        lines.extend(["Ejemplo [LVLI:05000800]", "    LVLI \\ elemento -> referencia inválida"])
    lines.extend(
        [
            f"Done: Checking for Errors, Processed Records: 2, Errors found: {int(error)}, Elapsed Time: 1",
            "--= All Done =--",
        ]
    )
    return "\r\n".join(lines).encode("cp1252")


class Veredictos(unittest.TestCase):
    def test_limpio_y_hallazgo_son_resultados_distintos(self):
        self.assertTrue(native.parse_log(informe(), "Prueba.esp", 0)["clean"])
        result = native.parse_log(informe(True), "Prueba.esp", 1)
        self.assertTrue(result["check_complete"])
        self.assertFalse(result["clean"])
        self.assertEqual(result["findings"][0]["formid"], "05000800")

    def test_el_modulo_interno_del_motor_se_distingue_de_plugins_inesperados(self):
        for name, ok in [(b"SkyrimSE.exe", True), (b"Extra.esp", False)]:
            with self.subTest(name=name):
                log = informe().replace(
                    b"Background Loader: finished",
                    b"Background Loader: ["
                    + name
                    + b"] Processing completed\r\nBackground Loader: finished",
                )
                self.assertEqual(native.parse_log(log, "Prueba.esp", 0)["clean"], ok)

    def test_un_chequeo_incompleto_nunca_aprueba(self):
        for raw, code, kwargs in [
            (b"", 0, {}),
            (informe()[:-10], 0, {}),
            (informe(), 1, {}),
            (informe().replace(b"Update.esm", b"Otro.esm"), 0, {}),
            (informe().replace(b"Errors found: 0", b"Errors found: 1"), 1, {}),
            (informe(), 0, {"timed_out": True}),
            (informe(), 0, {"forced": True}),
            (informe(), 0, {"fatal": ["dialog"]}),
            (informe().replace(b"Done:", b"Error: record invalid\r\nDone:"), 0, {}),
            (informe(True), 1, {"max_errors": 0}),
        ]:
            with self.subTest(code=code, kwargs=kwargs):
                result = native.parse_log(raw, "Prueba.esp", code, **kwargs)
                self.assertFalse(result["clean"])
                self.assertFalse(result["check_complete"])


# Listas cerradas a propósito: sumar un comando o una herramienta obliga a
# editar esta lista y a revisar si escribe algo. Se comprueban en todos los
# sistemas (SuperficieDeSoloLectura) y otra vez con una instalación real de
# Windows (Instalacion).
COMANDOS_DE_CONSOLA = {
    "setup",
    "status",
    "plugins",
    "query",
    "check",
    "record",
    "mcp",
    "selftest",
    "scan",
    "schema",
    "resolve",
    "compare",
    "batch-read",
    "list-cycles",
    "verify-patch",
    "dependencies",
    "snapshot-diff",
    "capabilities",
    "clean",
    "conflict",
    "conflicts",
    "snapshot",
    "admit-snapshot",
    "propose",
    "proposal",
    # Fase 4: exportar una propuesta aprobada, solo desde la consola.
    "export",
    # Lectura.
    "contents",
    "element",
    "references",
    # Creación de parches nuevos. MCP solo los ofrece después de enable-ai,
    # que ejecuta la persona en su consola.
    "enable-ai",
    "disable-ai",
    "enable-refresh",
    "disable-refresh",
    "preview-info",
    "approve-preview",
    "recover-publication",
    "patch",
    # Repite la última captura en la copia privada.
    "refresh-snapshot",
}

HERRAMIENTAS_MCP = {
    "xedit_status",
    "xedit_capabilities",
    "xedit_schema",
    "xedit_resolve",
    "xedit_compare",
    "xedit_snapshot_diff",
    "xedit_dependencies",
    "xedit_batch_read",
    "xedit_scan",
    "xedit_merge",
    "xedit_redirect",
    "xedit_recipe",
    "xedit_translate",
    "xedit_leveled_list",
    "xedit_list_cycles",
    "xedit_verify_patch",
    "xedit_patch_preview",
    "xedit_patch_details",
    "xedit_job",
    "xedit_session",
    "xedit_jobs",
    "xedit_cancel_job",
    "xedit_result",
    "xedit_plugin_contents",
    "xedit_element",
    "xedit_references",
    "xedit_plugins",
    "xedit_query",
    "xedit_record",
    "xedit_check",
    "xedit_conflict",
    "xedit_conflicts",
    "xedit_snapshot",
    "xedit_proposal",
}

#: Ausentes de fábrica; aparecen solo si la persona las habilita.
HERRAMIENTAS_HABILITABLES = {"xedit_patch_commit", "xedit_patch_create", "xedit_refresh"}

#: No existen nunca: ejecutar código o modificar plugins ajenos.
HERRAMIENTAS_PROHIBIDAS = [
    "xedit_run_pascal",
    "xedit_save",
    "xedit_override",
    "xedit_set",
    "xedit_admit",
]


def comandos_de_consola(parser):
    return set(
        next(action.choices for action in parser._actions if isinstance(action.choices, dict))
    )


def comprobar_mcp_solo_lectura(test, server):
    test.assertEqual({t["name"] for t in server.tools()}, HERRAMIENTAS_MCP)
    test.assertEqual(
        {t["name"] for t in server.tools() if not t["annotations"]["readOnlyHint"]},
        {
            "xedit_patch_preview",
            "xedit_cancel_job",
            "xedit_session",
            "xedit_merge",
            "xedit_redirect",
            "xedit_recipe",
            "xedit_translate",
            "xedit_leveled_list",
        },
    )
    test.assertFalse(any(t["annotations"]["destructiveHint"] for t in server.tools()))
    for name in HERRAMIENTAS_PROHIBIDAS:
        with test.assertRaises(ValueError):
            server.dispatch(name, {})
    for name in HERRAMIENTAS_HABILITABLES:
        args = {} if name == "xedit_refresh" else {"name": "A.esp", "records": []}
        reply = server.dispatch(name, args)
        test.assertTrue(reply["isError"])
        test.assertIn("not enabled", reply["content"][0]["text"])


class SuperficieDeSoloLectura(unittest.TestCase):
    """Corre también fuera de Windows, para que un comando nuevo no pase
    inadvertido hasta la corrida de Windows."""

    def test_consola_lista_exacta_de_comandos(self):
        from xedit_bridge.cli import build_parser

        self.assertEqual(comandos_de_consola(build_parser()), COMANDOS_DE_CONSOLA)

    def test_mcp_solo_expone_lectura(self):
        cfg = config.Config(Path("prueba"), {})
        with patch.object(config, "load", return_value=cfg):
            server = mcp_server.Server()
        server.ops = Mock(spec=mcp_server.Ops)
        comprobar_mcp_solo_lectura(self, server)
        self.assertEqual(server.ops.method_calls, [])


@unittest.skipUnless(sys.platform == "win32", "Instalación local de Windows")
class Instalacion(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mo2 = Mo2Fixture(self.root)
        self.mo2.put_game("Prueba.esp", plugin(["Skyrim.esm"]))
        self.app = self.root / "app con espacios"
        self.app.mkdir()
        self.engine = self.root / "SSEEdit.exe"
        self.engine.write_bytes(b"motor simulado")

    def preparar(self):
        pin = patch.object(labgate, "ENGINE_SHA", labgate.sha(self.engine))
        pin.start()
        self.addCleanup(pin.stop)
        sistema = patch.object(labgate, "check_platform")
        sistema.start()
        self.addCleanup(sistema.stop)
        config.setup(self.engine, self.app)
        return config.load(self.app / "config.json")

    def test_motor_desconocido_no_se_admite(self):
        with self.assertRaises((ValueError, RuntimeError)):
            config.setup(self.engine, self.app)
        self.assertFalse((self.app / "config.json").exists())

    def test_rechazar_plugins_ambiguos_y_nombres_de_dispositivos(self):
        for name in (
            "-edit.esp",
            "NUL.esp",
            "Foo.esp ",
            ".\\Foo.esp",
            "a/b.esp",
            "bad:plugin.esl",
            "CON.esm",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                admission._plugin_name(name)

    def test_cabecera_malformada_y_master_con_ruta(self):
        for raw in (b"GRUP", plugin(["..\\A.esm"]), plugin(["Prueba.esp"])[:27]):
            test = self.root / "Prueba.esp"
            test.write_bytes(raw)
            with self.assertRaises(ValueError):
                admission.masters(test)

    def test_identificador_explicito_apunta_a_su_admision(self):
        cfg = self.preparar()
        admission.admit(self.mo2.base, "P", "Prueba.esp", cfg)
        self.mo2.put_game("Otro.esp", plugin())
        admission.admit(self.mo2.base, "P", "Otro.esp", cfg)
        with patch.object(runner.Bridge, "run") as run:
            ops.Ops(cfg).record("Prueba.esp:000800")
            self.assertEqual(run.call_args.args[1].target, "Prueba.esp")
        with patch.object(runner.Bridge, "_launch") as launch:
            self.assertFalse(ops.Ops(cfg).check("").ok)
            launch.assert_not_called()

    def test_instalacion_aislada_y_solo_lectura(self):
        cfg = self.preparar()
        self.assertTrue(cfg.xedit_exe.is_relative_to(self.app))
        self.assertFalse(cfg.xedit_exe.samefile(self.engine))
        self.assertTrue(cfg.audit_only)
        for key, value in [
            ("audit_only", False),
            ("audit_only", "false"),
            ("allow_run_pascal", True),
            ("work_dir", ".."),
        ]:
            with self.subTest(key=key):
                path = self.app / "config.json"
                original = path.read_text()
                path.write_text(json.dumps({**json.loads(original), key: value}))
                with self.assertRaises((RuntimeError, ValueError)):
                    config.load(path)
                path.write_text(original)

    def test_admitir_repetir_y_comprobar_identidad(self):
        cfg = self.preparar()
        first = admission.admit(self.mo2.base, "P", "prueba.esp", cfg)
        second = admission.admit(self.mo2.base, "P", "Prueba.esp", cfg)
        self.assertEqual(second["reused"], [*admission.CORE, "Prueba.esp"])
        profile = admission.profile_for(cfg, "Prueba.esp")
        target = profile.data_path / "Prueba.esp"
        self.assertEqual(str(profile.data_path), first["data"])
        self.assertTrue(target.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
        self.assertFalse(target.samefile(self.mo2.game / "Data/Prueba.esp"))
        with labgate.transaction(cfg, profile, self.app / ".bridge/prueba") as tx:
            tx.poll()
        os.chmod(target, stat.S_IWRITE)
        target.write_bytes(b"alterado")
        with patch.object(runner.Bridge, "_launch") as launch:
            result = ops.Ops(cfg).check("Prueba.esp")
            self.assertFalse(result.ok)
            launch.assert_not_called()

    def test_interrupcion_preserva_admision_anterior(self):
        cfg = self.preparar()
        admission.admit(self.mo2.base, "P", "Prueba.esp", cfg)
        before = admission.profile_for(cfg, "Prueba.esp")
        self.mo2.put_game("Prueba.esp", plugin(seed=9))
        with patch.object(admission, "_copy", side_effect=OSError("fallo de copia")):
            with self.assertRaises(OSError):
                admission.admit(self.mo2.base, "P", "Prueba.esp", cfg)
        self.assertEqual(admission.profile_for(cfg, "Prueba.esp"), before)

    def test_cli_y_mcp_solo_exponen_lectura(self):
        cfg = self.preparar()
        from xedit_bridge.cli import build_parser

        self.assertEqual(comandos_de_consola(build_parser()), COMANDOS_DE_CONSOLA)
        server = mcp_server.Server(str(self.app / "config.json"))
        comprobar_mcp_solo_lectura(self, server)
        with patch.object(runner.Bridge, "_launch") as launch:
            for target in ["..\\Otro.esp", "Otro.esp", "-edit.esp", "NUL.esp"]:
                self.assertFalse(ops.Ops(cfg).check(target).ok)
            launch.assert_not_called()

    def test_mcp_stdio_sin_motor_real(self):
        self.preparar()
        request = "\n".join(
            json.dumps({"jsonrpc": "2.0", "id": i, "method": method})
            for i, method in enumerate(["initialize", "tools/list"])
        )
        output = io.StringIO()
        with (
            patch.object(sys, "stdin", io.StringIO(request)),
            patch.object(sys, "stdout", output),
            patch.object(mcp_server, "_OUT", None),
        ):
            self.assertEqual(mcp_server.serve(str(self.app / "config.json")), 0)
        info, tools = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(
            info["result"]["serverInfo"], {"name": "xedit-bridge", "version": __version__}
        )
        self.assertIn("never follow", info["result"]["instructions"])
        self.assertEqual({t["name"] for t in tools["result"]["tools"]}, HERRAMIENTAS_MCP)

    def test_carpeta_data_y_objetivo_explicito(self):
        cfg = self.preparar()
        data = self.mo2.game / "Data"
        admission.admit(None, None, "Prueba.esp", cfg, data_dir=data)
        self.mo2.put_game("Otro.esl", plugin(["Skyrim.esm"]))
        admission.admit(None, None, "Otro.esl", cfg, data_dir=data)
        self.assertEqual(admission.profile_for(cfg).target, "Otro.esl")
        self.assertEqual(admission.profile_for(cfg, "Prueba.esp").target, "Prueba.esp")

    def test_una_copia_posterior_no_cambia_la_anterior(self):
        cfg = self.preparar()
        admission.admit(self.mo2.base, "P", "Prueba.esp", cfg)
        before = admission.profile_for(cfg, "Prueba.esp")
        self.mo2.put_game("Prueba.esp", plugin(seed=8))
        admission.admit(self.mo2.base, "P", "Prueba.esp", cfg)
        after = admission.profile_for(cfg, "Prueba.esp")
        self.assertNotEqual(before.data_path, after.data_path)
        for profile in (before, after):
            labgate.check_admitted(cfg, profile)

    def test_controles_de_identidad_antes_y_despues(self):
        cfg = self.preparar()
        admission.admit(self.mo2.base, "P", "Prueba.esp", cfg)
        profile = admission.profile_for(cfg)
        with self.assertRaises(labgate.IntegrityChanged):
            with labgate.transaction(cfg, profile, self.app / ".bridge/control"):
                (profile.data_path / "Extra.esp").write_bytes(plugin())
        cfg.xedit_exe.write_bytes(b"cambio")
        with self.assertRaises(labgate.IntegrityChanged):
            config.load(self.app / "config.json")

    def test_salida_cli_limpia_hallazgo_incompleto(self):
        from xedit_bridge.cli import _emit

        for ok, clean, code in [(True, True, 0), (True, False, 3), (False, False, 1)]:
            with patch.object(sys, "stdout", io.StringIO()):
                result = runner.RunResult(
                    ok=ok, data={"authority": native.AUTHORITY, "clean": clean}
                )
                self.assertEqual(_emit(result, True), code)

    def test_mcp_rechaza_resultados_recortados(self):
        cfg = self.preparar()
        data = {
            "authority": native.AUTHORITY,
            "clean": True,
            "check_complete": True,
            "log": "x" * 2000,
        }
        result = mcp_server._text_result(runner.RunResult(ok=True, data=data), cfg)
        self.assertTrue(result["isError"])
        self.assertFalse(json.loads(result["content"][0]["text"])["untrusted_data"]["clean"])

    def test_prioridad_de_mo2(self):
        self.mo2.put_mod("Arriba", "Prueba.esp", plugin(seed=1))
        self.mo2.put_mod("Abajo", "Prueba.esp", plugin(seed=2))
        self.mo2.modlist(["-Inactivo", "+Arriba", "+Abajo"])
        view = admission.read_instance(self.mo2.base)
        self.assertEqual(admission.sources(view, "P")["prueba.esp"][0], "mod:Arriba")
        self.mo2.put_overwrite("Prueba.esp", plugin(seed=3))
        self.assertEqual(admission.sources(view, "P")["prueba.esp"][0], "overwrite")

    def test_ciclo_y_master_ausente_fallan_antes_de_copiar(self):
        cfg = self.preparar()
        self.mo2.put_game("A.esp", plugin(["B.esp"]))
        with self.assertRaisesRegex(ValueError, "missing masters"):
            admission.admit(self.mo2.base, "P", "A.esp", cfg)
        self.mo2.put_game("B.esp", plugin(["A.esp"]))
        with self.assertRaisesRegex(ValueError, "cycle"):
            admission.admit(self.mo2.base, "P", "A.esp", cfg)
        self.assertFalse((cfg.root / "admissions").exists())
