"""Proceso hijo real de Windows en una sesión de prueba, sin arrancar SSEEdit."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import plugin
from xedit_bridge import config, labgate, pascal, runner

# Este proceso solo observa el entorno y escribe el informe de la prueba.
# No interpreta Pascal. El intérprete JVCL se comprueba en otra suite.
HIJO = r"""
import json, os, sys, time
from pathlib import Path
mode = sys.argv[1]
options = dict(a.split(":",1) for a in sys.argv[2:] if ":" in a)
script = Path(options["-script"])
session = script.parents[1]
log = Path(options["-R"])
log.write_text("Proceso iniciado", encoding="ascii")
result = {
    "ok":True, "done":True, "run_id": session.name, "pid":os.getpid(),
    "cwd":str(Path.cwd()), "args":sys.argv[2:],
    "env":{k:os.environ[k] for k in ("TEMP","TMP","USERPROFILE","APPDATA","LOCALAPPDATA")},
    "plugins":Path(options["-P"]).read_text(encoding="utf-8-sig"),
    "ini":Path(options["-I"]).read_text(encoding="utf-8"),
    "own_script":session.name in script.read_text(encoding="ascii"),
}
with (session/"result.json").open("wb") as f:
    raw = json.dumps(result).encode("ascii")
    f.write(raw[:12])
    f.flush()
    if mode == "sentinel":
        time.sleep(0.2)
    f.write(raw[12:])
if mode == "sentinel":
    time.sleep(30)
"""


@unittest.skipUnless(sys.platform == "win32", "Requiere procesos y trabajos Win32")
class ProcesoLocal(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "Prueba con ñ"
        self.cfg = config.Config(root, {})
        self.cfg.xedit_exe.parent.mkdir(parents=True)
        self.bridge = runner.Bridge(self.cfg)
        data = root / "admissions" / ("1" * 16) / "Data"
        data.mkdir(parents=True)
        mod = data / "Dragón de prueba.esp"
        mod.write_bytes(plugin())
        os.chmod(mod, stat.S_IREAD)
        self.prof = config.Profile(
            mod.name, data, [mod.name], {mod.name: labgate.capture(mod)}, language="spanish"
        )
        self.enterContext(patch.object(labgate, "check_product"))
        self.enterContext(patch.object(runner.dialog_policy, "watch"))
        self.enterContext(patch.object(runner.win32gui, "request_main_close", return_value=False))

    def ejecutar(self, modo):
        lanzar = self.bridge._launch
        procesos = []

        def iniciar(cmd, notas):
            self.assertEqual(Path(cmd[0]), self.cfg.xedit_exe)
            proc, job = lanzar(
                [sys.executable, "-I", "-S", "-B", "-c", HIJO, modo, *cmd[1:]], notas
            )
            procesos.append(proc)
            return proc, job

        with patch.object(self.bridge, "_launch", side_effect=iniciar):
            salida = self.bridge.run(
                pascal.body_selftest(),
                self.prof,
                timeout=15,
                kill_after_sentinel=modo == "sentinel",
            )
        self.assertTrue(salida.ok, salida.errors)
        self.assertEqual(len(procesos), 1)
        self.assertIsNotNone(procesos[0].poll())
        self.assertEqual(procesos[0].pid, salida.data["pid"])
        self.assertTrue(salida.data["own_script"])
        self.assertTrue(salida.data["shutdown"]["native_log_present"])
        self.assertEqual(
            (salida.session / "integrity/before.json").read_bytes(),
            (salida.session / "integrity/after.json").read_bytes(),
        )
        return salida

    def test_lectura_en_directorios_privados_tras_la_asignacion_del_job(self):
        resultado = self.ejecutar("lectura")
        self.assertEqual(resultado.returncode, 0)
        self.assertFalse(resultado.data["shutdown"]["forced"])
        self.assertEqual(resultado.data["env"], self.cfg.environment())
        self.assertEqual(Path(resultado.data["cwd"]), self.cfg.xedit_exe.parent)
        self.assertEqual(resultado.data["plugins"], "*Dragón de prueba.esp\n")
        self.assertIn("sLanguage=SPANISH", resultado.data["ini"])
        self.assertIn(f"-D:{self.prof.data_path}", resultado.data["args"])
        self.assertIn("-TrackAllEditorID", resultado.data["args"])

    def test_salida_en_dos_partes_no_se_interrumpe_hasta_la_sentinela_completa(self):
        resultado = self.ejecutar("sentinel")
        self.assertTrue(resultado.data["shutdown"]["forced"])
        self.assertTrue(resultado.data["done"])

    def test_cerrar_el_job_termina_el_proceso_de_prueba(self):
        proc, job = self.bridge._launch(
            [sys.executable, "-I", "-S", "-B", "-c", "import time; time.sleep(30)"], []
        )
        try:
            self.assertIsNone(proc.poll())
            job.close()
            self.assertIsNotNone(proc.wait(timeout=5))
            self.assertIsNone(job.close())
        finally:
            if proc.poll() is None:
                runner._kill(proc)
            job.close()
