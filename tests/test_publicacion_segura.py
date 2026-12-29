"""Regresiones de publicación sobre archivos temporales y el motor simulado."""

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import cambio, mundo, plan
from xedit_bridge import authoring, fsx, locks, publication
from xedit_bridge.config import Config


@unittest.skipUnless(host(), "Requiere el intérprete compilado (ver tests/simulador)")
class PublicacionSegura(unittest.TestCase):
    def setUp(self):
        raiz = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = Config(raiz / "root", {})
        self.cfg.root.mkdir()
        self.destino = raiz / "salida" / "Prueba.esp"
        authoring.enable(self.cfg, self.destino.parent, allow_replace=True)
        self.enterContext(simulado(self.cfg, perfil(self.cfg, mundo())))

    def test_la_limpieza_no_debe_intercalarse_entre_sesiones_de_la_misma_validacion(self):
        ocupada = []

        def observar(etapa):
            if etapa == "verify":
                carpeta = next((self.cfg.work_dir / "patches").glob("*/Data")).parent
                hilo = threading.Thread(target=lambda: ocupada.append(locks.busy(carpeta)))
                hilo.start()
                hilo.join(timeout=5)

        informe = authoring.build(self.cfg, plan(cambio()), preview=True, progress=observar)
        self.assertTrue(informe["ok"], informe["errors"])
        self.assertEqual(ocupada, [True])
        self.assertFalse(locks.busy(Path(informe["report_path"]).parent))

    def test_reemplazo_respeta_edicion_externa_durante_la_verificacion(self):
        inicial = authoring.build(self.cfg, plan(cambio()))
        self.assertTrue(inicial["ok"], inicial["errors"])
        editado = self.destino.read_bytes() + b"otra edicion local"

        def editar(etapa):
            if etapa == "publish":
                self.destino.write_bytes(editado)

        informe = authoring.build(self.cfg, plan(cambio(valor=13)), replace=True, progress=editar)
        self.assertFalse(informe["ok"])
        self.assertEqual(self.destino.read_bytes(), editado)

    def test_revocar_permiso_detiene_la_publicacion_en_curso(self):
        def revocar(etapa):
            if etapa == "verify":
                authoring.disable(self.cfg)

        informe = authoring.build(self.cfg, plan(cambio()), progress=revocar)
        self.assertIsNone(authoring.settings(self.cfg))
        self.assertFalse(informe["ok"])
        self.assertFalse(self.destino.exists())

    def test_fallo_del_registro_revierte_la_creacion_y_permite_reintentar(self):
        guardar = fsx.replace

        def registrar(ruta, datos):
            if ruta == self.cfg.root / authoring.LEDGER:
                raise OSError("fallo inducido en el registro de parches")
            return guardar(ruta, datos)

        pedido = plan(cambio())
        with patch.object(fsx, "replace", side_effect=registrar):
            informe = authoring.build(self.cfg, pedido)
        self.assertFalse(informe["ok"])
        self.assertIn("fallo inducido", " ".join(informe["errors"]))
        self.assertFalse(self.destino.exists())
        reintento = authoring.build(self.cfg, pedido)
        self.assertTrue(reintento["ok"], reintento["errors"])
        self.assertEqual(fsx.sha(self.destino), reintento["patch"]["sha256"])

    def test_rehacer_admite_altas_al_final_y_rechaza_intercambiar_formids(self):
        fuego = {"op": "new", "signature": "KYWD", "editor_id": "EquipoFuego", "key": "fuego"}
        hielo = {"op": "new", "signature": "KYWD", "editor_id": "EquipoHielo", "key": "hielo"}
        inicial = authoring.build(self.cfg, plan(fuego))
        self.assertTrue(inicial["ok"], inicial["errors"])

        # El parche aún no está activo en la captura. Su numeración ya se publicó.
        ampliado = authoring.build(self.cfg, plan(fuego, hielo), replace=True)
        self.assertTrue(ampliado["ok"], ampliado["errors"])
        self.assertEqual(ampliado["records"][0]["record"], inicial["records"][0]["record"])
        vigente = self.destino.read_bytes()
        invertido = authoring.build(self.cfg, plan(hielo, fuego), replace=True)
        self.assertFalse(invertido["ok"])
        self.assertEqual(self.destino.read_bytes(), vigente)

    def test_corte_tras_instalar_esp_reconcilia_sin_reescribir(self):
        guardar = fsx.replace

        def interrumpir(path, value):
            if path.name == authoring.LEDGER:
                raise KeyboardInterrupt
            guardar(path, value)

        with (
            patch.object(fsx, "replace", side_effect=interrumpir),
            self.assertRaises(KeyboardInterrupt),
        ):
            authoring.build(self.cfg, plan(cambio()))
        antes = fsx.signature(self.destino)
        publication.recover(self.cfg)
        publication.recover(self.cfg)
        self.assertEqual(fsx.signature(self.destino), antes)
        self.assertEqual(
            publication.published(self.cfg, self.destino)["sha256"], fsx.sha(self.destino)
        )
        self.assertFalse((self.cfg.root / publication.PENDING).exists())

    def test_corte_despues_de_apartar_el_anterior_lo_restablece(self):
        anterior = authoring.build(self.cfg, plan(cambio()))
        with (
            patch.object(publication, "publish", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            authoring.build(self.cfg, plan(cambio(valor=20)), replace=True)
        publication.recover(self.cfg)
        self.assertEqual(anterior["patch"]["sha256"], fsx.sha(self.destino))
        self.assertEqual(list(self.destino.parent.iterdir()), [self.destino])

    def test_un_error_posterior_a_la_escritura_del_registro_conserva_el_esp(self):
        guardar = fsx.replace

        def tardio(path, datos):
            guardar(path, datos)
            if path.name == authoring.LEDGER:
                raise OSError("fallo posterior al cambio atómico")

        with patch.object(fsx, "replace", side_effect=tardio):
            informe = authoring.build(self.cfg, plan(cambio()))
        self.assertTrue(informe["ok"], informe.get("errors"))
        publication.recover(self.cfg)
        self.assertEqual(
            fsx.sha(self.destino), publication.ledger(self.cfg)["prueba.esp"]["sha256"]
        )

    def test_un_fallo_de_registro_en_reemplazo_deja_la_version_anterior(self):
        anterior = authoring.build(self.cfg, plan(cambio()))
        guardar = fsx.replace

        def fallo(path, value):
            if path.name == authoring.LEDGER:
                raise OSError("disco lleno")
            guardar(path, value)

        with patch.object(fsx, "replace", side_effect=fallo):
            informe = authoring.build(self.cfg, plan(cambio(valor=20)), replace=True)
        self.assertFalse(informe["ok"])
        self.assertEqual(anterior["patch"]["sha256"], fsx.sha(self.destino))
        self.assertEqual(list(self.destino.parent.iterdir()), [self.destino])

    def test_rehabilitar_el_mismo_directorio_no_revalida_un_trabajo_anterior(self):
        def renovar(etapa):
            if etapa == "publish":
                authoring.disable(self.cfg)
                authoring.enable(self.cfg, self.destino.parent, allow_replace=True)

        self.assertFalse(authoring.build(self.cfg, plan(cambio()), progress=renovar)["ok"])
        self.assertFalse(self.destino.exists())

    def test_reemplazo_necesita_su_propio_permiso(self):
        authoring.enable(self.cfg, self.destino.parent)
        self.assertTrue(authoring.build(self.cfg, plan(cambio()))["ok"])
        self.assertFalse(authoring.build(self.cfg, plan(cambio(valor=20)), replace=True)["ok"])

    def test_registro_identico_en_otra_carpeta_no_da_permiso(self):
        self.assertTrue(authoring.build(self.cfg, plan(cambio()))["ok"])
        otro = self.destino.parent.parent / "otro" / self.destino.name
        otro.parent.mkdir()
        otro.write_bytes(self.destino.read_bytes())
        self.assertIsNone(publication.published(self.cfg, otro))
        with self.assertRaises(ValueError):
            authoring.enable(self.cfg, otro.parent)


if __name__ == "__main__":
    unittest.main()
