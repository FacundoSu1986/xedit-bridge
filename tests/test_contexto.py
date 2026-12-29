"""Regresiones de procedencia de capturas, versiones e identidad de registros."""

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Mo2Fixture, plugin
from tests.simulador.ejecutar import host
from tests.simulador.modelo import Motor
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import mundo
from xedit_bridge import admission, fsx, labgate, locks, maintenance, ops, publication
from xedit_bridge.config import Config


class Procedencia(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.cfg = Config(self.root / "root", {})
        self.cfg.root.mkdir()
        self.enterContext(patch.object(locks.ProcessMutex, "acquire", return_value=True))
        self.enterContext(patch.object(labgate, "check_product"))
        self.enterContext(patch.object(labgate, "check_admitted"))

    def test_perfiles_identicos_se_recapturan_desde_el_elegido(self):
        mo2 = Mo2Fixture(self.root)
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"]))
        mo2.put_game("Nuevo.esp", plugin(["Skyrim.esm"]))
        a = mo2.base / "profiles" / "P"
        b = a.with_name("B")
        (a / "plugins.txt").write_text("*Mod.esp\n", encoding="utf-8")
        shutil.copytree(a, b)

        def capturar(nombre):
            return admission.admit_snapshot(mo2.base, nombre, self.cfg, language="english")[
                "snapshot_id"
            ]

        primero = capturar("P")
        segundo = capturar("B")
        with self.subTest("una captura por origen"):
            self.assertNotEqual(primero, segundo)
        with self.subTest("procedencia inmutable"):
            self.assertEqual(admission.snapshot_info(self.cfg, primero)["profile"], "P")
            self.assertEqual(admission.snapshot_info(self.cfg, segundo)["profile"], "B")
        with self.subTest("el mismo origen se reutiliza"):
            self.assertEqual(capturar("B"), segundo)

        (b / "plugins.txt").write_text("*Mod.esp\n*Nuevo.esp\n", encoding="utf-8")
        resultado = ops.Ops(self.cfg).refresh_snapshot()
        self.assertTrue(resultado.ok, resultado.errors)
        self.assertIn("Nuevo.esp", resultado.data["load_order"])
        self.assertEqual(admission.snapshot_info(self.cfg)["profile"], "B")

    def test_revocar_al_admitir_no_activa_otra_captura(self):
        mo2 = Mo2Fixture(self.root)
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"]))
        (mo2.base / "profiles" / "P" / "plugins.txt").write_text("*Mod.esp\n", encoding="utf-8")
        sid = admission.admit_snapshot(mo2.base, "P", self.cfg)["snapshot_id"]
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"], seed=45))
        publication.allow_refresh(self.cfg, True, prune=True)
        permiso = publication.refresh_grant(self.cfg)
        leer = admission.read_instance

        def cambio(origen):
            publication.allow_refresh(self.cfg, False)
            return leer(origen)

        with patch.object(admission, "read_instance", cambio):
            respuesta = ops.Ops(self.cfg).refresh_snapshot(grant=permiso)
        self.assertFalse(respuesta.ok)
        self.assertEqual(admission.snapshot_for(self.cfg).snapshot_id, sid)
        self.assertEqual(list(admission._snapshot_index(self.cfg)["snapshots"]), [sid])

    def test_recaptura_no_pisa_otra_seleccion_ni_la_poda(self):
        mo2 = Mo2Fixture(self.root)
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"]))
        a = mo2.base / "profiles" / "P"
        (a / "plugins.txt").write_text("*Mod.esp\n", encoding="utf-8")
        shutil.copytree(a, a.with_name("B"))
        admission.admit_snapshot(mo2.base, "P", self.cfg)
        leer = admission.read_instance

        def cambio(origen):
            with patch.object(admission, "read_instance", leer):
                admission.admit_snapshot(mo2.base, "B", self.cfg)
            return leer(origen)

        with patch.object(admission, "read_instance", cambio):
            resultado = ops.Ops(self.cfg).refresh_snapshot(keep=1)
        self.assertFalse(resultado.ok)
        self.assertEqual(admission.snapshot_info(self.cfg)["profile"], "B")
        self.assertEqual(len(admission._snapshot_index(self.cfg)["snapshots"]), 2)

    def test_revocar_entre_recaptura_y_poda_conserva_el_historial(self):
        mo2 = Mo2Fixture(self.root)
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"]))
        (mo2.base / "profiles" / "P" / "plugins.txt").write_text("*Mod.esp\n", encoding="utf-8")
        sid = admission.admit_snapshot(mo2.base, "P", self.cfg)["snapshot_id"]
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"], seed=11))
        publication.allow_refresh(self.cfg, True, prune=True)
        permiso = publication.refresh_grant(self.cfg)
        limpiar = maintenance.prune_snapshots

        def revocar(*args, **kwargs):
            publication.allow_refresh(self.cfg, False)
            return limpiar(*args, **kwargs)

        with patch.object(maintenance, "prune_snapshots", revocar):
            resultado = ops.Ops(self.cfg).refresh_snapshot(keep=1, grant=permiso)
        self.assertTrue(resultado.ok, resultado.errors)
        self.assertTrue(resultado.data["warnings"])
        self.assertEqual(resultado.data["removed_snapshots"], [])
        self.assertNotEqual(resultado.data["snapshot_id"], sid)
        self.assertTrue(admission.snapshot_for(self.cfg, sid).data_path.is_dir())

    def test_migracion_separa_una_captura_16_con_doble_origen_sin_borrar_archivos(self):
        mo2 = Mo2Fixture(self.root)
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"]))
        (mo2.base / "profiles" / "P" / "plugins.txt").write_text("*Mod.esp\n", encoding="utf-8")
        sid = admission.admit_snapshot(mo2.base, "P", self.cfg, language="english")["snapshot_id"]
        copia = admission.snapshot_for(self.cfg, sid)
        archivo = self.cfg.root / "snapshots.json"
        indice = fsx.read(archivo)
        indice["snapshots"][sid]["profile"] = "B"
        fsx.replace(archivo, indice)
        with self.assertRaises(labgate.IntegrityChanged):
            admission.recapture(self.cfg)
        config = self.root / "config.json"
        fsx.write(config, {"previa": True})
        with patch("xedit_bridge.config._read_settings", return_value=self.cfg):
            resultado = maintenance.refresh(config)
        self.assertTrue(resultado["updated"])
        self.assertEqual(resultado["recapture_required"], sid)
        self.assertIsNone(self.cfg.status()["last_snapshot"])
        self.assertTrue((copia.data_path / "Mod.esp").is_file())
        self.assertFalse(ops.Ops(self.cfg).refresh_snapshot().ok)
        nuevo = admission.admit_snapshot(mo2.base, "P", self.cfg, language="english")
        self.assertNotEqual(sid, nuevo["snapshot_id"])

    def test_el_ajuste_de_migracion_no_acepta_un_manifiesto_con_huella_alterada(self):
        mo2 = Mo2Fixture(self.root)
        mo2.put_game("Mod.esp", plugin(["Skyrim.esm"]))
        (mo2.base / "profiles" / "P" / "plugins.txt").write_text("*Mod.esp\n", encoding="utf-8")
        sid = admission.admit_snapshot(mo2.base, "P", self.cfg, language="english")["snapshot_id"]
        config = self.root / "config.json"
        fsx.write(config, {"previa": True})
        fsx.replace(self.cfg.root / "snapshots" / sid / "manifest.json", {"otra": "captura"})
        with (
            patch("xedit_bridge.config._read_settings", return_value=self.cfg),
            self.assertRaises(labgate.IntegrityChanged),
        ):
            maintenance.refresh(config)
        self.assertEqual(fsx.read(config), {"previa": True})

    def test_cambiar_de_instancia_con_el_mismo_perfil_cambia_el_origen(self):
        for carpeta in ("uno", "dos"):
            mo2 = Mo2Fixture(self.root / carpeta)
            mo2.put_game("Mod.esp", plugin(["Skyrim.esm"]))
            (mo2.base / "profiles" / "P" / "plugins.txt").write_text("*Mod.esp\n", encoding="utf-8")
            admission.admit_snapshot(mo2.base, "P", self.cfg, language="english")
            self.assertEqual(Path(admission.snapshot_info(self.cfg)["instance"]), mo2.base)


@unittest.skipUnless(host(), "Requiere el intérprete compilado (ver tests/simulador)")
class Identidad(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = Config(Path(tmp.name).resolve() / "root", {})
        cfg.root.mkdir()
        modelo = mundo()
        # Un segundo ligero hace visible la diferencia entre FE001801 y el ID local 000801.
        otro = modelo.archivo("OtroLigero.esp", ["Skyrim.esm"], ligero=True)
        otro.nuevo("MISC", 0x801).agregar("EDID").v = "OtroLingote"
        self.enterContext(simulado(cfg, perfil(cfg, modelo)))
        self.api = ops.Ops(cfg)

    def test_lecturas_individuales_rechazan_otro_orden_sin_entregar_un_ganador(self):
        normal = Motor.f_filebyindex

        def invertido(motor, i):
            return normal(motor, len(motor.m.archivos) - i - 1)

        with patch.object(Motor, "f_filebyindex", invertido):
            for operacion, argumentos in (
                ("query", ("WEAP",)),
                ("resolve", ("IronSword",)),
                ("record", ("IronSword",)),
                ("conflict", ("IronSword",)),
                ("plugins", ()),
                ("element", ("IronSword", "FULL")),
                ("contents", ("Armas.esp",)),
                ("references", ("IronSword",)),
            ):
                with self.subTest(operacion=operacion):
                    r = getattr(self.api, operacion)(*argumentos)
                    self.assertFalse(r.ok)
                    self.assertIs(r.data["order_matches"], False)
                    self.assertNotIn("Armas.esp", str(r.data))
            diagnostico = self.api.snapshot()
            self.assertTrue(diagnostico.ok)
            self.assertFalse(diagnostico.data["order_matches"])

    def test_el_diagnostico_no_ignora_otros_ejecutables_ni_modulos_duplicados(self):
        prof = self.api._profile()
        for modulos, ok in [
            (["SkyrimSE.exe"], True),
            (["Otro.exe"], False),
            (["SkyrimSE.exe", "SkyrimSE.exe"], False),
        ]:
            with self.subTest(modulos=modulos):
                resultado = ops.RunResult(
                    True, data={"load_order": [{"name": n} for n in [*modulos, *prof.plugins]]}
                )
                with patch.object(self.api.bridge, "run", return_value=resultado):
                    self.assertIs(self.api.snapshot().data["order_matches"], ok)

    def test_editor_id_con_version_explicita_no_cae_en_un_master(self):
        esperado = self.api.record("IronSword", plugin="Armas.esp")
        self.assertTrue(esperado.ok, esperado.errors)
        self.assertEqual(esperado.data["record"][0]["file"], "Armas.esp")
        self.assertFalse(self.api.record("IronSword", plugin="Ligero.esp").ok)

    def test_query_distingue_la_clave_estable_de_la_version_que_gana(self):
        resultado = self.api.query("WEAP", edid_contains="IronSword")
        self.assertTrue(resultado.ok, resultado.errors)
        (fila,) = resultado.data["records"]
        self.assertEqual(fila["file"], "Armas.esp")
        self.assertEqual(fila.get("record_key"), "Skyrim.esm:012EB7")
        lectura = self.api.record(fila["record_key"], plugin=fila["file"])
        self.assertTrue(lectura.ok, lectura.errors)
        self.assertEqual(lectura.data["record"][0]["edid"], "IronSword")

    def test_query_de_ligeros_excluye_el_indice_del_formid_local(self):
        resultado = self.api.query("MISC", edid_contains="OtroLingote")
        self.assertTrue(resultado.ok, resultado.errors)
        (fila,) = resultado.data["records"]
        self.assertEqual(fila["formid"], "FE001801")
        self.assertEqual(fila.get("record_key"), "OtroLigero.esp:000801")
        lectura = self.api.record(fila["record_key"])
        self.assertTrue(lectura.ok, lectura.errors)
        self.assertEqual(lectura.data["record"][0]["edid"], "OtroLingote")
