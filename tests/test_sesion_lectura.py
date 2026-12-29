"""Worker de lectura con el intérprete, mando JSON y datos temporales reales."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import DANO, mundo
from xedit_bridge import admission, config, mcp_server, worker_pas


@unittest.skipUnless(host(), "Requiere intérprete")
class Sesion(unittest.TestCase):
    def setUp(self):
        self.cfg = config.Config(
            Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(), {}
        )
        self.prof = perfil(self.cfg, mundo())
        self.sim = self.enterContext(simulado(self.cfg, self.prof))
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.server = mcp_server.Server()
        self.addCleanup(self.server.close)

    def llamar(self, nombre, ok=True, **args):
        resp = self.server.dispatch("xedit_" + nombre, args)
        self.assertEqual(not resp["isError"], ok, str(resp["structuredContent"])[:1200])
        return resp["structuredContent"].get("untrusted_data", {})

    def abrir(self):
        datos = self.llamar("session", action="open", timeout=5)
        self.assertEqual(datos["snapshot_id"], self.prof.snapshot_id)
        self.assertEqual(datos["status"], "ready")
        self.assertGreaterEqual(datos["startup_s"], 0)
        return datos["session_id"]

    def test_lotes_separados_en_un_solo_motor_y_cierre_comprobado(self):
        sid = self.abrir()
        self.llamar("session", False, action="open", timeout=5)
        a = self.llamar(
            "batch_read",
            session_id=sid,
            requests=[{"op": "record", "ident": "IronSword"}],
            timeout=5,
        )
        b = self.llamar(
            "batch_read",
            session_id=sid,
            requests=[{"op": "element", "ident": "IronSword", "path": DANO}],
            timeout=5,
        )
        self.assertEqual(a["results"][0]["record"][0]["file"], "Armas.esp")
        self.assertEqual(b["results"][0]["value"], "9")
        self.assertEqual(len(self.sim.sesiones), 1)
        self.assertEqual(self.llamar("session", action="status", session_id=sid)["batches"], 2)
        cierre = self.llamar("session", action="close", session_id=sid, timeout=5)
        self.assertTrue(cierre["integrity_verified"])
        self.assertEqual(cierre["timings"]["samples"], 2)
        self.assertLessEqual(cierre["timings"]["p50_s"], cierre["timings"]["p95_s"])
        self.llamar("batch_read", False, session_id=sid, requests=[{"op": "plugins"}])

    def test_equivalencia_del_worker_con_una_apertura_independiente(self):
        consultas = [
            {"op": "plugins"},
            {"op": "plugin_contents", "plugin": "Skyrim.esm"},
            {"op": "resolve", "ident": "IronSword"},
            {"op": "resolve", "ident": "Skyrim.esm:012EB7", "plugin": "Armas.esp"},
            {"op": "record", "ident": "IronSword", "offset": 2, "max_nodes": 4},
            {"op": "element", "ident": "IronSword", "path": DANO},
            {"op": "schema", "ident": "IronSword", "path": "DNAM\\Animation Type"},
            {"op": "schema", "signature": "WEAP"},
            {"op": "conflict", "ident": "Skyrim.esm:12EB7", "fields": [DANO]},
            {"op": "query", "signature": "WEAP", "fields": [DANO], "limit": 1},
            {"op": "scan", "signature": "WEAP", "plugin": "Skyrim.esm"},
            {"op": "conflicts", "signature": "WEAP"},
            {"op": "references", "ident": "IronSword"},
            {"op": "references", "ident": "IronSword", "direction": "outgoing"},
        ]
        independiente = self.llamar("batch_read", requests=consultas, timeout=5)
        sid = self.abrir()
        vivo = self.llamar("batch_read", requests=consultas, timeout=5, session_id=sid)
        for esperado, real in zip(independiente["results"], vivo["results"], strict=True):
            with self.subTest(esperado["op"]):
                self.assertEqual(esperado, real)
        self.assertEqual(len(self.sim.sesiones), 2)

    def test_un_error_no_mezcla_resultados_y_la_captura_no_puede_cambiar(self):
        sid = self.abrir()
        self.llamar("batch_read", False, session_id=sid, requests=[{"op": "patch"}])
        self.llamar(
            "batch_read", False, session_id=sid, requests=[{"op": "record", "ident": "no existe"}]
        )
        self.llamar("batch_read", session_id=sid, requests=[{"op": "schema", "signature": "WEAP"}])
        self.llamar(
            "batch_read", False, session_id=sid, snapshot_id="0" * 16, requests=[{"op": "plugins"}]
        )
        with patch.object(admission, "snapshot_for", return_value=perfil(self.cfg, mundo())):
            self.llamar("batch_read", False, session_id=sid, requests=[{"op": "plugins"}])
        self.assertEqual(len(self.sim.sesiones), 1)

    def test_ninguna_sesion_admite_codigo_ni_se_reutiliza_sin_pedirlo(self):
        sid = self.abrir()
        self.llamar("session", False, action="evaluate", session_id=sid)
        self.llamar("query", False, signature="WEAP")
        self.llamar("session", action="close", session_id=sid, timeout=5)
        self.llamar("query", signature="WEAP")
        self.assertEqual(len(self.sim.sesiones), 2)

    def test_cierre_automatico_por_inactividad_no_reabre_otro_proceso(self):
        with patch.object(worker_pas, "IDLE_SECONDS", 1):
            sid = self.abrir()
            self.assertTrue(self.server.reader.done.wait(4))
            self.llamar("batch_read", False, session_id=sid, requests=[{"op": "plugins"}])
            self.assertTrue(
                self.llamar("session", action="close", session_id=sid, timeout=5)["expired"]
            )
            self.assertEqual(len(self.sim.sesiones), 1)

    def test_respuesta_de_otra_secuencia_invalida_el_proceso(self):
        from xedit_bridge import fsx

        sid = self.abrir()
        original = fsx.read

        def cambiar(path):
            datos = original(path)
            if path.name == "out1.json":
                datos["nonce"] = "otra"
            return datos

        with patch.object(fsx, "read", side_effect=cambiar):
            self.llamar("batch_read", False, session_id=sid, requests=[{"op": "plugins"}])
        self.assertTrue(self.server.reader.done.wait(4))

    def test_la_sesion_se_supervisa_entre_hilos_del_protocolo(self):
        def pedido(nombre, **args):
            mensaje = self.server.call("xedit_" + nombre, args)
            self.assertFalse(mensaje["isError"], mensaje)
            return mensaje["structuredContent"]["untrusted_data"]

        sid = pedido("session", action="open", timeout=5)["session_id"]
        datos = pedido(
            "batch_read",
            session_id=sid,
            requests=[{"op": "element", "ident": "IronSword", "path": DANO}],
        )
        self.assertEqual(datos["results"][0]["value"], "9")
        self.assertTrue(pedido("session", action="close", session_id=sid)["integrity_verified"])
