"""Mantenimiento local con una instalación sintética y sin ejecutar SSEEdit."""

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Mo2Fixture, plugin
from xedit_bridge import admission, cli, config, labgate, locks, runner


@unittest.skipUnless(sys.platform == "win32", "Requiere mutex y atributos de Windows")
class Mantenimiento(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        raiz = Path(tmp.name)
        motor = raiz / "SSEEdit.exe"
        motor.write_bytes(b"simulado")
        self.enterContext(patch.object(labgate, "check_platform"))
        self.enterContext(patch.object(labgate, "ENGINE_SHA", labgate.sha(motor)))
        self.config = config.setup(motor, raiz / "app")
        self.cfg = config.load(self.config)
        self.mo = Mo2Fixture(raiz)
        self.mo.put_game("Prueba.esp", plugin())
        self.admitir()
        self.perfil = admission.profile_for(self.cfg)
        self.original = self.perfil.data_path.parent
        self.sesion = runner.Bridge(self.cfg)._prepare(self.perfil)
        (self.sesion / "run.log").write_text("evidencia", encoding="utf8")
        self.mo.put_game("Prueba.esp", plugin(seed=7))
        self.admitir()
        self.actual = admission.profile_for(self.cfg)

    def admitir(self):
        admission.admit(self.mo.base, "P", "Prueba.esp", self.cfg)

    def consola(self, *args, esperado=0):
        salida = io.StringIO()
        with patch.object(sys, "stdout", salida):
            codigo = cli.main(["--config", str(self.config), "--json", *args])
        self.assertEqual(codigo, esperado, salida.getvalue())
        return json.loads(salida.getvalue())

    def test_simulacion_y_aplicacion_respetan_el_indice_y_la_retencion(self):
        reciente = runner.Bridge(self.cfg)._prepare(self.actual)
        os.utime(self.sesion, (100, 100))
        vista = self.consola("clean", "--keep-last", "1", "--unused-admissions")
        self.assertEqual(len(vista["candidates"]), 2)
        self.assertTrue(vista["dry_run"])
        self.assertTrue(self.original.exists())
        self.assertTrue(self.sesion.exists())
        self.consola("clean", "--keep-last", "1", "--apply")
        self.assertFalse(self.sesion.exists())
        self.assertTrue(self.original.exists())
        self.consola("clean", "--keep-last", "1", "--unused-admissions", "--apply")
        self.assertFalse(self.original.exists())
        self.assertTrue(reciente.is_dir())
        labgate.check_admitted(self.cfg, self.actual)
        self.assertEqual(admission.profile_for(self.cfg), self.actual)
        self.assertEqual((self.mo.game / "Data/Prueba.esp").read_bytes(), plugin(seed=7))

    def test_una_consulta_activa_protege_copia_y_sesion(self):
        listo = threading.Event()
        parar = threading.Event()

        def ocupar():
            with locks.ProcessMutex(locks.name_for(self.perfil.data_path)):
                listo.set()
                parar.wait(15)

        hilo = threading.Thread(target=ocupar)
        hilo.start()
        try:
            self.assertTrue(listo.wait(5))
            resultado = self.consola("clean", "--keep-last", "0", "--unused-admissions", "--apply")
            self.assertTrue(resultado["skipped"])
            self.assertTrue(self.original.exists())
            self.assertTrue(self.sesion.exists())
        finally:
            parar.set()
            hilo.join(5)

    def test_no_borra_ajenos_ni_enlaces_ni_copias_con_indice_danado(self):
        extra = self.original / "ajeno"
        extra.write_text("usuario", encoding="utf8")
        vinculo = self.sesion / "cmd.txt"
        os.link(extra, vinculo)
        self.consola("clean", "--keep-last", "0", "--unused-admissions", "--apply")
        self.assertTrue(vinculo.exists())
        self.assertEqual(extra.read_text(encoding="utf8"), "usuario")
        indice = self.cfg.root / "admissions.json"
        indice.write_text("{}", encoding="utf8")
        self.consola("clean", "--keep-last", "0", "--unused-admissions", "--apply", esperado=1)
        self.assertTrue(self.actual.data_path.exists())

    def test_actualizar_exige_verificar_el_motor_y_todas_las_copias(self):
        vieja = labgate.read(self.config)
        vieja["product_identity"]["bridge.py"] = "f" * 64
        self.config.write_text(json.dumps(vieja), encoding="utf8")
        with self.assertRaises(labgate.IntegrityChanged):
            config.load(self.config)
        with patch.object(
            labgate, "check_admitted", side_effect=labgate.IntegrityChanged("cambio")
        ):
            self.consola("setup", "--refresh", esperado=1)
        self.assertEqual(labgate.read(self.config), vieja)
        self.consola("setup", "--refresh")
        self.assertEqual(config.load(self.config).identity, labgate.product_identity())
        self.assertEqual(admission.profile_for(self.cfg), self.actual)
        labgate.check_admitted(self.cfg, self.actual)

    def test_el_prefijo_de_ruta_extensa_comparte_exclusion(self):
        for ruta in (self.cfg.root, self.actual.data_path):
            otra = Path("\\\\?\\" + str(ruta))
            self.assertTrue(otra.samefile(ruta))
            self.assertEqual(locks.name_for(otra), locks.name_for(ruta))

    def test_borrado_interrumpido_preserva_marcadores_e_indica_fallo(self):
        borrar = Path.unlink

        def interrumpir(ruta, *args, **kwargs):
            if ruta.name in ("run.log", "Update.esm"):
                raise PermissionError("ocupado")
            borrar(ruta, *args, **kwargs)

        orden = ("clean", "--keep-last", "0", "--apply", "--unused-admissions")
        with patch.object(Path, "unlink", interrumpir):
            respuesta = self.consola(*orden, esperado=1)
        self.assertFalse(respuesta["ok"])
        self.assertEqual(len(respuesta["errors"]), 2)
        self.assertTrue((self.original / "manifest.json").is_file())
        self.assertTrue((self.sesion / "owner.json").is_file())
        self.consola(*orden)
        self.assertFalse(self.original.exists())
        self.assertFalse(self.sesion.exists())
        labgate.check_admitted(self.cfg, self.actual)

    def test_clean_exige_apply_completo_y_omite_sesiones_sin_propietario(self):
        antigua = self.sesion.with_name("0123456789abcdef")
        antigua.mkdir()
        (antigua / "run.log").write_bytes(b"v1.1.0")
        with patch.object(sys, "stderr", io.StringIO()), self.assertRaises(SystemExit) as ayuda:
            cli.main(["--config", str(self.config), "clean", "--keep-last", "0", "--a"])
        self.assertEqual(ayuda.exception.code, 2)
        respuesta = self.consola("clean", "--keep-last", "0", "--apply")
        self.assertTrue(respuesta["skipped"])
        self.assertTrue((antigua / "run.log").is_file())

    def test_una_copia_vigente_alterada_impide_purgar_las_anteriores(self):
        (self.actual.data_path / "inesperado").write_bytes(b"cambio")
        self.consola("clean", "--unused-admissions", "--apply", esperado=1)
        self.assertTrue(self.original.is_dir())
