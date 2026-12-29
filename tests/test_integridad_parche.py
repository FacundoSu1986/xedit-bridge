"""Regresiones de integridad de los parches frente a resultados ambiguos del motor."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.simulador.ejecutar import host
from tests.simulador.modelo import Elemento, Modelo
from tests.simulador.puente import Simulacion, perfil, simulado
from tests.test_authoring import DANO, cambio, mundo, plan
from xedit_bridge import authoring
from xedit_bridge.config import Config


class Diferencias(unittest.TestCase):
    def test_permutar_condiciones_si_cambia_el_registro(self):
        def condiciones(*funciones):
            return [{"p": rf"Conditions\[{i}]\Function", "v": fn} for i, fn in enumerate(funciones)]

        antes = condiciones("GetLevel", "GetIsID")
        despues = condiciones("GetIsID", "GetLevel")
        self.assertTrue(authoring.changes(antes, despues))


@unittest.skipUnless(host(), "Requiere el intérprete compilado (ver tests/simulador)")
class IntegridadParche(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raiz = Path(tmp.name).resolve()
        self.cfg = Config(self.raiz / "root", {})
        self.cfg.root.mkdir()
        self.salida = self.raiz / "salida"
        authoring.enable(self.cfg, self.salida)
        self.modelo = mundo()

    def crear(self, *registros, alterar=None, preview=False):
        with simulado(self.cfg, perfil(self.cfg, self.modelo)) as sim:
            sim.alterar = alterar
            return authoring.build(self.cfg, plan(*registros), preview=preview)

    def rechazado(self, informe):
        self.assertFalse(informe["ok"])
        self.assertTrue(informe["errors"])
        self.assertFalse((self.salida / "Prueba.esp").exists())

    def test_restaurar_una_fuente_compara_y_carga_despues_del_ganador(self):
        informe = self.crear({"record": "Skyrim.esm:012EB7", "from": "Skyrim.esm"})
        self.assertTrue(informe["ok"], informe["errors"])
        carpeta = self.raiz / "prueba"
        orden = self.modelo.escribir(carpeta)
        (carpeta / "Prueba.esp").write_bytes((self.salida / "Prueba.esp").read_bytes())
        orden.insert(orden.index(informe["must_load_after"][-1]) + 1, "Prueba.esp")
        ganador = Modelo.desde(carpeta, orden).cadena(("Skyrim.esm", 0x12EB7))[-1]
        self.assertEqual((ganador.archivo.nombre, ganador.ruta(DANO).v), ("Prueba.esp", 7))
        self.assertIn({"path": DANO, "before": "9", "after": "7"}, informe["records"][0]["changes"])

    def romper_referencia(self):
        espada = self.modelo.por_nombre("Armas.esp").registros[0]
        espada.hijo("KWDA").hijos[0].v = ("Skyrim.esm", 0x777777)

    def test_el_error_de_la_espada_no_autoriza_un_error_identico_en_la_daga(self):
        self.romper_referencia()
        daga = {
            "record": "Daga",
            "edits": [{"action": "copy", "path": "KWDA", "record": "IronSword"}],
        }
        self.rechazado(self.crear(daga, preview=True))
        self.rechazado(self.crear(cambio(), daga))

    def test_un_registro_nuevo_no_hereda_los_errores_de_su_modelo(self):
        self.romper_referencia()
        self.rechazado(self.crear({"op": "copy", "record": "IronSword", "editor_id": "Nueva"}))

    def test_no_se_publica_un_parche_que_perdio_la_marca_esl(self):
        def sin_esl(crudo):
            flags = int.from_bytes(crudo[8:12], "little")
            self.assertTrue(flags & 0x200)
            return crudo[:8] + (flags & ~0x200).to_bytes(4, "little") + crudo[12:]

        self.rechazado(self.crear(cambio(), alterar=sin_esl))

    def test_no_se_renombra_un_override_por_ruta_o_indice(self):
        for ruta in ("EDID - Editor ID", "EDID", "[1]"):
            with self.subTest(ruta=ruta):
                self.rechazado(self.crear(cambio(ruta, "OtroNombre"), preview=True))

    def test_un_nulo_no_puede_convertirse_en_cero_en_un_entero(self):
        self.rechazado(self.crear(cambio(DANO, None)))

    def test_no_se_aceptan_dos_asignaciones_contradictorias_al_mismo_campo(self):
        registro = cambio(valor=12)
        registro["edits"].append({"path": DANO, "value": 15})
        self.rechazado(self.crear(registro))

    def test_una_edicion_omitida_por_el_motor_invalida_el_plan(self):
        original = Simulacion.run

        def incompleto(sim, *args, **kw):
            resultado = original(sim, *args, **kw)
            if kw.get("files"):
                resultado.data["records"][0]["edits"] = []
            return resultado

        with patch.object(Simulacion, "run", incompleto):
            self.rechazado(self.crear(cambio()))

    def test_un_entero_requiere_el_valor_exacto_sin_tolerancia_ni_alias_de_enum(self):
        original = Elemento.poner

        def poner(e, texto):
            original(e, texto)
            if e.nombre == "Value" and texto == "100000":
                e.v = guardado

        with patch.object(Elemento, "poner", poner):
            for guardado in (100001, "Otro texto"):
                with self.subTest(guardado=guardado):
                    self.rechazado(
                        self.crear(cambio("DATA - Game Data\\Value", 100000), preview=True)
                    )

    def test_no_se_reutiliza_un_antecedente_para_dos_rutas_del_log(self):
        from tests.test_native import con_lineas
        from xedit_bridge import native

        self.romper_referencia()
        datos = native.parse_log(
            con_lineas(
                "IronSword [WEAP:00012EB7]",
                r"    WEAP \ KWDA - Keywords \ Keyword -> Could not be resolved",
                "Daga [WEAP:01000800]",
                r"    WEAP \ TNAM - Attack Fail Sound -> Could not be resolved",
                errores=2,
            ),
            "Prueba.esp",
            2,
        )
        self.assertTrue(datos["check_complete"])
        self.assertFalse(datos["clean"])
        datos["prospective_integrity"] = "PASS"
        original = Simulacion.check

        def leer_log(sim, *args, **kw):
            informe = original(sim, *args, **kw)
            informe.data = datos
            return informe

        with patch.object(Simulacion, "check", leer_log):
            self.rechazado(self.crear(cambio(), cambio(registro="Daga")))

    def test_un_error_previo_no_cubre_otro_destino_en_la_misma_ruta(self):
        self.romper_referencia()
        daga = self.modelo.por_nombre("Ultimo.esp").registros[0]
        daga.hijo("KWDA").hijos[0].v = ("Skyrim.esm", 0x777776)
        self.rechazado(
            self.crear(
                {
                    "record": "IronSword",
                    "edits": [{"action": "copy", "path": "KWDA", "record": "Daga"}],
                }
            )
        )

    def test_verificacion_exige_identidad_orden_y_arbol_completos(self):
        original = Simulacion.run

        def corrupto(sim, *args, **kw):
            resultado = original(sim, *args, **kw)
            if not kw.get("files"):
                editar(resultado.data)
            return resultado

        with patch.object(Simulacion, "run", corrupto):
            for editar in (
                lambda datos: datos.update(tree_truncated=True),
                lambda datos: datos.update(patch_masters=["Otro.esm"]),
                lambda datos: datos["records"][0].update(sig="MISC"),
                lambda datos: datos["records"][0].update(edid="Distinto"),
                lambda datos: datos.update(loaded_order=["Skyrim.esm", "Prueba.esp"]),
            ):
                with self.subTest(cambio=editar):
                    self.rechazado(self.crear(cambio(), preview=True))

    def test_ediciones_que_cambian_otros_campos_del_mismo_grupo_fallan(self):
        original = Elemento.poner

        def cambiar_dos(e, dato):
            original(e, dato)
            if e.nombre == "Damage":
                e.padre.hijo("Weight").v = 50

        with patch.object(Elemento, "poner", cambiar_dos):
            self.rechazado(self.crear(cambio()))

    def test_rechaza_ediciones_que_se_pisan_por_alias(self):
        registro = cambio(valor=12)
        registro["edits"].append({"path": r"DATA\Damage", "value": 13})
        self.rechazado(self.crear(registro))

    def test_los_valores_tipados_se_conservan_al_reabrir(self):
        prueba = {
            "record": "IronSword",
            "edits": [
                {"path": r"DNAM\Animation Type", "value": 1},
                {"path": r"DNAM\Speed", "value": 1.234567},
            ],
        }
        informe = self.crear(prueba, preview=True)
        self.assertTrue(informe["ok"], informe["errors"])

    def test_cambio_de_espacios_en_texto_tambien_se_verifica(self):
        def alterar(crudo):
            return crudo.replace(b"Dos  espacios", b"Dos espacios")

        self.rechazado(self.crear(cambio("FULL", "Dos  espacios"), alterar=alterar))
