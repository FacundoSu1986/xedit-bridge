"""La copia implícita de padres tampoco debe revertir cambios del perfil."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.modelo import Motor
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import plan
from tests.test_lectura_ampliada import anidados
from xedit_bridge import authoring, publication
from xedit_bridge.config import Config


@unittest.skipUnless(host(), "Requiere el intérprete compilado")
class Contenedores(unittest.TestCase):
    def setUp(self):
        ruta = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cfg = Config(ruta / "root", {})
        self.cfg.root.mkdir()
        self.destino = ruta / "salida" / "Prueba.esp"
        authoring.enable(self.cfg, self.destino.parent)
        m = anidados()
        tema = m.por_nombre("Ultimo.esp").nuevo("DIAL", 0x1333, "Skyrim.esm")
        tema.agregar("FULL").v = "Texto del ganador"
        self.sim = self.enterContext(simulado(self.cfg, perfil(self.cfg, m)))
        self.original = Motor.f_wbcopyelementtofile
        self.entrada = {
            "record": "Skyrim.esm:002003",
            "edits": [{"path": r"Responses\[0]\NAM1", "value": "Saludo"}],
        }

    def construir(self, perder=False):
        copiar = self.original

        def con_padre(motor, r, a, nuevo, profundo):
            if r.firma == "INFO":
                padre = motor.m.buscar(r.contenedores[0])
                copiar(motor, padre, a, False, True)
                if perder:
                    a.propio(padre.identidad).hijo("FULL").v = "Viejo"
            return copiar(motor, r, a, nuevo, profundo)

        with patch.object(Motor, "f_wbcopyelementtofile", con_padre):
            return authoring.build(self.cfg, plan(self.entrada))

    def test_un_padre_implicito_debe_conservar_el_texto_del_ganador(self):
        informe = self.construir(True)
        self.assertFalse(informe["ok"], informe.get("errors"))
        self.assertIn("container", " ".join(informe["errors"]))
        self.assertFalse(self.destino.exists())

    def test_los_padres_que_impactan_en_el_juego_se_verifican_tambien(self):
        informe = self.construir()
        self.assertTrue(informe["ok"], informe.get("errors"))
        esperado = {"Skyrim.esm:002003": "INFO", "Skyrim.esm:001333": "DIAL"}
        self.assertEqual(publication.ledger(self.cfg)["prueba.esp"]["records"], esperado)
        self.assertIn("Ultimo.esp", informe["must_load_after"])
        self.assertEqual(informe["container_records"][0]["previous_winner"], "Ultimo.esp")

    def test_no_admite_cambios_silenciosos_al_copiar_como_nuevo(self):
        copiar = self.original

        def mala_copia(motor, r, a, nuevo, profundo):
            respuesta = copiar(motor, r, a, nuevo, profundo)
            a.registros[-1].ruta(r"DATA\Damage").v = 16
            return respuesta

        with patch.object(Motor, "f_wbcopyelementtofile", mala_copia):
            informe = authoring.build(
                self.cfg, plan({"op": "copy", "record": "IronSword", "editor_id": "EspadaNueva"})
            )
        self.assertFalse(informe["ok"])
        self.assertIn("outside the plan", " ".join(informe["errors"]))
        self.assertFalse(self.destino.exists())

    def test_no_resucitar_un_registro_que_el_ganador_elimina(self):
        m = anidados()
        m.por_nombre("Armas.esp").registros[0].eliminado = True
        with simulado(self.cfg, perfil(self.cfg, m)):
            informe = authoring.build(self.cfg, plan({"record": "IronSword", "from": "Skyrim.esm"}))
        self.assertFalse(informe["ok"])
        self.assertIn("deleted", " ".join(informe["errors"]))
        self.assertFalse(self.destino.exists())
