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
from xedit_bridge import admission, cli, config, labgate, locks, ops, runner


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

    def capturar(self, seed):
        self.mo.put_game("Prueba.esp", plugin(seed=seed))
        return admission.admit_snapshot(self.mo.base, "P", self.cfg)["snapshot_id"]

    def orden_mo2(self):
        (self.mo.base / "profiles" / "P" / "plugins.txt").write_text(
            "*Prueba.esp\r\n", encoding="utf-8"
        )

    def test_limpiar_snapshots_conserva_el_ultimo_y_la_vista_previa_no_borra(self):
        self.orden_mo2()
        viejos = [self.capturar(seed) for seed in (11, 12)]
        ultimo = self.capturar(13)
        carpeta = self.cfg.root / "snapshots"
        vista = self.consola("clean", "--old-snapshots")
        self.assertEqual(len(vista["candidates"]), 2)
        self.assertTrue(all((carpeta / v).is_dir() for v in viejos))
        self.consola("clean", "--old-snapshots", "--apply")
        self.assertEqual([f.name for f in carpeta.iterdir()], [ultimo])
        self.assertEqual(admission.snapshot_for(self.cfg).snapshot_id, ultimo)
        with self.assertRaises(ValueError):
            admission.snapshot_for(self.cfg, viejos[0])

    def test_no_retirar_del_indice_un_snapshot_en_uso_o_con_archivos_ajenos(self):
        self.orden_mo2()
        ocupado, ajeno, ultimo = [self.capturar(seed) for seed in (31, 32, 33)]
        perfil = admission.snapshot_for(self.cfg, ocupado)
        extra = admission.snapshot_for(self.cfg, ajeno).data_path / "usuario.txt"
        extra.write_text("conservar", encoding="utf-8")
        inicio, fin = threading.Event(), threading.Event()

        def lector():
            with locks.ProcessMutex(locks.name_for(perfil.data_path)):
                inicio.set()
                fin.wait(15)

        hilo = threading.Thread(target=lector)
        hilo.start()
        try:
            self.assertTrue(inicio.wait(5))
            respuesta = self.consola("clean", "--old-snapshots", "--apply")
            self.assertEqual(len(respuesta["skipped"]), 2)
            self.assertEqual(admission.snapshot_for(self.cfg, ocupado), perfil)
            self.assertEqual(admission.snapshot_for(self.cfg, ajeno).data_path, extra.parent)
            self.assertEqual(admission.snapshot_for(self.cfg).snapshot_id, ultimo)
        finally:
            fin.set()
            hilo.join(5)
        self.consola("clean", "--old-snapshots", "--apply")
        self.assertFalse(perfil.data_path.is_dir())
        self.assertTrue(extra.is_file())
        self.assertIn(ajeno, admission._snapshot_index(self.cfg)["snapshots"])

    def test_una_migracion_sin_captura_activa_no_autoriza_borrar_todas(self):
        self.orden_mo2()
        viejas = [self.capturar(seed) for seed in (14, 15)]
        indice = admission._snapshot_index(self.cfg)
        indice["last"] = None
        (self.cfg.root / "snapshots.json").write_text(json.dumps(indice), encoding="utf-8")
        self.consola("clean", "--old-snapshots", "--apply", esperado=1)
        for sid in viejas:
            self.assertTrue(admission.snapshot_for(self.cfg, sid).data_path.is_dir())

    def test_actualizar_el_snapshot_repite_el_origen_y_retira_los_viejos(self):
        self.orden_mo2()
        primero = self.capturar(21)
        self.assertEqual(ops.Ops(self.cfg).refresh_snapshot().data["snapshot_id"], primero)
        self.capturar(22)
        self.mo.put_game("Prueba.esp", plugin(seed=23))
        resultado = ops.Ops(self.cfg).refresh_snapshot()
        self.assertTrue(resultado.ok, resultado.errors)
        self.assertEqual(resultado.data["removed_snapshots"], [primero])
        actual = admission.snapshot_for(self.cfg)
        self.assertEqual((actual.data_path / "Prueba.esp").read_bytes(), plugin(seed=23))
        labgate.check_admitted(self.cfg, actual)

    def test_snapshot_con_textos_se_verifica_y_se_puede_borrar(self):
        self.orden_mo2()
        self.mo.put_game("Skyrim.esm", plugin(flags=0x81))
        textos = self.mo.game / "Data" / "Strings"
        textos.mkdir()
        (textos / "Skyrim_English.STRINGS").write_bytes(b"texto")
        primero = self.capturar(31)
        perfil = admission.snapshot_for(self.cfg)
        self.assertEqual(list(perfil.strings), ["skyrim_english.strings"])
        labgate.check_admitted(self.cfg, perfil)
        # Un cambio solo en los textos también exige una copia nueva.
        (textos / "Skyrim_English.STRINGS").write_bytes(b"otro")
        self.assertNotEqual(self.capturar(31), primero)
        self.consola("clean", "--old-snapshots", "--apply")
        self.assertFalse((self.cfg.root / "snapshots" / primero).exists())

    def test_una_sesion_sobre_un_snapshot_se_limpia_con_su_propio_mutex(self):
        self.orden_mo2()
        self.capturar(41)
        perfil = admission.snapshot_for(self.cfg)
        sesion = runner.Bridge(self.cfg)._prepare(perfil)
        self.consola("clean", "--keep-last", "0", "--apply")
        self.assertFalse(sesion.exists())
        self.assertTrue(perfil.data_path.is_dir())

    def test_respetar_la_copia_entre_la_creacion_y_la_verificacion_del_esp(self):
        parche = self.cfg.work_dir / "patches" / "0123456789abcdef"
        data = parche / "Data"
        data.mkdir(parents=True)
        (data / "Prueba.esp").write_bytes(plugin())
        listo = threading.Event()
        terminar = threading.Event()

        def crear():
            with locks.exclusive(parche):
                listo.set()
                terminar.wait(30)

        hilo = threading.Thread(target=crear)
        hilo.start()
        try:
            self.assertTrue(listo.wait(10))
            informe = self.consola("clean", "--apply")
            self.assertIn(
                parche.relative_to(self.cfg.root).as_posix(),
                [p["path"] for p in informe["skipped"]],
            )
            self.assertEqual((data / "Prueba.esp").read_bytes(), plugin())
        finally:
            terminar.set()
            hilo.join(5)
        self.consola("clean", "--apply")
        self.assertFalse(data.exists())

    def test_retira_la_copia_de_trabajo_de_una_exportacion_interrumpida(self):
        resto = self.cfg.work_dir / "patches" / "0123456789abcdef" / "Data"
        resto.mkdir(parents=True)
        (resto / "Prueba.esp").write_bytes(plugin())
        (resto / "Prueba.esp").chmod(0o444)
        (resto.parent / "report.json").write_text("{}", encoding="utf-8")
        self.consola("clean", "--apply")
        self.assertFalse(resto.exists())
        self.assertTrue((resto.parent / "report.json").is_file())

    def test_una_copia_vigente_alterada_impide_purgar_las_anteriores(self):
        (self.actual.data_path / "inesperado").write_bytes(b"cambio")
        self.consola("clean", "--unused-admissions", "--apply", esperado=1)
        self.assertTrue(self.original.is_dir())
