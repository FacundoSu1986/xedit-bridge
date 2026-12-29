"""Datos observados, restricciones por versión y referencias de objetos colocados."""

import tempfile
import unittest
from pathlib import Path

from tests.simulador.ejecutar import host
from tests.simulador.puente import perfil, simulado
from tests.test_authoring import cambio, plan
from tests.test_lectura_ampliada import anidados
from xedit_bridge import authoring, ops, schema
from xedit_bridge.config import Config


class Familias(unittest.TestCase):
    def test_la_firma_define_tipo_ancho_y_destinos_de_la_misma_ruta(self):
        ruta = r"Leveled List Entries\[35]\LVLO - Base Data\Level"
        for firma, minimo, maximo, destino in [
            ("LVLI", 0, 65535, "WEAP"),
            ("LVLN", -32768, 32767, "NPC_"),
            ("LVSP", 0, 65535, "SPEL"),
        ]:
            with self.subTest(firma=firma):
                campo = schema.constraints(firma, ruta)
                self.assertEqual((campo["minimum"], campo["maximum"]), (minimo, maximo))
                ref = schema.constraints(firma, ruta[:-5] + "Reference")
                self.assertIn(destino, ref["targets"])
                self.assertFalse(campo["engine_observed"])
        self.assertEqual(
            schema.constraints("COBJ", r"Items\[1]\CNTO - Item\Count")["maximum"], 2**31 - 1
        )
        self.assertIn("KYWD", schema.constraints("COBJ", "BNAM")["targets"])

    def test_no_atribuir_una_regla_a_un_campo_desconocido(self):
        self.assertIsNone(schema.constraints("INFO", r"Responses\[0]\COSA"))
        self.assertIsNone(schema.constraints("WEAP", r"DNAM\Rumble - Invented"))
        self.assertNotEqual(schema.canonical("Rumble - Left"), schema.canonical("Rumble - Right"))
        self.assertEqual(schema.constraints("WEAP", r"DNAM - Data\Speed")["kind"], "float")


@unittest.skipUnless(host(), "Requiere intérprete")
class Observacion(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve(), {})
        m = anidados()
        colocado = m.por_nombre("Armas.esp").propio(("Skyrim.esm", 0x2000))
        colocado.agregar("NAME").v = ("Skyrim.esm", 0x12EB7)
        self.prof = perfil(self.cfg, m)
        self.enterContext(simulado(self.cfg, self.prof))
        self.api = ops.Ops(self.cfg)

    def test_registro_extiende_metadatos_y_maestros_sin_cambiar_la_version(self):
        res = self.api.record("Skyrim.esm:002000", plugin="Armas.esp")
        self.assertTrue(res.ok, res.errors)
        registro = res.data["record"][0]
        self.assertEqual(registro["base_record"]["record_key"], "Skyrim.esm:012EB7")
        self.assertEqual(registro["base_record"]["winner_file"], "Armas.esp")
        self.assertEqual(registro["parents"][0]["sig"], "CELL")
        self.assertEqual(registro["form_version"], 44)
        self.assertFalse(registro["initially_disabled"])
        self.assertFalse(registro["persistent"])
        self.assertFalse(registro["visible_when_distant"])
        self.assertFalse(registro["is_master_record"])
        self.assertIn("Skyrim.esm", registro["required_masters"])
        self.assertTrue(registro["wins"])
        self.assertFalse(registro["deleted"])

    def test_cobertura_parcial_para_dialogos_actores_objetos_y_mundo(self):
        for sig, ruta, tipo in [
            ("ACHR", "NAME", "reference"),
            ("REFR", r"DATA\Position\X", "float"),
            ("CELL", r"XCLC\Y", "integer"),
            ("WRLD", "NAM2", "reference"),
            ("DIAL", "QNAM", "reference"),
            ("INFO", r"Responses\[]\NAM1", "localized_string"),
            ("NPC_", r"ACBS\Template Flags", "flags"),
            ("ARMO", "DNAM", "scaled_integer"),
        ]:
            with self.subTest(firma=sig, ruta=ruta):
                r = self.api.schema(signature=sig)
                self.assertTrue(r.ok, r.errors)
                self.assertFalse(r.data["constraints_complete"])
                self.assertTrue(r.data["definitions"][0]["engine_observed"])
                dato = r.data["known_fields"][ruta]
                self.assertEqual(dato["kind"], tipo)
                self.assertFalse(dato["engine_observed"])
                self.assertIn(".pas#L", dato["source"])

    def test_el_rango_documentado_tambien_se_comprueba_si_el_motor_simulado_no_lo_limita(self):
        for pedido in (
            cambio(valor=65536),
            cambio(valor=-1),
            {
                "record": "LItemSword",
                "edits": [
                    {
                        "action": "add",
                        "path": "Leveled List Entries",
                        "fields": {
                            r"LVLO\Level": 1,
                            r"LVLO\Reference": {"ref": "IronSword"},
                            r"LVLO\Count": 65536,
                        },
                    }
                ],
            },
        ):
            with self.subTest(pedido=pedido):
                resultado = authoring.build(self.cfg, plan(pedido), preview=True)
                self.assertFalse(resultado["ok"])
                self.assertIn("range", " ".join(resultado["errors"]))
