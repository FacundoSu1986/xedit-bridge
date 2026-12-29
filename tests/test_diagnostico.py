"""Prueba el diagnóstico con la CLI del repo, JVCL y el modelo en lugar de Win32."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import diagnostico
from tests.simulador.ejecutar import host
from tests.simulador.puente import Simulacion
from tests.test_authoring import mundo
from xedit_bridge import (
    admission,
    authoring,
    cli,
    config,
    labgate,
    locks,
    native,
    runner,
)


def prueba():
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        cfg = config.Config(root / "root", {})
        cfg.root.mkdir()
        sim = Simulacion(cfg)
        modelo = mundo()
        for f in modelo.archivos:
            for r in f.registros:
                if r.hijo("FULL") is not None:
                    r.hijo("FULL").v = "Espada de hierro"
        data = root / "Data"
        modelo.escribir(data)
        historico = {}

        def consultar(*args):
            f = io.StringIO()
            with redirect_stdout(f):
                rc = cli.main([*args, "--json"])
            valor = json.loads(f.getvalue())
            assert rc == 0, valor
            valor = valor if args[0] in ("status", "patch") else valor["data"]
            historico[args[0]] = valor
            return valor

        with (
            patch.object(config, "load", return_value=cfg),
            patch.object(locks.ProcessMutex, "acquire", return_value=True),
            patch.object(labgate, "check_product"),
            patch.object(labgate, "check_admitted"),
            patch.object(runner.Bridge, "run", side_effect=sim.run),
            patch.object(native, "check", side_effect=sim.check),
        ):
            admission.admit_snapshot(None, None, cfg, data_dir=data, language="english")
            assert authoring.settings(cfg) is None
            resultado = diagnostico.ejecutar(consultar, data, None, "Armas.esp")
            assert resultado["resultado"] == "OK"
            assert authoring.settings(cfg) is None
            assert not (cfg.root / authoring.LEDGER).exists()
            resultado.pop("snapshot_id")
            resultado.pop("duracion_segundos")
            fallos = []
            for llamada, mutacion in [
                ("snapshot", {"order_matches": False}),
                ("capabilities", {"snapshot_id": "f" * 16}),
                ("resolve", {"resolved": {"record_key": "Otra.esp:000800"}}),
                ("schema", {"engine_observed": False}),
                ("compare", {"same_record": False}),
                ("dependencies", {"snapshot_id": "f" * 16}),
                ("batch-read", {"complete": False}),
                (
                    "snapshot",
                    {
                        "snapshot": {
                            **historico["snapshot"]["snapshot"],
                            "instance": str(root / "otro"),
                        }
                    },
                ),
                ("conflict", {"winner_file": "Ligero.esp"}),
                ("patch", {"snapshot_id": "0" * 16}),
                (
                    "patch",
                    {
                        "stages": {
                            **historico["patch"]["stages"],
                            "native_check": {"ok": True, "clean": False},
                        }
                    },
                ),
                (
                    "patch",
                    {"records": [{**historico["patch"]["records"][0], "changes": []}]},
                ),
            ]:

                def variante(*a, llamada=llamada, mutacion=mutacion):
                    original = historico[a[0]]
                    return {**original, **mutacion} if a[0] == llamada else original

                try:
                    diagnostico.ejecutar(variante, data, None, "Armas.esp")
                except ValueError as e:
                    fallos.append(str(e))
                else:
                    raise AssertionError(llamada)
            return {
                "entorno": "CLI del repo en Linux, Data sintético, ejecución y chequeo simulados",
                "caso_valido": resultado,
                "respuestas_alteradas_rechazadas": fallos,
            }


@unittest.skipUnless(host(), "Requiere intérprete")
class Diagnostico(unittest.TestCase):
    def test_realiza_un_ensayo_completo_por_consola_y_rechaza_falsos_positivos(self):
        datos = prueba()
        self.assertFalse(datos["caso_valido"]["publicacion_solicitada"])
        self.assertEqual(len(datos["respuestas_alteradas_rechazadas"]), 12)


if __name__ == "__main__":
    print(json.dumps(prueba(), ensure_ascii=False, indent=2))
