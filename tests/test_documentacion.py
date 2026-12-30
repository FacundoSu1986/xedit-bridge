"""Los ejemplos de la documentación tienen que funcionar tal como están escritos."""

import importlib
import json
import re
import shlex
import unittest
from pathlib import Path

from xedit_bridge import __version__, authoring, cli, mcp_server

ROOT = Path(__file__).resolve().parents[1]
GUIAS = ("README.md", "docs/PARCHES.md", "docs/CONTROL_IA.md", "docs/PRUEBAS.md")


def bloques(texto, lenguaje):
    return re.findall(rf"```{lenguaje}\n(.*?)```", texto, re.S)


class Documentacion(unittest.TestCase):
    def setUp(self):
        self.textos = {n: (ROOT / n).read_text(encoding="utf-8") for n in GUIAS}

    def test_los_comandos_se_pueden_ejecutar(self):
        vistos = set()
        for nombre, texto in self.textos.items():
            for linea in "\n".join(bloques(texto, "powershell")).splitlines():
                partes = shlex.split(linea.split(" #")[0].replace("\\", "/"))
                if "bridge.py" not in partes or "-I" not in partes:
                    continue
                argumentos = partes[partes.index("bridge.py") + 1 :]
                if argumentos == ["--version"]:
                    continue
                with self.subTest(guia=nombre, linea=linea):
                    vistos.add(cli.build_parser().parse_args(argumentos).cmd)
        self.assertGreater(len(vistos), 15)

    def test_el_plan_de_ejemplo_es_valido(self):
        texto = self.textos["docs/PARCHES.md"]
        planes = [json.loads(b) for b in bloques(texto, "json")]
        self.assertTrue(planes)
        for plan in planes:
            authoring.compile_plan(plan)
        ejemplos = [json.loads(e) for e in re.findall(r'`(\{"(?:action|path)".*?\})` \|', texto)]
        self.assertEqual({e.get("action", "set") for e in ejemplos}, set(authoring.ACTIONS))
        registro = {"record": "Skyrim.esm:012EB7", "edits": ejemplos}
        authoring.compile_plan({"name": "Prueba", "records": [registro]})

    def test_ejemplos_del_cliente_usando_herramientas_y_argumentos_disponibles(self):
        ejemplos = bloques(self.textos["docs/CONTROL_IA.md"], "json")
        self.assertGreaterEqual(len(ejemplos), 10)
        for contenido in ejemplos:
            llamada = json.loads(contenido)
            nombre = llamada["name"]
            with self.subTest(tool=nombre):
                self.assertEqual(set(llamada), {"name", "arguments"})
                self.assertIn(nombre, {h["name"] for h in mcp_server.TOOLS})
                mcp_server._check_args(nombre, llamada["arguments"])

    def test_las_quince_regresiones_documentadas_tienen_una_prueba_ejecutable(self):
        casos = re.findall(
            r"^\| (\d\d) \|[^|]+\| `(test_\w+)\.(\w+)\.(test_\w+)` \|$",
            self.textos["docs/PRUEBAS.md"],
            re.M,
        )
        self.assertEqual([int(c[0]) for c in casos], list(range(1, 16)))
        for numero, modulo, clase, prueba in casos:
            with self.subTest(caso=numero):
                grupo = getattr(importlib.import_module("tests." + modulo), clase)
                self.assertTrue(issubclass(grupo, unittest.TestCase))
                self.assertIn(prueba, unittest.defaultTestLoader.getTestCaseNames(grupo))

    def test_la_guia_nombra_la_version_y_todas_las_herramientas(self):
        texto = self.textos["README.md"]
        self.assertIn(f"# xEdit Bridge {__version__}", texto)
        tabla = re.findall(r"^\| `(xedit_\w+)` \|", texto, re.M)
        tools = [*mcp_server.TOOLS, *mcp_server.WRITE_TOOLS, mcp_server.REFRESH_TOOL]
        self.assertEqual(sorted(tabla), sorted(t["name"] for t in tools))


if __name__ == "__main__":
    unittest.main()
