"""Los ejemplos de la documentación tienen que funcionar tal como están escritos."""

import json
import re
import shlex
import unittest
from pathlib import Path

from xedit_bridge import __version__, authoring, cli, mcp_server

ROOT = Path(__file__).resolve().parents[1]
GUIAS = ("README.md", "docs/PARCHES.md")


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
        self.assertEqual(
            {e.get("action", "set") for e in ejemplos}, {"set", "flags", "add", "remove", "copy"}
        )
        registro = {"record": "Skyrim.esm:012EB7", "edits": ejemplos}
        authoring.compile_plan({"name": "Prueba", "records": [registro]})

    def test_la_guia_nombra_la_version_y_todas_las_herramientas(self):
        texto = self.textos["README.md"]
        self.assertIn(f"# xEdit Bridge {__version__}", texto)
        tabla = re.findall(r"^\| `(xedit_\w+)` \|", texto, re.M)
        tools = [*mcp_server.TOOLS, *mcp_server.WRITE_TOOLS, mcp_server.REFRESH_TOOL]
        self.assertEqual(sorted(tabla), sorted(t["name"] for t in tools))


if __name__ == "__main__":
    unittest.main()
