"""Fase 4: exportación del parche aprobado a un ESP validado (CLI local)."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import plugin
from xedit_bridge import config, labgate, pascal, proposal, runner
from xedit_bridge import patch as patch_mod
from xedit_bridge.cli import build_parser
from xedit_bridge.config import Profile
from xedit_bridge.runner import RunResult

DAMAGE = "DATA - Game Data\\Damage"
ORDER = ["Skyrim.esm", "Update.esm"]
FAKE_ESP = plugin(["Skyrim.esm"])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cfg = config.Config(self.root / "root", {})

    def conflict(self, load_order=None, damage_winner="22"):
        return {
            "sig": "WEAP",
            "formid": "04A38F",
            "edid": "IronSword",
            "master_file": "Skyrim.esm",
            "snapshot_id": "snap1",
            "load_order": list(load_order or ORDER),
            "versions": [
                {"file": "Skyrim.esm", DAMAGE: "11", "is_winner": False},
                {"file": "Update.esm", DAMAGE: damage_winner, "is_winner": True},
            ],
        }

    def make_proposal(self, value="11", load_order=None, approve=True):
        prop = proposal.build(
            "Skyrim.esm:04A38F",
            self.conflict(load_order=load_order),
            [{"path": DAMAGE, "value": value}],
        )
        if approve:
            prop = proposal.approve(self.cfg, prop)
        else:
            proposal.save(self.cfg, prop)
        return prop

    def fake_snapshot(self, load_order=None):
        order = list(load_order or ORDER)
        data = self.cfg.root / "snapshots" / "snap1" / "Data"
        data.mkdir(parents=True, exist_ok=True)
        for name in order:
            target = data / name
            if not target.exists():
                target.write_bytes(f"contenido de {name}".encode("ascii"))
        entries = {name: labgate.capture(data / name) for name in order}
        return Profile(
            order[-1],
            data,
            order,
            entries,
            snapshot_id="snap1",
            load_order=order,
            masters={},
        )

    @staticmethod
    def verify_data(
        patch_name, winner_file="Update.esm", extra_patch_node=None, patch_wins=True, record_count=1
    ):
        decision = {"p": f"WEAP \\ [04A38F] IronSword \\ {DAMAGE}", "n": "Damage", "v": "11"}
        base_patch = [
            {
                "p": f"{patch_name} \\ WEAP \\ [04A38F] IronSword",
                "n": "[04A38F] IronSword",
                "v": "",
            },
            decision,
            {
                "p": f"{patch_name} \\ WEAP \\ [04A38F] IronSword \\ FULL \\ Name",
                "n": "Name",
                "v": "Iron Sword",
            },
            {
                "p": (
                    f"{patch_name} \\ WEAP \\ [04A38F] IronSword \\ Record Header"
                    " \\ Version Control Info 1"
                ),
                "n": "Version Control Info 1",
                "v": "AA",
            },
        ]
        if extra_patch_node:
            base_patch.append(extra_patch_node)
        orig = [
            {
                "p": f"{winner_file} \\ WEAP \\ [04A38F] IronSword",
                "n": "[04A38F] IronSword",
                "v": "",
            },
            {
                "p": f"{winner_file} \\ WEAP \\ [04A38F] IronSword \\ {DAMAGE}",
                "n": "Damage",
                "v": "22",
            },
            {
                "p": f"{winner_file} \\ WEAP \\ [04A38F] IronSword \\ FULL \\ Name",
                "n": "Name",
                "v": "Iron Sword",
            },
            {
                "p": (
                    f"{winner_file} \\ WEAP \\ [04A38F] IronSword \\ Record Header"
                    " \\ Version Control Info 1"
                ),
                "n": "Version Control Info 1",
                "v": "BB",
            },
        ]
        return {
            "patch_wins": patch_wins,
            "patch_record_count": record_count,
            "has_base_master": True,
            "winner_file": patch_name if patch_wins else winner_file,
            "orig_file": winner_file,
            "value_check": [{DAMAGE: "11"}],
            "patch_masters": [{"name": "Skyrim.esm"}],
            "patch_tree": base_patch,
            "orig_tree": orig,
            "patch_nodes": len(base_patch),
            "orig_nodes": len(orig),
        }

    @staticmethod
    def native_data(clean=True, complete=True, integrity="PASS"):
        return RunResult(
            ok=clean and complete,
            data={
                "authority": "sseedit 4.1.5q/-CheckForErrors",
                "clean": clean,
                "check_complete": complete,
                "prospective_integrity": integrity,
                "records": {"patch": 1},
            },
            duration=2.0,
            session=Path("work/runs/nativa"),
        )

    def run_export(
        self,
        prop,
        output=None,
        name=None,
        verify=None,
        native=None,
        order=None,
        fail_create=False,
    ):
        """Run patch.export with every engine touch mocked out."""
        patch_name = name or f"XBProposal_{prop['proposal_id'][:8]}.esp"
        verify = verify if verify is not None else self.verify_data(patch_name)
        native = native if native is not None else self.native_data()
        prof = self.fake_snapshot(order)
        calls = []

        def fake_run(body, profile, timeout=None, *, gate=None, kill_after_sentinel=False):
            calls.append(
                {"body": body, "kill": kill_after_sentinel, "gate": gate, "profile": profile}
            )
            # El gate REAL entra aquí: valida que el perfil que export construyó
            # apunte al staging con las capturas de staging (regresión del bug
            # de data_path apuntando al snapshot).
            if gate is not None:
                # Secuencia propia de la instancia: un reintento (segundo
                # export en el mismo test) no puede reusar la sesión del gate.
                self._sim_seq = getattr(self, "_sim_seq", 0) + 1
                sim_session = self.cfg.work_dir / "runs" / f"sim-{self._sim_seq}"
                with gate(self.cfg, profile, sim_session) as tx:
                    tx.poll()
            if kill_after_sentinel:
                if fail_create:
                    return RunResult(
                        ok=False,
                        error="forced shutdown; audit incomplete",
                        duration=0.1,
                        session=Path("work/runs/crea"),
                    )
                # La ruta de escritura vive en el cuerpo del script generado.
                match = re.search(r"TFileStream\.Create\('([^']+)', fmCreate\)", body)
                assert match, "body de creación sin TFileStream.Create"
                out = Path(match.group(1))
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(FAKE_ESP)
                return RunResult(
                    ok=True,
                    data={"patch_name": patch_name},
                    duration=0.1,
                    session=Path("work/runs/crea"),
                )
            return RunResult(ok=True, data=verify, duration=0.1, session=Path("work/runs/verifica"))

        with (
            patch("xedit_bridge.labgate.check_product"),
            patch("xedit_bridge.labgate.check_admitted"),
            patch("xedit_bridge.admission.snapshot_for", return_value=prof),
            patch.object(runner.Bridge, "run", side_effect=fake_run),
            patch("xedit_bridge.native.check", return_value=native),
        ):
            report = patch_mod.export(
                self.cfg,
                output or (self.root / "salida"),
                proposal_id=prop["proposal_id"],
                name=name,
                timeout=30,
            )
        return report, calls, patch_name

    def assert_inputs_failure(self, report, fragment):
        self.assertFalse(report["ok"])
        self.assertFalse(report["stages"]["inputs"]["ok"])
        self.assertIn(fragment, " ".join(report["errors"]))


class Preflight(Base):
    def test_requiere_aprobacion(self):
        prop = self.make_proposal(approve=False)
        report, _, _ = self.run_export(prop)
        self.assert_inputs_failure(report, "not approved")

    def test_rechaza_propuesta_alterada(self):
        prop = self.make_proposal()
        path = self.cfg.root / "proposals" / f"{prop['proposal_id']}.json"
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored["decisions"][0]["chosen_value"] = "99"
        path.write_text(json.dumps(stored), encoding="utf-8")
        report, _, _ = self.run_export(prop)
        self.assert_inputs_failure(report, "hash no longer matches")

    def test_rechaza_parche_vacio(self):
        prop = self.make_proposal(value="22")  # igual que el ganador: sin cambios
        report, _, _ = self.run_export(prop)
        self.assert_inputs_failure(report, "empty patch")

    def test_rechaza_nombre_invalido(self):
        prop = self.make_proposal()
        report, _, _ = self.run_export(prop, name="sub/dir.esp")
        self.assert_inputs_failure(report, "invalid patch name")

    def test_rechaza_colision_con_el_orden(self):
        order = ["Skyrim.esm", "MyPatch.esp"]
        prop = self.make_proposal(load_order=order)
        report, _, _ = self.run_export(prop, name="MyPatch.esp", order=order)
        self.assert_inputs_failure(report, "collides with the load order")

    def test_rechaza_si_el_orden_cambio(self):
        prop = self.make_proposal()  # propuesto con ORDER
        report, _, _ = self.run_export(prop, order=["Skyrim.esm", "Update.esm", "DLC.esm"])
        self.assert_inputs_failure(report, "load order changed")

    def test_sin_snapshots_no_exporta(self):
        prop = self.make_proposal()
        with (
            patch("xedit_bridge.labgate.check_product"),
            patch("xedit_bridge.admission.snapshot_for", side_effect=ValueError("no snapshots")),
        ):
            report = patch_mod.export(
                self.cfg, self.root / "salida", proposal_id=prop["proposal_id"]
            )
        self.assert_inputs_failure(report, "no snapshots")


class FlujoComplejo(Base):
    def test_export_exitoso_publica_el_esp(self):
        prop = self.make_proposal()
        report, calls, patch_name = self.run_export(prop)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(
            sorted(report["stages"]), ["create", "inputs", "native_check", "publish", "verify"]
        )
        for stage in report["stages"].values():
            self.assertTrue(stage["ok"], stage)
        # El segundo _stage de verify (tras las comprobaciones) no debe pisar
        # la evidencia de sesión/duración registrado al salir la sesión.
        self.assertTrue(report["stages"]["verify"].get("session"))
        self.assertIn("duration_s", report["stages"]["verify"])
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0]["kill"], "session A must be kill-after-sentinel")
        self.assertFalse(calls[1]["kill"], "session B must close normally")
        published = self.root / "salida" / patch_name
        self.assertEqual(published.read_bytes(), FAKE_ESP)
        patch_info = report["patch"]
        self.assertEqual(patch_info["name"], patch_name)
        self.assertEqual(patch_info["required_load_order"], [*ORDER, patch_name])
        self.assertEqual(patch_info["masters"], ["Skyrim.esm"])
        self.assertEqual(patch_info["bytes"], len(FAKE_ESP))
        reports = list((self.cfg.work_dir / "patches").glob("*/report.json"))
        self.assertEqual(len(reports), 1, reports)
        # La copia del orden de carga ocupa varios GB: no puede quedar en disco.
        self.assertEqual(list((self.cfg.work_dir / "patches").glob("*/Data")), [])
        # La salida puede ser un mod activo: tampoco quedan temporales a la vista.
        self.assertEqual([p.name for p in published.parent.iterdir()], [patch_name])
        # Con el parche al final del orden, la comprobación nativa conoce sus masters.
        self.assertEqual(calls[1]["profile"].masters[patch_name], ["Skyrim.esm"])

    def test_no_publica_un_nombre_sin_texto(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        data = self.verify_data(patch_name)
        for tree in ("patch_tree", "orig_tree"):
            data[tree].append(
                {
                    "p": "FULL - Name",
                    "n": "FULL - Name",
                    "v": "<Error: No strings file for lstring ID 0000ABCD>",
                }
            )
        report, _, _ = self.run_export(prop, verify=data)
        self.assertFalse(report["ok"])
        self.assertIn("game text", " ".join(report["errors"]))
        self.assertFalse((self.root / "salida" / patch_name).exists())

    def test_conserva_los_textos_del_juego_en_el_staging(self):
        prof = self.fake_snapshot()
        folder = prof.data_path / "Strings"
        folder.mkdir()
        (folder / "skyrim_english.strings").write_bytes(b"\0" * 8)
        text = labgate.capture(folder / "skyrim_english.strings")
        prof = replace(prof, strings={"skyrim_english.strings": text})
        staging = patch_mod.Staging(prof, self.cfg.work_dir / "patches" / "textos")
        self.assertEqual(list(staging.profile().strings), ["skyrim_english.strings"])
        self.assertTrue((staging.data / "Strings" / "skyrim_english.strings").is_file())
        staging.discard()
        self.assertFalse(staging.data.exists())

    def test_publicacion_falla_si_ya_existe(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        output = self.root / "salida"
        output.mkdir()
        (output / patch_name).write_bytes(b"anterior")
        report, _, _ = self.run_export(prop, output=output)
        self.assertFalse(report["ok"])
        self.assertFalse(report["stages"]["publish"]["ok"])
        self.assertIn("already exists", " ".join(report["errors"]))
        self.assertEqual((output / patch_name).read_bytes(), b"anterior")

    def test_falla_si_el_parche_no_gana(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        report, _, _ = self.run_export(prop, verify=self.verify_data(patch_name, patch_wins=False))
        self.assertFalse(report["ok"])
        self.assertFalse(report["stages"]["verify"]["ok"])
        self.assertIn("winning version", " ".join(report["errors"]))
        self.assertNotIn("publish", report["stages"])

    def test_falla_si_sobran_registros(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        report, _, _ = self.run_export(prop, verify=self.verify_data(patch_name, record_count=2))
        self.assertFalse(report["ok"])
        self.assertIn("exactly the 1 planned record", " ".join(report["errors"]))

    def test_falla_si_un_campo_ajeno_cambia(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        extra = {
            "p": f"{patch_name} \\ WEAP \\ [04A38F] IronSword \\ KWDA",
            "n": "Keyword",
            "v": "Tampered",
        }
        report, _, _ = self.run_export(
            prop, verify=self.verify_data(patch_name, extra_patch_node=extra)
        )
        self.assertFalse(report["ok"])
        self.assertFalse(report["stages"]["verify"]["ok"])
        self.assertIn("untouched elements differ", " ".join(report["errors"]))

    def test_falla_si_el_campo_no_vuelve_al_valor_elegido(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        data = self.verify_data(patch_name)
        data["value_check"] = [{DAMAGE: "99"}]
        report, _, _ = self.run_export(prop, verify=data)
        self.assertFalse(report["ok"])
        self.assertIn("expected '11'", " ".join(report["errors"]))

    def test_falla_si_check_for_errors_no_limpio(self):
        prop = self.make_proposal()
        report, _, _ = self.run_export(prop, native=self.native_data(clean=False))
        self.assertFalse(report["ok"])
        self.assertFalse(report["stages"]["native_check"]["ok"])
        self.assertIn("native_check", " ".join(report["errors"]))

    def test_falla_si_el_arbol_quedo_truncado(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        data = self.verify_data(patch_name)
        data["patch_nodes"] = patch_mod.PATCH_MAX_NODES
        report, _, _ = self.run_export(prop, verify=data)
        self.assertFalse(report["ok"])
        self.assertIn("truncated", " ".join(report["errors"]))

    def test_cierre_forzado_no_publica_y_permite_reintento(self):
        prop = self.make_proposal()
        report1, _, patch_name = self.run_export(prop, fail_create=True)
        self.assertFalse(report1["ok"])
        self.assertFalse(report1["stages"]["create"]["ok"])
        self.assertNotIn("publish", report1["stages"])
        self.assertFalse(
            (self.root / "salida" / patch_name).exists(),
            "un fallo no debe publicar nada",
        )
        report2, _, _ = self.run_export(prop)
        self.assertTrue(report2["ok"], report2["errors"])
        self.assertEqual((self.root / "salida" / patch_name).read_bytes(), FAKE_ESP)

    def test_falta_de_espacio_deja_la_salida_libre_para_reintentar(self):
        prop = self.make_proposal()
        copiar = patch_mod.shutil.copyfileobj

        def falla_en_destino(origen, destino, *args, **opciones):
            if Path(destino.name).parent == self.root / "salida":
                destino.write(b"parcial")
                raise OSError(28, "No space left on device")
            return copiar(origen, destino, *args, **opciones)

        with patch.object(patch_mod.shutil, "copyfileobj", side_effect=falla_en_destino):
            report1, _, patch_name = self.run_export(prop)
        self.assertEqual(list((self.root / "salida").iterdir()), [])
        self.assertFalse(report1["ok"])
        self.assertFalse(report1["stages"]["publish"]["ok"])
        self.assertFalse(
            (self.root / "salida" / patch_name).exists(),
            "un archivo parcial bloquearía el reintento con 'ya existe'",
        )
        report2, _, _ = self.run_export(prop)
        self.assertTrue(report2["ok"], report2["errors"])
        self.assertEqual((self.root / "salida" / patch_name).read_bytes(), FAKE_ESP)

    def test_parche_sin_master_base_no_publica(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        data = self.verify_data(patch_name)
        data["has_base_master"] = False
        report, _, _ = self.run_export(prop, verify=data)
        self.assertFalse(report["ok"])
        self.assertIn("base master", " ".join(report["errors"]))
        self.assertNotIn("publish", report["stages"])
        self.assertFalse((self.root / "salida" / patch_name).exists())

    def test_exportaciones_concurrentes_publican_una_sola(self):
        prop = self.make_proposal()
        patch_name = f"XBProposal_{prop['proposal_id'][:8]}.esp"
        prof = self.fake_snapshot()
        verify = self.verify_data(patch_name)
        native = self.native_data()
        output = self.root / "salida"
        counter = {"n": 0}
        counter_lock = threading.Lock()

        def fake_run(body, profile, timeout=None, *, gate=None, kill_after_sentinel=False):
            with counter_lock:
                counter["n"] += 1
                n = counter["n"]
            if gate is not None:
                with gate(self.cfg, profile, self.cfg.work_dir / "runs" / f"sim-{n}"):
                    pass
            if kill_after_sentinel:
                match = re.search(r"TFileStream\.Create\('([^']+)', fmCreate\)", body)
                assert match, "body de creación sin TFileStream.Create"
                out = Path(match.group(1))
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(FAKE_ESP)
                return RunResult(ok=True, duration=0.1, session=Path("work/runs/a"))
            return RunResult(ok=True, data=verify, duration=0.1, session=Path("work/runs/b"))

        results: dict[int, dict] = {}

        def worker(tag: int) -> None:
            results[tag] = patch_mod.export(
                self.cfg, output, proposal_id=prop["proposal_id"], timeout=30
            )

        # Los mocks se abren UNA sola vez afuera de los hilos: entrar y salir
        # de patch() en paralelo restauraría funciones reales a mitad de carrera.
        with (
            patch("xedit_bridge.labgate.check_product"),
            patch("xedit_bridge.labgate.check_admitted"),
            patch("xedit_bridge.admission.snapshot_for", return_value=prof),
            patch.object(runner.Bridge, "run", side_effect=fake_run),
            patch("xedit_bridge.native.check", return_value=native),
        ):
            threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        oks = [r for r in results.values() if r.get("ok")]
        fails = [r for r in results.values() if not r.get("ok")]
        self.assertEqual(len(oks), 1, results)
        self.assertEqual(len(fails), 1, results)
        self.assertIn("already exists", " ".join(fails[0]["errors"]))
        self.assertEqual((output / patch_name).read_bytes(), FAKE_ESP)


class StagingProfile(Base):
    def test_los_bytes_de_cada_plugin_y_texto_deben_coincidir_con_la_captura(self):
        prof = self.fake_snapshot()
        strings = prof.data_path / "Strings"
        strings.mkdir()
        texto = strings / "skyrim_spanish.strings"
        texto.write_bytes(b"12345678")
        prof = replace(prof, strings={texto.name: labgate.capture(texto)})
        for archivo in (prof.data_path / "Update.esm", texto):
            with self.subTest(archivo=archivo.name):
                antes = archivo.read_bytes()
                estado = archivo.stat()
                try:
                    archivo.write_bytes(b"#" * len(antes))
                    os.utime(archivo, ns=(estado.st_atime_ns, estado.st_mtime_ns))
                    carpeta = self.root / archivo.stem
                    with self.assertRaises(labgate.IntegrityChanged):
                        patch_mod.Staging(prof, carpeta)
                    self.assertFalse((carpeta / "Data").exists())
                finally:
                    archivo.write_bytes(antes)
                    os.utime(archivo, ns=(estado.st_atime_ns, estado.st_mtime_ns))

    def test_al_fallar_la_segunda_copia_se_retira_incluso_el_archivo_incompleto(self):
        prof = self.fake_snapshot()
        carpeta = self.root / "trabajo"
        copiar = patch_mod.Staging._copy

        def interrumpir(staging, nombre, *args, **kwargs):
            if nombre == "Update.esm":
                (staging.data / nombre).write_bytes(b"parcial")
                raise OSError("sin espacio")
            return copiar(staging, nombre, *args, **kwargs)

        with (
            patch.object(patch_mod.Staging, "_copy", interrumpir),
            self.assertRaisesRegex(OSError, "sin espacio"),
        ):
            patch_mod.Staging(prof, carpeta)
        self.assertFalse((carpeta / "Data").exists())
        self.assertEqual(set(p.name for p in prof.data_path.iterdir()), set(ORDER))

    def test_no_retira_una_carpeta_existente_tras_fallar_la_reserva(self):
        prof = self.fake_snapshot()
        carpeta = self.root / "usada"
        archivo = carpeta / "Data" / "otro.esp"
        archivo.parent.mkdir(parents=True)
        archivo.write_bytes(b"ajeno")
        with self.assertRaises(FileExistsError):
            patch_mod.Staging(prof, carpeta)
        self.assertEqual(archivo.read_bytes(), b"ajeno")

    def test_no_se_sobrescribe_un_archivo_compartido_con_el_parche(self):
        prof = self.fake_snapshot()
        carpeta = self.root / "prueba"
        staging = patch_mod.Staging(prof, carpeta)
        original = self.root / "ajeno.esp"
        original.write_bytes(b"ajeno")
        alias = staging.data / "Parche.esp"
        os.link(original, alias)
        fuente = carpeta / "written.esp"
        fuente.write_bytes(FAKE_ESP)
        with self.assertRaises(labgate.IntegrityChanged):
            staging.add(fuente, alias.name)
        self.assertEqual(original.read_bytes(), b"ajeno")
        alias.unlink()
        staging.discard()

    def test_el_perfil_de_export_usa_el_staging_y_el_gate_lo_valida(self):
        prof = self.fake_snapshot()
        patch_root = self.cfg.work_dir / "patches" / "perfil-test"
        staging = patch_mod.Staging(prof, patch_root)
        profile = staging.profile()
        self.assertEqual((profile.target, profile.snapshot_id), ("Update.esm", "snap1"))
        self.assertEqual(profile.data_path, patch_root / "Data")
        self.assertNotEqual(profile.data_path, prof.data_path)
        with patch("xedit_bridge.labgate.check_product"):
            with labgate.patch_transaction(self.cfg, profile, patch_root / "integrity") as tx:
                tx.poll()


class Arboles(unittest.TestCase):
    def test_pares_excluyen_decision_version_control_y_raiz(self):
        nodes = [
            {"p": f"P.esp \\ WEAP \\ R \\ {DAMAGE}", "n": "Damage", "v": "11"},
            {
                "p": "P.esp \\ WEAP \\ R \\ Record Header \\ Version Control Info 1",
                "n": "VCS",
                "v": "AA",
            },
            {"p": "P.esp \\ WEAP \\ R \\ FULL \\ Name", "n": "Name", "v": "Iron"},
        ]
        pairs = patch_mod._untouched_pairs(nodes, "P.esp", [DAMAGE])
        self.assertEqual(
            pairs,
            [(("weap", "r", "full", "name"), "Name", "Iron")],
        )

    def test_deteccion_de_diferencias(self):
        a = [(("weap", "r"), "Name", "Iron")]
        b = [(("weap", "r"), "Name", "Steel")]
        diffs = patch_mod._tree_diffs(a, b)
        self.assertEqual(len(diffs), 2)
        self.assertTrue(any("patch has" in d for d in diffs))
        self.assertTrue(any("original had" in d for d in diffs))
        self.assertEqual(patch_mod._tree_diffs(a, a), [])

    def test_etiquetas_lstring_no_generan_falsos_positivos(self):
        # Evidencia de la validación en SSEEdit real: la misma referencia
        # renderiza el nombre real desde USSEP (no localizado) en el árbol
        # original y el error de strings de Skyrim.esm en el parche.
        orig = [
            {
                "p": "P.esp \\ WEAP \\ R \\ EITM",
                "n": "EITM - Object Effect",
                "v": (
                    'DA08EbonyBladeTraditionalEnchantment "Ebony Blade Enchantment" [ENCH:0010FAF0]'
                ),
            }
        ]
        patch = [
            {
                "p": "P.esp \\ WEAP \\ R \\ EITM",
                "n": "EITM - Object Effect",
                "v": (
                    "DA08EbonyBladeTraditionalEnchantment"
                    ' "<Error: No strings file for lstring ID 00012606>"'
                    " [ENCH:0010FAF0]"
                ),
            }
        ]
        self.assertEqual(
            patch_mod._untouched_pairs(patch, "P.esp", []),
            patch_mod._untouched_pairs(orig, "P.esp", []),
        )
        # Segunda pareja del informe: label de QUST en una propiedad VAD.
        orig_q = [
            {
                "p": "P.esp \\ WEAP \\ R \\ F",
                "n": "FormID",
                "v": 'DA08 "The Whispering Door" [QUST:0004A37B]',
            }
        ]
        patch_q = [
            {
                "p": "P.esp \\ WEAP \\ R \\ F",
                "n": "FormID",
                "v": ('DA08 "<Error: No strings file for lstring ID 00000363>" [QUST:0004A37B]'),
            }
        ]
        self.assertEqual(
            patch_mod._untouched_pairs(patch_q, "P.esp", []),
            patch_mod._untouched_pairs(orig_q, "P.esp", []),
        )

    def test_referencias_distintas_siguen_detectandose(self):
        orig = [{"p": "P.esp \\ WEAP \\ R \\ E", "n": "E", "v": 'Ench "Nombre" [ENCH:0010FAF0]'}]
        patch = [{"p": "P.esp \\ WEAP \\ R \\ E", "n": "E", "v": 'Ench "Nombre" [ENCH:0010FAF1]'}]
        diffs = patch_mod._tree_diffs(
            patch_mod._untouched_pairs(patch, "P.esp", []),
            patch_mod._untouched_pairs(orig, "P.esp", []),
        )
        self.assertTrue(diffs, "un FormID distinto debe seguir detectándose")

    def test_textos_entre_comillas_no_se_normalizan(self):
        # FULL es valor completo entre comillas: una diferencia real de texto
        # no puede esconderse detrás de la normalización de etiquetas.
        orig = [{"p": "P.esp \\ WEAP \\ R \\ FULL", "n": "FULL", "v": '"Espada de hierro"'}]
        patch = [{"p": "P.esp \\ WEAP \\ R \\ FULL", "n": "FULL", "v": '"Espada acero"'}]
        diffs = patch_mod._tree_diffs(
            patch_mod._untouched_pairs(patch, "P.esp", []),
            patch_mod._untouched_pairs(orig, "P.esp", []),
        )
        self.assertTrue(diffs)

    def test_valores_numericos_se_comparan_como_numeros(self):
        self.assertTrue(patch_mod._same_value("11.000000", "11"))
        self.assertTrue(patch_mod._same_value("11", "11"))
        self.assertFalse(patch_mod._same_value("12", "11"))
        self.assertFalse(patch_mod._same_value(None, "11"))


class CuerposPascal(unittest.TestCase):
    def test_cuerpo_de_creacion(self):
        body = pascal.body_patch_create(
            "XBProposal_x.esp",
            r"C:\bridge\out.esp",
            "Skyrim.esm",
            "formid",
            "04A38F",
            "Skyrim.esm",
            [(DAMAGE, "15")],
        )
        self.assertTrue(body.isascii())
        for token in (
            "AddNewFileName",
            "FileWriteToStream(u, fs, 0)",
            "TFileStream",
            "fmCreate",
            "finally",
            "wbCopyElementToFile",
            "AddRequiredElementMasters(w, u, False, True)",
            "SortMasters",
            "AddMasterIfMissing",
            "SetElementEditValues",
            "WinningOverride",
            "MasterOrSelf",
            "XB_RecAny",
            "GetElementEditValues",
            "XBProposal_x.esp",
            r"C:\bridge\out.esp",
            DAMAGE,
            "'15'",
        ):
            self.assertIn(token, body, token)

    def test_cuerpo_de_verificacion(self):
        body = pascal.body_patch_verify(
            "XBProposal_x.esp",
            "Skyrim.esm",
            "formid",
            "04A38F",
            "Skyrim.esm",
            "Update.esm",
            [(DAMAGE, "15")],
            max_nodes=4321,
        )
        self.assertTrue(body.isascii())
        for token in (
            "HasMaster",
            "RecordCount",
            "WinningOverride",
            "XB_OverrideIn",
            "XB_Dump",
            "patch_wins",
            "value_check",
            "orig_tree",
            "patch_tree",
            "4321",
            "Update.esm",
            DAMAGE,
        ):
            self.assertIn(token, body, token)


class GateDeStaging(Base):
    def setUp(self):
        super().setUp()
        self.data = self.root / "work" / "patches" / "run1" / "Data"
        self.data.mkdir(parents=True)
        for name in ("Skyrim.esm", "Update.esm"):
            target = self.data / name
            target.write_bytes(f"contenido {name}".encode("ascii"))
            os.chmod(target, 0o444)
        self.entries = {n: labgate.capture(self.data / n) for n in ("Skyrim.esm", "Update.esm")}
        self.profile = Profile(
            "Update.esm",
            self.data,
            list(ORDER),
            self.entries,
            snapshot_id="snap1",
            load_order=list(ORDER),
            masters={},
        )
        self.guard = patch("xedit_bridge.labgate.check_product")
        self.guard.start()
        self.addCleanup(self.guard.stop)

    def test_entra_poll_y_sale_sano(self):
        with labgate.patch_transaction(
            self.cfg, self.profile, self.data.parent / "integrity"
        ) as tx:
            tx.poll()
        self.assertTrue((self.data.parent / "integrity" / "before.json").is_file())
        self.assertTrue((self.data.parent / "integrity" / "after.json").is_file())

    def test_archivo_inesperado_rechaza(self):
        (self.data / "Sorpresa.esp").write_bytes(b"x")
        with self.assertRaises(labgate.IntegrityChanged):
            with labgate.patch_transaction(self.cfg, self.profile, self.data.parent / "i1"):
                pass

    def test_parche_permitido_en_sesion_de_creacion(self):
        (self.data / "XBProposal_x.esp").write_bytes(b"parche")
        with labgate.patch_transaction(
            self.cfg, self.profile, self.data.parent / "i2", allowed_new={"XBProposal_x.esp"}
        ):
            pass  # la sesión A puede contener el archivo nuevo

    def test_la_excepcion_para_el_parche_de_salida_no_permite_archivos_compartidos(self):
        otro = self.root / "externo.esp"
        otro.write_bytes(b"datos ajenos")
        salida = self.data / "XBProposal_x.esp"
        os.link(otro, salida)
        with self.assertRaises(labgate.IntegrityChanged):
            with labgate.patch_transaction(
                self.cfg, self.profile, self.data.parent / "i5", allowed_new={salida.name}
            ):
                pass
        self.assertEqual(otro.read_bytes(), b"datos ajenos")

    def test_insumo_modificado_rechaza(self):
        target = self.data / "Update.esm"
        os.chmod(target, 0o644)
        target.write_bytes(b"alterado")
        with self.assertRaises(labgate.IntegrityChanged):
            with labgate.patch_transaction(self.cfg, self.profile, self.data.parent / "i3"):
                pass

    def test_insumo_faltante_rechaza(self):
        target = self.data / "Skyrim.esm"
        os.chmod(target, 0o644)
        target.unlink()
        with self.assertRaises(labgate.IntegrityChanged):
            with labgate.patch_transaction(self.cfg, self.profile, self.data.parent / "i4"):
                pass

    def test_poll_detecta_cambio_durante_la_sesion(self):
        # poll() lo detecta al momento; __exit__ también, y el informe es el
        # mismo IntegrityChanged.
        with self.assertRaises(labgate.IntegrityChanged):
            with labgate.patch_transaction(self.cfg, self.profile, self.data.parent / "i5") as tx:
                target = self.data / "Skyrim.esm"
                os.chmod(target, 0o644)
                target.write_bytes(b"cambiado")
                tx.poll()


class Cli(unittest.TestCase):
    def test_parser_export(self):
        args = build_parser().parse_args(
            ["export", "--output", "C:/salida", "--name", "Parche.esp", "--id", "0123456789abcdef"]
        )
        self.assertEqual(args.cmd, "export")
        self.assertEqual(args.output, Path("C:/salida"))
        self.assertEqual(args.name, "Parche.esp")
        self.assertEqual(args.id, "0123456789abcdef")

    def test_parser_export_requiere_output(self):
        with self.assertRaises(SystemExit):
            build_parser().parse_args(["export"])


if __name__ == "__main__":
    unittest.main()
