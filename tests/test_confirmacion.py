"""Dos fases de MCP, con el programa Pascal real y archivos privados temporales."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import cambio, mundo, plan
from xedit_bridge import admission, authoring, config, fsx, mcp_server, publication


def solicitud(vista):
    return {
        k: vista[k]
        for k in (
            "preview_id",
            "snapshot_id",
            "artifact_sha256",
            "expected_target_sha256",
            "review_token",
        )
    } | {"idempotency_key": "mi-primer-envio"}


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Confirmacion(unittest.TestCase):
    def setUp(self):
        raiz = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = config.Config(raiz / "root", {})
        self.cfg.root.mkdir()
        self.destino = raiz / "mod" / "Prueba.esp"
        self.prof = perfil(self.cfg, mundo())
        self.sim = self.enterContext(simulado(self.cfg, self.prof))
        self.enterContext(patch.object(config, "load", return_value=self.cfg))
        self.servidor = mcp_server.Server()
        self.plan = plan(cambio())
        authoring.enable(self.cfg, self.destino.parent)

    def ejecutar(self, nombre, argumentos, ok=True):
        respuesta = self.servidor.dispatch(nombre, argumentos)
        datos = json.loads(respuesta["content"][0]["text"])
        self.assertEqual(respuesta["structuredContent"], datos)
        self.assertEqual(not respuesta["isError"], ok, str(datos)[:1500])
        if not ok:
            self.assertIn("error_code", datos)
            return datos
        return datos["untrusted_data"]

    def vista(self, **extra):
        return self.ejecutar("xedit_patch_preview", {**self.plan, **extra})

    def test_creacion_directa_no_publica(self):
        for n in ("xedit_patch_create", "xedit_patch_commit"):
            self.ejecutar(n, self.plan, False)
        self.assertFalse(self.destino.exists())
        self.assertEqual(self.sim.sesiones, [])

    def test_el_ensayo_funciona_sin_escritura_y_no_asciende_con_un_permiso_posterior(self):
        authoring.disable(self.cfg)
        vista = self.vista()
        self.assertFalse(vista["publishable"])
        authoring.enable(self.cfg, self.destino.parent)
        self.ejecutar("xedit_patch_commit", solicitud(vista), False)
        self.assertFalse(self.destino.exists())

    def test_mismos_bytes_y_reintento_tras_reiniciar_sin_otra_sesion(self):
        vista = self.vista()
        self.assertEqual(vista["snapshot_id"], self.prof.snapshot_id)
        self.assertIsNone(vista["expected_target_sha256"])
        peticion = solicitud(vista)
        self.assertFalse(self.destino.exists())
        n = len(self.sim.sesiones)
        entrega = self.ejecutar("xedit_patch_commit", peticion)
        self.assertEqual(fsx.sha(self.destino), vista["artifact_sha256"])
        firma = fsx.signature(self.destino)
        self.servidor = mcp_server.Server()
        otra = self.ejecutar("xedit_patch_create", peticion)
        self.assertEqual(entrega["patch"], otra["patch"])
        self.assertTrue(otra["replayed"])
        self.assertEqual(fsx.signature(self.destino), firma)
        self.assertEqual(len(self.sim.sesiones), n)
        self.destino.write_bytes(b"cambio local")
        self.ejecutar("xedit_patch_commit", peticion, False)
        self.assertEqual(self.destino.read_bytes(), b"cambio local")

    def test_no_hereda_el_permiso_una_carpeta_que_reutiliza_el_nombre(self):
        vista = self.vista()
        carpeta = self.destino.parent
        carpeta.rename(carpeta.with_name("salida_anterior"))
        carpeta.mkdir()
        self.ejecutar("xedit_patch_commit", solicitud(vista), False)
        self.assertFalse(self.destino.exists())
        self.assertFalse(self.cfg.status()["ai_writing"]["enabled"])

    def test_si_aparece_un_mod_ajeno_se_detiene_la_publicacion(self):
        vista = self.vista()
        ajeno = self.destino.with_name("Ajeno.esp")
        ajeno.write_bytes(b"intacto")
        self.ejecutar("xedit_patch_commit", solicitud(vista), False)
        self.assertFalse(self.destino.exists())
        self.assertEqual(ajeno.read_bytes(), b"intacto")

    def test_confirmacion_rechaza_reemplazo_no_booleano_y_captura_nula(self):
        for extra in ({"replace": "false"}, {"replace": None}, {"snapshot_id": None}):
            with self.subTest(extra=extra):
                self.ejecutar("xedit_patch_preview", dict(self.plan, **extra), False)
        self.assertEqual(len(self.sim.sesiones), 0)

    def test_no_acepta_meta_reescrita_como_si_fuera_otra_captura(self):
        vista = self.vista()
        ruta = Path(vista["report_path"]).with_name("review.json")
        estado = fsx.read(ruta)
        estado["meta"]["snapshot_id"] = "1" * 16
        fsx.replace(ruta, estado)
        self.ejecutar("xedit_patch_details", {"preview_id": vista["preview_id"]}, False)

    def test_otra_captura_invalida_la_vista(self):
        peticion = solicitud(self.vista())
        with patch.object(admission, "snapshot_for", return_value=perfil(self.cfg, mundo())):
            self.ejecutar("xedit_patch_commit", peticion, False)
        self.assertFalse(self.destino.exists())

    def test_identidad_de_cada_dato_del_pedido_es_obligatoria(self):
        peticion = solicitud(self.vista())
        for k in peticion:
            with self.subTest(k=k):
                self.ejecutar(
                    "xedit_patch_commit", {i: v for i, v in peticion.items() if i != k}, False
                )
                self.ejecutar(
                    "xedit_patch_commit",
                    {**peticion, k: "0" * 64 if k != "idempotency_key" else "../otro"},
                    False,
                )
                self.assertFalse(self.destino.exists())

    def test_manifiesto_plan_informe_y_artefacto_deben_conservarse(self):
        vista = self.vista()
        root = Path(vista["report_path"]).parent
        for p in (
            self.prof.data_path.parent / "manifest.json",
            root / "plan.json",
            root / "report.json",
            root / "written.esp",
            root / "review.json",
        ):
            with self.subTest(archivo=p.name):
                original = p.read_bytes()
                p.write_bytes(original + b" ")
                self.ejecutar("xedit_patch_commit", solicitud(vista), False)
                self.assertFalse(self.destino.exists())
                p.write_bytes(original)

    def test_cambiar_el_permiso_o_esperar_hasta_vencimiento_bloquea(self):
        peticion = solicitud(self.vista())
        with patch("time.time", return_value=time.time() + 86400):
            self.ejecutar("xedit_patch_commit", peticion, False)
        authoring.enable(self.cfg, self.destino.parent)
        self.ejecutar("xedit_patch_commit", peticion, False)
        self.assertFalse(self.destino.exists())

    def test_reemplazo_pide_huella_del_anterior_y_clave_unica(self):
        authoring.enable(self.cfg, self.destino.parent, allow_replace=True)
        original = self.vista()
        self.ejecutar("xedit_patch_commit", solicitud(original))
        vista = self.vista(records=[cambio(valor=18)], replace=True)
        self.assertEqual(vista["expected_target_sha256"], fsx.sha(self.destino))
        self.ejecutar("xedit_patch_commit", solicitud(vista), False)
        peticion = dict(solicitud(vista), idempotency_key="segundo")
        self.ejecutar("xedit_patch_commit", dict(peticion, expected_target_sha256=None), False)
        self.ejecutar("xedit_patch_commit", peticion)
        self.assertEqual(fsx.sha(self.destino), vista["artifact_sha256"])

    def test_destino_externo_durante_la_revision(self):
        peticion = solicitud(self.vista())
        self.destino.write_bytes(b"externo")
        self.ejecutar("xedit_patch_commit", peticion, False)
        self.assertEqual(self.destino.read_bytes(), b"externo")

    def test_aprobacion_local_opcional_queda_ligada_a_la_vista(self):
        from xedit_bridge import review

        authoring.enable(self.cfg, self.destino.parent, approval=True)
        peticion = solicitud(self.vista())
        self.ejecutar("xedit_patch_commit", peticion, False)
        with self.assertRaises(ValueError):
            review.approve(self.cfg, peticion["preview_id"], "0" * 64)
        review.approve(self.cfg, peticion["preview_id"], peticion["review_token"])
        self.ejecutar("xedit_patch_commit", peticion)

    def test_recorte_no_entrega_token_hasta_completar_las_paginas(self):
        valor = "ñ" * 1500 + " FIN"
        pedido = plan(cambio("FULL - Name", valor))
        fallo = self.ejecutar("xedit_patch_preview", pedido, False)
        self.assertEqual(fallo["error_code"], "RESPONSE_TRUNCATED")
        parcial = fallo["untrusted_data"]
        self.assertFalse(parcial["review_complete"])
        self.assertNotIn("review_token", parcial)
        args = {"preview_id": parcial["preview_id"]}
        self.ejecutar("xedit_patch_details", dict(args, cursor="secuencia-falsa"), False)
        texto = ""
        for _ in range(50):
            pagina = self.ejecutar("xedit_patch_details", args)
            texto += pagina["chunk"]
            if pagina["review_complete"]:
                break
            self.assertNotIn("review_token", pagina)
            args["cursor"] = pagina["next_cursor"]
        self.assertTrue(pagina["review_complete"])
        self.assertIn(valor, texto)
        completo = json.loads(texto)
        completo["review_token"] = pagina["review_token"]
        self.ejecutar("xedit_patch_commit", solicitud(completo))

    def test_el_recibo_sobrevive_si_el_proceso_muere_antes_del_historial(self):
        peticion = solicitud(self.vista())
        guardar = fsx.replace

        def interrumpir(path, datos):
            if path.name == publication.LEDGER:
                raise KeyboardInterrupt
            guardar(path, datos)

        with (
            patch.object(fsx, "replace", side_effect=interrumpir),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.ejecutar("xedit_patch_commit", peticion)
        antes = fsx.signature(self.destino)
        self.servidor = mcp_server.Server()
        self.assertTrue(self.ejecutar("xedit_patch_commit", peticion)["replayed"])
        self.assertEqual(fsx.signature(self.destino), antes)
