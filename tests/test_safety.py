"""El saneamiento es común a la consola y las respuestas por MCP."""

import unittest

from xedit_bridge import safety


class TextoExterno(unittest.TestCase):
    def test_quita_controles_de_terminal_direccion_y_sustitutos_aislados(self):
        for control in (
            "\x00",
            "\x1b",
            "\x7f",
            "\x9b",
            "\u200b",
            "\u202e",
            "\u2066",
            "\ufeff",
            "\ud800",
        ):
            with self.subTest(control=repr(control)):
                self.assertEqual(safety.clean_text("un" + control + "o"), "uno")
        self.assertEqual(safety.clean_text("año\tb\r\n"), "año\tb\r\n")

    def test_saneamiento_recursivo_preserva_tipos_y_datos_de_entrada(self):
        datos = {"\u202etexto": ("Caña\x00", [{"x": True, "y": None, "z": 17}])}
        self.assertEqual(
            safety.sanitize(datos), {"texto": ["Caña", [{"x": True, "y": None, "z": 17}]]}
        )
        self.assertIsInstance(datos["\u202etexto"], tuple)
        self.assertEqual(datos["\u202etexto"][0], "Caña\x00")

    def test_dos_claves_que_se_limpian_igual_conservan_todos_los_valores(self):
        largo = "c" * 300
        datos = {"a": 1, "a\u200b": 2, "a#2": 3, largo + "A": 4, largo + "B": 5}
        limpio = safety.sanitize(datos)
        self.assertCountEqual(limpio.values(), datos.values())
        self.assertEqual(limpio["a"], 1)
        self.assertNotIn("\u200b", "".join(limpio))
        self.assertLessEqual(max(map(len, limpio)), safety.KEY_MAX_CHARS)

    def test_el_marcador_tambien_cuenta_para_el_limite_del_campo(self):
        self.assertEqual(safety.clean_text("x" * 20, 20), "x" * 20)
        for limite in (0, 1, 5, 30):
            with self.subTest(limite=limite):
                recorte = safety.clean_text("a" * 100, limite)
                self.assertLessEqual(len(recorte), limite)
                self.assertNotEqual(recorte, "a" * 100)

    def test_presupuesto_compartido_entre_ramas_y_claves(self):
        datos = {"a": ["texto", "uno" * 25], "clave" * 20: "no debe entrar"}
        limpio = safety.sanitize(datos, total_chars=24)
        self.assertEqual(limpio["a"][0], "texto")
        caracteres = sum(map(len, limpio)) + sum(map(len, limpio["a"]))
        self.assertLessEqual(caracteres, 24)
        self.assertNotIn("no debe entrar", str(limpio))
        self.assertEqual(safety.sanitize(["uno", "dos"], total_chars=0), [])

    def test_el_limite_exacto_no_es_truncamiento(self):
        self.assertEqual(
            safety.sanitize(["abc", "def"], max_chars=3, total_chars=6), ["abc", "def"]
        )
