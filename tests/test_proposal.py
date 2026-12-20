"""Fase 3: propuestas de decisiones — allowlist, hash, persistencia y CLI/MCP."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xedit_bridge import config, ops, proposal
from xedit_bridge.runner import RunResult

DAMAGE = "DATA - Game Data\\Damage"
VALUE = "DATA - Game Data\\Value"


def conflict_report() -> dict:
    """Synthetic Fase 2 conflict report for an Iron Sword chain."""
    return {
        "sig": "WEAP",
        "formid": "00012EB7",
        "edid": "IronSword",
        "master_file": "Skyrim.esm",
        "winner_file": "USSEP.esp",
        "snapshot_id": "0123456789abcdef",
        "load_order": ["Skyrim.esm", "A.esp", "USSEP.esp"],
        "has_conflict": True,
        "versions": [
            {
                "file": "Skyrim.esm",
                "is_winner": False,
                DAMAGE: "10.000000",
                VALUE: "25",
            },
            {"file": "A.esp", "is_winner": False, DAMAGE: "15", VALUE: "25"},
            {"file": "USSEP.esp", "is_winner": True, DAMAGE: "10.000000", VALUE: "40"},
        ],
    }


class Normalize(unittest.TestCase):
    def test_acepta_strings_cli_y_objetos_mcp(self):
        from_cli = proposal.normalize_choices([f"{DAMAGE}=15", f"{VALUE}=40"])
        from_mcp = proposal.normalize_choices(
            [{"path": DAMAGE, "value": "15"}, {"path": VALUE, "value": "40"}]
        )
        self.assertEqual(from_cli, from_mcp)
        self.assertEqual(from_cli[0]["value"], "15")

    def test_rechaza_sintaxis_invalida(self):
        for bad in (
            [],
            [DAMAGE],  # sin =
            ["=15"],  # path vacío
            [f"{DAMAGE}="],  # value vacío
            [f"{DAMAGE}=azul"],  # no numérico
            [f"{DAMAGE}=15", f"{damage_lower()}=16"],  # duplicado (case-insensitive)
            [f"{DAMAGE}=1", f"{VALUE}=2", "OTHER\\Field=3"],  # demasías
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                proposal.normalize_choices(bad)

    def test_objeto_mcp_mal_formado(self):
        for bad in ([{"path": DAMAGE}], [{"path": 1, "value": "2"}], ["x"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                proposal.normalize_choices(bad)


def damage_lower() -> str:
    return DAMAGE.lower()


class Build(unittest.TestCase):
    def test_decisiones_con_fuente_y_cambios(self):
        built = proposal.build(
            "Skyrim.esm:00012EB7",
            conflict_report(),
            [{"path": DAMAGE, "value": "15"}],
        )
        (decision,) = built["decisions"]
        self.assertEqual(decision["from_file"], "A.esp")
        self.assertEqual(decision["chosen_value"], "15")
        self.assertEqual(decision["previous_value"], "10.000000")
        self.assertEqual(decision["previous_winner_file"], "USSEP.esp")
        self.assertTrue(decision["changed"])
        self.assertEqual(built["changes"], 1)
        self.assertFalse(built["empty_patch"])
        self.assertEqual(built["dependencies"]["patch_masters"], ["Skyrim.esm"])
        self.assertEqual(built["dependencies"]["source_files"], ["A.esp"])
        self.assertEqual(built["record"]["signature"], "WEAP")
        self.assertEqual(built["status"], "draft")
        self.assertIsNone(built["approved_at"])

    def test_valor_del_ganador_produce_parche_vacio(self):
        built = proposal.build(
            "Skyrim.esm:00012EB7",
            conflict_report(),
            [{"path": VALUE, "value": "40"}],
        )
        (decision,) = built["decisions"]
        self.assertEqual(decision["from_file"], "USSEP.esp")
        self.assertFalse(decision["changed"])
        self.assertTrue(built["empty_patch"])
        self.assertEqual(built["changes"], 0)

    def test_normalizacion_numerica_y_fuente_ganadora_mas_cercana(self):
        # "15" matches A.esp's "15"; "25" matches both Skyrim.esm and A.esp.
        built = proposal.build(
            "Skyrim.esm:00012EB7",
            conflict_report(),
            [{"path": VALUE, "value": "25"}],
        )
        (decision,) = built["decisions"]
        self.assertEqual(decision["from_file"], "A.esp")  # winner-most match
        self.assertEqual(decision["from_files"], ["Skyrim.esm", "A.esp"])
        self.assertTrue(decision["changed"])  # winner value is 40

    def test_value_ausente_de_la_cadena(self):
        with self.assertRaisesRegex(ValueError, "does not appear"):
            proposal.build(
                "Skyrim.esm:00012EB7",
                conflict_report(),
                [{"path": DAMAGE, "value": "999"}],
            )

    def test_firma_y_campos_fuera_del_alcance(self):
        report = conflict_report()
        report["sig"] = "NPC_"
        with self.assertRaisesRegex(ValueError, "WEAP"):
            proposal.build("X.esp:1", report, [{"path": DAMAGE, "value": "15"}])
        with self.assertRaisesRegex(ValueError, "field not allowed"):
            proposal.build(
                "Skyrim.esm:00012EB7",
                conflict_report(),
                [{"path": "FULL - Name", "value": "15"}],
            )

    def test_hash_estable_y_sensible_a_la_eleccion(self):
        a = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        b = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        c = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "10"}]
        )
        self.assertEqual(a["hash"], b["hash"])
        self.assertEqual(a["proposal_id"], a["hash"][:16])
        self.assertNotEqual(a["hash"], c["hash"])


class Persistence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = config.Config(Path(self.tmp.name) / "root", {})

    def test_save_load_approve_roundtrip(self):
        built = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        path = proposal.save(self.cfg, built)
        self.assertTrue(path.is_file())
        self.assertEqual(path.name, f"{built['proposal_id']}.json")
        self.assertEqual(proposal.list_ids(self.cfg), [built["proposal_id"]])

        loaded = proposal.load(self.cfg, built["proposal_id"])
        self.assertEqual(loaded["hash"], built["hash"])
        latest = proposal.load(self.cfg)
        self.assertEqual(latest["proposal_id"], built["proposal_id"])

        approved = proposal.approve(self.cfg, loaded)
        self.assertEqual(approved["status"], "approved")
        self.assertIsNotNone(approved["approved_at"])
        stored = proposal.load(self.cfg, built["proposal_id"])
        self.assertEqual(stored["status"], "approved")
        # Approval does not change the hash it binds to.
        self.assertEqual(stored["hash"], built["hash"])

    def test_archivo_alterado_no_se_puede_aprobar(self):
        built = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        path = proposal.save(self.cfg, built)
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["decisions"][0]["chosen_value"] = "999"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            proposal.approve(self.cfg, proposal.load(self.cfg, built["proposal_id"]))

    def test_ids_y_ausencia(self):
        with self.assertRaisesRegex(ValueError, "16 lowercase hex"):
            proposal.load(self.cfg, "nope")
        with self.assertRaisesRegex(ValueError, "unknown proposal"):
            proposal.load(self.cfg, "0" * 16)
        with self.assertRaisesRegex(ValueError, "no proposals"):
            proposal.load(self.cfg)

    def test_repropose_no_pierde_la_aprobacion(self):
        first = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        proposal.save(self.cfg, first)
        proposal.approve(self.cfg, proposal.load(self.cfg, first["proposal_id"]))
        # Same choices again (as `propose --persist` would): must not reset
        # the stored approval back to draft.
        again = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        proposal.save(self.cfg, again)
        stored = proposal.load(self.cfg, again["proposal_id"])
        self.assertEqual(stored["status"], "approved")
        self.assertIsNotNone(stored["approved_at"])
        self.assertEqual(again["status"], "approved")
        self.assertEqual(again["approved_at"], stored["approved_at"])

    def test_save_rechaza_archivo_alterado(self):
        built = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        path = proposal.save(self.cfg, built)
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["decisions"][0]["chosen_value"] = "99"
        path.write_text(json.dumps(payload), encoding="utf-8")
        retry = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        with self.assertRaisesRegex(ValueError, "altered or malformed"):
            proposal.save(self.cfg, retry)

    def test_load_rechaza_malformado(self):
        built = proposal.build(
            "Skyrim.esm:00012EB7", conflict_report(), [{"path": DAMAGE, "value": "15"}]
        )
        path = proposal.save(self.cfg, built)
        path.write_text(json.dumps({"proposal_id": built["proposal_id"]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "malformed"):
            proposal.load(self.cfg, built["proposal_id"])


class OpsPropose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = config.Config(Path(self.tmp.name) / "root", {})
        self.api = ops.Ops(self.cfg)

    def test_persist_true_guarda_y_false_no(self):
        with patch.object(
            self.api,
            "conflict",
            side_effect=lambda *a, **k: RunResult(True, data=conflict_report()),
        ):
            stored = self.api.propose("Skyrim.esm:00012EB7", [f"{DAMAGE}=15"], persist=True)
            preview = self.api.propose("Skyrim.esm:00012EB7", [f"{DAMAGE}=15"], persist=False)
        self.assertTrue(stored.ok)
        self.assertIn("proposal_path", stored.data)
        self.assertTrue(Path(stored.data["proposal_path"]).is_file())
        self.assertTrue(preview.ok)
        self.assertNotIn("proposal_path", preview.data)
        # The stored draft is visible through show_proposal.
        shown = self.api.show_proposal()
        self.assertTrue(shown.ok)
        self.assertEqual(shown.data["hash"], stored.data["hash"])
        self.assertIn(stored.data["proposal_id"], shown.data["known_ids"])

    def test_elecciones_invalidas_no_lanzan_motor(self):
        with patch.object(self.api, "conflict") as conflict:
            for bad in ([], ["sin-igual"], [f"{DAMAGE}=azul"], ["Otro\\Path=1"]):
                with self.subTest(bad=bad):
                    result = self.api.propose("X.esp:1", bad, persist=True)
                    self.assertFalse(result.ok)
            conflict.assert_not_called()

    def test_conflict_fallido_se_propaga(self):
        with patch.object(self.api, "conflict", return_value=RunResult(ok=False, error="boom")):
            result = self.api.propose("X.esp:1", [f"{DAMAGE}=15"], persist=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.error, "boom")

    def test_rechazo_tras_el_motor_conserva_telemetria(self):
        # The chain must be read to validate the value/signature, so a build
        # rejection still carries the engine run's duration and session.
        engine_run = RunResult(
            True,
            data=conflict_report(),
            duration=3.5,
            session=Path("runs/abc123"),
        )
        with patch.object(self.api, "conflict", return_value=engine_run):
            result = self.api.propose("Skyrim.esm:00012EB7", [f"{DAMAGE}=999"])
        self.assertFalse(result.ok)
        self.assertIn("does not appear", result.error)
        self.assertEqual(result.duration, 3.5)
        self.assertEqual(result.session, Path("runs/abc123"))

    def test_aprobar_desde_consola(self):
        report = conflict_report()
        with patch.object(self.api, "conflict", return_value=RunResult(True, data=report)):
            stored = self.api.propose("Skyrim.esm:00012EB7", [f"{DAMAGE}=15"], persist=True)
        approved = self.api.show_proposal(stored.data["proposal_id"], approve=True)
        self.assertTrue(approved.ok)
        self.assertEqual(approved.data["status"], "approved")
        self.assertEqual(approved.data["hash"], stored.data["hash"])


class CliYMcp(unittest.TestCase):
    def test_parser_propose_y_proposal(self):
        from xedit_bridge.cli import build_parser

        parser = build_parser()
        args = parser.parse_args(
            ["propose", "Skyrim.esm:00012EB7", "--choose", f"{DAMAGE}=15", "--snapshot", "abc"]
        )
        self.assertEqual(args.cmd, "propose")
        self.assertEqual(args.ident, "Skyrim.esm:00012EB7")
        self.assertEqual(args.choose, [f"{DAMAGE}=15"])
        self.assertEqual(args.snapshot, "abc")
        review = parser.parse_args(["proposal", "--approve", "--id", "0" * 16])
        self.assertTrue(review.approve)
        self.assertEqual(review.id, "0" * 16)

    def test_mcp_propose_es_preview_sin_persistencia(self):
        from xedit_bridge import mcp_server

        cfg = config.Config(Path("prueba"), {})
        with patch.object(config, "load", return_value=cfg):
            server = mcp_server.Server()
        server.ops = Mock(spec=mcp_server.Ops)
        server.ops.propose.return_value = RunResult(True, data={"hash": "x"})
        result = server.dispatch(
            "xedit_proposal",
            {
                "ident": "Skyrim.esm:00012EB7",
                "choices": [{"path": DAMAGE, "value": "15"}],
            },
        )
        self.assertFalse(result["isError"])
        kwargs = server.ops.propose.call_args.kwargs
        self.assertFalse(kwargs["persist"])
        # schema requires ident + choices
        self.assertTrue(server.dispatch("xedit_proposal", {"ident": "x"})["isError"])


if __name__ == "__main__":
    unittest.main()
