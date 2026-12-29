"""Fase 1+2: snapshot completo del perfil e inspector de conflictos."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.fixtures import Mo2Fixture, plugin
from xedit_bridge import admission, config, ops, pascal
from xedit_bridge.runner import RunResult


class PluginsTxt(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mo2 = Mo2Fixture(self.root)

    def write_plugins(self, lines):
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join(lines) + "\r\n", encoding="utf-8"
        )

    def test_lee_solo_habilitados_en_orden(self):
        self.write_plugins(["# comentario", "*Skyrim.esm", "Desactivado.esp", "*Prueba.esp", ""])
        view = admission.read_instance(self.mo2.base)
        self.assertEqual(admission.read_plugins_txt(view, "P"), ["Skyrim.esm", "Prueba.esp"])

    def test_duplicado_y_vacio_se_rechazan(self):
        self.write_plugins(["*Skyrim.esm", "*skyrim.esm"])
        view = admission.read_instance(self.mo2.base)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            admission.read_plugins_txt(view, "P")
        self.write_plugins(["Desactivado.esp"])
        with self.assertRaisesRegex(ValueError, "no enabled"):
            admission.read_plugins_txt(view, "P")

    def test_falta_plugins_txt(self):
        path = self.mo2.base / "profiles" / "P" / "plugins.txt"
        if path.exists():
            path.unlink()
        view = admission.read_instance(self.mo2.base)
        with self.assertRaisesRegex(ValueError, "plugins.txt not found"):
            admission.read_plugins_txt(view, "P")


class LoadOrder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.mo2 = Mo2Fixture(self.root)

    def table(self):
        view = admission.read_instance(self.mo2.base)
        return admission.sources(view, "P")

    def test_orden_valido_y_masters_implicitos(self):
        self.mo2.put_game("Base.esm", plugin(["Skyrim.esm"]))
        self.mo2.put_game("A.esp", plugin(["Base.esm"]))
        self.mo2.put_game("B.esp", plugin(["Base.esm"]))
        # plugins.txt omite Base.esm (implícito): debe insertarse antes de A/B.
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join([f"*{n}" for n in admission.CORE] + ["*A.esp", "*B.esp"]) + "\r\n",
            encoding="utf-8",
        )
        order = admission.validate_load_order(
            self.table(), admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P")
        )
        self.assertLess(order.index("Base.esm"), order.index("A.esp"))
        self.assertLess(order.index("Base.esm"), order.index("B.esp"))
        self.assertEqual(order[-2:], ["A.esp", "B.esp"])

    def test_un_esm_carga_primero_aunque_este_despues_en_la_lista(self):
        # El motor agrupa: oficiales, ESM/ESL y recién después los ESP.
        self.mo2.put_game("Base.esm", plugin(["Skyrim.esm"]))
        self.mo2.put_game("Marcado.esp", plugin(["Skyrim.esm"], flags=1))
        self.mo2.put_game("A.esp", plugin(["Base.esm", "Marcado.esp"]))
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join(["*A.esp", "*Base.esm", "*Marcado.esp"]) + "\r\n", encoding="utf-8"
        )
        order = admission.validate_load_order(
            self.table(),
            admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P"),
        )
        self.assertEqual(order, [*admission.CORE, "Base.esm", "Marcado.esp", "A.esp"])

    def test_plugins_txt_en_ansi(self):
        # MO2 guarda plugins.txt en la página de códigos del sistema, no en UTF-8.
        self.mo2.put_game("Compañía.esp", plugin(["Skyrim.esm"]))
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_bytes(
            "*Compañía.esp\r\n".encode("cp1252")
        )
        listed = admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P")
        self.assertEqual(listed, ["Compañía.esp"])

    def test_creation_club_carga_despues_de_los_oficiales(self):
        self.mo2.put_game("ccBGSSSE001-Fish.esm", plugin(["Skyrim.esm"], flags=1))
        self.mo2.put_game("Zeta.esm", plugin(["Skyrim.esm"], flags=1))
        (self.mo2.game / "Skyrim.ccc").write_text("ccBGSSSE001-Fish.esm\r\nccFalta.esl\r\n")
        cc = admission.creation_club(self.mo2.game)
        order = admission.validate_load_order(self.table(), ["Zeta.esm"], cc)
        self.assertEqual(order, [*admission.CORE, "ccBGSSSE001-Fish.esm", "Zeta.esm"])

    def test_master_despues_del_dependiente_bloquea(self):
        self.mo2.put_game("Base.esp", plugin(["Skyrim.esm"]))
        self.mo2.put_game("A.esp", plugin(["Base.esp"]))
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join([f"*{n}" for n in admission.CORE] + ["*A.esp", "*Base.esp"]) + "\r\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "must load before"):
            admission.validate_load_order(
                self.table(),
                admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P"),
            )

    def test_plugin_ausente_y_master_ausente(self):
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join([f"*{n}" for n in admission.CORE] + ["*Fantasma.esp"]) + "\r\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "not found in sources"):
            admission.validate_load_order(
                self.table(),
                admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P"),
            )
        self.mo2.put_game("Huerfano.esp", plugin(["NoExiste.esm"]))
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join([f"*{n}" for n in admission.CORE] + ["*Huerfano.esp"]) + "\r\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "missing masters"):
            admission.validate_load_order(
                self.table(),
                admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P"),
            )

    def test_ciclo_nunca_pasa_la_validacion_de_orden(self):
        # Un ciclo A->B->A no puede satisfacer "masters antes que dependientes".
        self.mo2.put_game("A.esp", plugin(["B.esp"]))
        self.mo2.put_game("B.esp", plugin(["A.esp"]))
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join([f"*{n}" for n in admission.CORE] + ["*A.esp", "*B.esp"]) + "\r\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "load order conflict"):
            admission.validate_load_order(
                self.table(),
                admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P"),
            )

    def test_core_anteponidos_en_orden_canonico(self):
        # Perfil raro: un ESL habilitado antes de que Update.esm (implícito)
        # aparezca. El motor carga los ESM oficiales primero en runtime.
        self.mo2.put_game("RetreteVIP.esl", plugin(["Skyrim.esm"]))
        self.mo2.put_game("Mod.esp", plugin(["Skyrim.esm", "Update.esm"]))
        (self.mo2.base / "profiles" / "P" / "plugins.txt").write_text(
            "\r\n".join([f"*{n}" for n in admission.CORE[:1]] + ["*RetreteVIP.esl", "*Mod.esp"])
            + "\r\n",
            encoding="utf-8",
        )
        order = admission.validate_load_order(
            self.table(),
            admission.read_plugins_txt(admission.read_instance(self.mo2.base), "P"),
        )
        self.assertEqual(order[0], "Skyrim.esm")
        self.assertEqual(order[1], "Update.esm")
        self.assertLess(order.index("Update.esm"), order.index("RetreteVIP.esl"))
        self.assertLess(order.index("RetreteVIP.esl"), order.index("Mod.esp"))

    def test_data_folder_ordena_topologicamente(self):
        data = self.mo2.game / "Data"
        (data / "Base.esm").write_bytes(plugin(["Skyrim.esm"]))
        (data / "A.esp").write_bytes(plugin(["Base.esm"]))
        table = {
            p.name.lower(): ("data", p)
            for p in data.iterdir()
            if p.suffix.lower() in (".esp", ".esm", ".esl")
        }
        order = admission.load_order_from_data(table)
        self.assertLess(order.index("Skyrim.esm"), order.index("Base.esm"))
        self.assertLess(order.index("Base.esm"), order.index("A.esp"))
        self.assertEqual(order[:5], list(admission.CORE))


class PascalConflict(unittest.TestCase):
    def test_body_conflict_recorre_cadena_y_marca_ganador(self):
        body = pascal.body_conflict(
            "000804",
            "formid",
            "A.esp",
            fields=[("DNAM - Data\\Damage", "DNAM - Data\\Damage")],
            max_nodes=10,
        )
        for token in (
            "MasterOrSelf",
            "OverrideCount",
            "OverrideByIndex",
            "XB_AddVersion",
            "WinningOverride",
            "has_conflict",
            "winner_tree",
            "version_count",
        ):
            self.assertIn(token, body)
        # winner_file / winner_tree must come from the winning override, not r.
        self.assertNotIn("GetFileName(GetFile(r))", body)
        self.assertIn("GetFileName(GetFile(w))", body)
        self.assertIn("XB_Dump(w,", body)
        rendered = pascal.render(body, "out.json", "run123")
        self.assertTrue(rendered.isascii())

    def test_body_conflicts_scan_filtra_por_override(self):
        body = pascal.body_conflicts_scan("WEAP", "A.esp", limit=5, fields=[])
        self.assertIn("XB_WalkConflicts", body)
        self.assertIn("OverrideCount", pascal.PRELUDE)
        self.assertIn("XB_FillFields", pascal.PRELUDE)

    def test_body_load_order_lista_archivos(self):
        body = pascal.body_load_order()
        for token in ("FileCount", "GetLoadOrder", "MasterByIndex", "DataPath"):
            self.assertIn(token, body)


class DiffVersions(unittest.TestCase):
    def test_identico_modificado_y_ausente(self):
        versions = [
            {"file": "Base.esm", "is_winner": False, "Damage": "10", "Value": "100", "Extra": "x"},
            {"file": "A.esp", "is_winner": False, "Damage": "15", "Value": "100", "Extra": ""},
            {"file": "B.esp", "is_winner": True, "Damage": "10", "Value": "140", "Extra": ""},
        ]
        diff = ops.diff_versions(versions, ["Damage", "Value", "Extra", "Inexistente"])
        by_path = {d["path"]: d for d in diff}
        self.assertEqual(by_path["Damage"]["status"], "modified")
        self.assertEqual(by_path["Damage"]["winner_value"], "10")
        self.assertEqual(by_path["Value"]["status"], "modified")
        self.assertEqual(by_path["Value"]["winner_value"], "140")
        self.assertEqual(by_path["Extra"]["status"], "missing")
        self.assertEqual(by_path["Inexistente"]["status"], "identical")

    def test_sin_conflicto_todo_identico(self):
        versions = [{"file": "Base.esm", "is_winner": True, "Damage": "10"}]
        diff = ops.diff_versions(versions, ["Damage"])
        self.assertEqual(diff[0]["status"], "identical")


class OpsConflict(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config(Path("prueba"), {})
        self.api = ops.Ops(self.cfg)

    def test_conflict_enriquece_con_diff(self):
        fake = RunResult(
            True,
            data={
                "versions": [
                    {"file": "Base.esm", "is_winner": False, "Damage": "10"},
                    {"file": "A.esp", "is_winner": True, "Damage": "15"},
                ],
                "has_conflict": True,
            },
        )
        with (
            patch.object(
                self.api,
                "_profile",
                return_value=Mock(target="A.esp", snapshot_id=None, load_order=["A.esp"]),
            ),
            patch.object(self.api.bridge, "run", return_value=fake) as run,
        ):
            result = self.api.conflict("A.esp:000804", fields=[("Damage", "Damage")])
        self.assertTrue(result.ok)
        self.assertEqual(result.data["diff"][0]["status"], "modified")
        self.assertEqual(result.data["diff"][0]["winner_value"], "15")
        self.assertIn("OverrideCount", run.call_args.args[0])

    def test_conflicts_y_snapshot_pasan_por_el_motor(self):
        with (
            patch.object(
                self.api,
                "_profile",
                return_value=Mock(target="A.esp", snapshot_id=None, load_order=None),
            ),
            patch.object(self.api.bridge, "run", return_value=RunResult(True, data={})) as run,
        ):
            self.assertTrue(self.api.conflicts("WEAP").ok)
            self.assertIn("XB_WalkConflicts", run.call_args.args[0])
        with (
            patch.object(
                self.api,
                "_profile",
                return_value=Mock(
                    target="A.esp",
                    snapshot_id=None,
                    load_order=None,
                    plugins=["Skyrim.esm"],
                    entries={},
                    data_path=Path("."),
                ),
            ),
            patch.object(self.api.bridge, "run", return_value=RunResult(True, data={})) as run,
        ):
            self.assertTrue(self.api.snapshot().ok)
            self.assertIn("FileCount", run.call_args.args[0])

    def test_validacion_antes_del_motor(self):
        with patch.object(self.api.bridge, "run") as run:
            self.assertFalse(self.api.conflict("").ok)
            self.assertFalse(self.api.conflicts("WEP").ok)
            self.assertFalse(self.api.conflicts("WEAP", limit=0).ok)
            self.assertFalse(self.api.conflicts("WEAP", fields=[("f", "x")] * 33).ok)
            run.assert_not_called()

    def test_conflict_respeta_pinned_con_snapshot(self):
        # Bug #2: the snapshot's target is the last plugin; an explicit
        # plugin:localid pin must still win.
        prof = Mock(
            target="MORPHFORGE.esp",
            snapshot_id="abc123",
            load_order=["Skyrim.esm", "MORPHFORGE.esp"],
        )
        fake = RunResult(
            True,
            data={
                "observed_order": prof.load_order,
                "versions": [{"file": "Skyrim.esm", "is_winner": True}],
                "has_conflict": False,
            },
        )
        with (
            patch.object(self.api, "_profile", return_value=prof),
            patch.object(self.api.bridge, "run", return_value=fake) as run,
        ):
            result = self.api.conflict("Skyrim.esm:00012EB7", snapshot_id="abc123")
        self.assertTrue(result.ok)
        self.assertIn("XB_File('Skyrim.esm')", run.call_args.args[0])
        # ...and conflicts honours --plugin the same way.
        with (
            patch.object(self.api, "_profile", return_value=prof),
            patch.object(
                self.api.bridge,
                "run",
                return_value=RunResult(True, data={"observed_order": prof.load_order}),
            ) as run,
        ):
            self.assertTrue(self.api.conflicts("WEAP", plugin="Skyrim.esm").ok)
        self.assertIn("XB_File('Skyrim.esm')", run.call_args.args[0])

    def test_record_respeta_pinned_con_snapshot(self):
        # Hallazgo de la validación Fase 5: record usaba prof.target (el
        # último plugin del snapshot) e ignoraba el pin plugin:localid.
        prof = Mock(
            target="MORPHFORGE.esp",
            snapshot_id="abc123",
            load_order=["Skyrim.esm", "MORPHFORGE.esp"],
        )
        with (
            patch.object(self.api, "_profile", return_value=prof),
            patch.object(
                self.api.bridge,
                "run",
                return_value=RunResult(True, data={"observed_order": prof.load_order}),
            ) as run,
        ):
            result = self.api.record("Skyrim.esm:04A38F", profile="abc123")
        self.assertTrue(result.ok)
        self.assertIn("XB_File('Skyrim.esm')", run.call_args.args[0])
        # El target fuera del load order sigue fallando sin lanzar el motor.
        with (
            patch.object(self.api, "_profile", return_value=prof),
            patch.object(self.api.bridge, "run") as run,
        ):
            result = self.api.record("Fantasma.esp:000804")
        self.assertFalse(result.ok)
        self.assertIn("load order", result.error)
        run.assert_not_called()

    def test_target_ausente_del_load_order_falla_sin_motor(self):
        prof = Mock(
            target="MORPHFORGE.esp",
            snapshot_id="abc123",
            load_order=["Skyrim.esm", "MORPHFORGE.esp"],
        )
        with (
            patch.object(self.api, "_profile", return_value=prof),
            patch.object(self.api.bridge, "run") as run,
        ):
            result = self.api.conflict("Fantasma.esp:000804")
            scan = self.api.conflicts("WEAP", plugin="Fantasma.esp")
        self.assertFalse(result.ok)
        self.assertIn("load order", result.error)
        self.assertFalse(scan.ok)
        self.assertIn("load order", scan.error)
        run.assert_not_called()


class CliConflict(unittest.TestCase):
    def test_conflicts_acepta_firma_posicional(self):
        from xedit_bridge.cli import build_parser

        parser = build_parser()
        args = parser.parse_args(["conflicts", "WEAP"])
        self.assertEqual(args.signature, "WEAP")
        with self.assertRaises(SystemExit):
            parser.parse_args(["conflicts"])

    def test_conflict_acepta_ident_posicional(self):
        from xedit_bridge.cli import build_parser

        parser = build_parser()
        args = parser.parse_args(["conflict", "Skyrim.esm:00012EB7", "--snapshot", "abc"])
        self.assertEqual(args.ident, "Skyrim.esm:00012EB7")
        self.assertEqual(args.snapshot, "abc")


if __name__ == "__main__":
    unittest.main()
