"""Bridge simulado: mismas sesiones, controles y archivos, con el motor de ``modelo.py``."""

from __future__ import annotations

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from xedit_bridge import admission, labgate, native, pascal, runner
from xedit_bridge.config import Config, Profile
from xedit_bridge.runner import RunResult

from .ejecutar import ejecutar
from .modelo import Archivo, Modelo, Motor


def perfil(cfg: Config, modelo: Modelo, textos: bool = True) -> Profile:
    """Guardar el modelo como un snapshot admitido."""
    identidad = uuid4().hex[:16]
    datos = cfg.root / "snapshots" / identidad / "Data"
    orden = modelo.escribir(datos)
    strings = {}
    if textos:
        (datos / "Strings").mkdir()
        (datos / "Strings" / "skyrim_english.strings").write_bytes(bytes(8))
        strings["skyrim_english.strings"] = labgate.capture(
            datos / "Strings" / "skyrim_english.strings"
        )
    (datos.parent / "manifest.json").write_text(
        json.dumps({"instance": "MO2", "profile": "P", "source": "mo2"}), encoding="utf-8"
    )
    return Profile(
        orden[-1],
        datos,
        orden,
        {n: labgate.capture(datos / n) for n in orden},
        snapshot_id=identidad,
        load_order=orden,
        masters={n: admission.masters(datos / n) for n in orden},
        strings=strings,
        missing_strings=[] if textos else ["Skyrim.esm"],
    )


class Simulacion:
    """Reemplaza el proceso de SSEEdit; todo lo demás es el código real."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.sesiones: list[Modelo] = []
        self.alterar = None  # función(bytes) -> bytes sobre el parche escrito

    def run(
        self,
        body,
        profile,
        timeout=None,
        *,
        gate=None,
        kill_after_sentinel=False,
        files=None,
        prelude="",
        cache=None,
    ) -> RunResult:
        session = self.cfg.work_dir / "runs" / uuid4().hex[:16]
        session.mkdir(parents=True)
        for nombre, valor in (files or {}).items():
            labgate.write(session / nombre, valor)
        fuente = body if isinstance(body, str) else body(session)
        salida = session / "result.json"
        codigo = pascal.render(fuente, str(salida), session.name, prelude)
        with ExitStack() as pila:
            if gate:
                pila.enter_context(gate(self.cfg, profile, session / "integrity"))
            modelo = Modelo.desde(profile.data_path, profile.plugins)
            self.sesiones.append(modelo)
            final = ejecutar(codigo, Motor(modelo))
            escrito = session.parent.parent / "patches"
            if self.alterar and files:
                for parche in escrito.glob("*/written.esp"):
                    parche.write_bytes(self.alterar(parche.read_bytes()))
        datos = json.loads(salida.read_text(encoding="utf-8-sig")) if salida.is_file() else {}
        bien = "exit" in final and datos.get("ok") is True and datos.get("done") is True
        error = None if "exit" in final else str(final)
        return RunResult(ok=bien, data=datos, session=session, duration=0.1, error=error)

    def check(self, _bridge, profile, target, max_errors=500, timeout=None, gate=None):
        orden = native._closure_for(profile, target)
        modelo = Modelo.desde(profile.data_path, orden)
        archivo = modelo.por_nombre(target)
        assert isinstance(archivo, Archivo)
        hallazgos = []

        def recorrer(e, registro):
            texto = e.revisar()
            if texto:
                hallazgos.append(
                    {
                        "path": motor.f_path(e),
                        "description": texto,
                        "formid": f"{registro.formid:08X}",
                        "signature": registro.firma,
                    }
                )
            for hijo in e.hijos:
                recorrer(hijo, registro)

        motor = Motor(modelo)
        for registro in archivo.registros:
            recorrer(registro, registro)
        return RunResult(
            ok=True,
            data={
                "clean": not hallazgos,
                "loaded_plugins": orden,
                "check_complete": True,
                "prospective_integrity": "PASS",
                "findings": hallazgos,
            },
            session=Path("nativa"),
        )


@contextmanager
def simulado(cfg: Config, prof: Profile):
    sim = Simulacion(cfg)
    with ExitStack() as pila:
        for parche in (
            patch("xedit_bridge.labgate.check_product"),
            patch("xedit_bridge.labgate.check_admitted"),
            patch("xedit_bridge.admission.snapshot_for", return_value=prof),
            patch.object(runner.Bridge, "run", side_effect=sim.run),
            patch("xedit_bridge.native.check", side_effect=sim.check),
        ):
            pila.enter_context(parche)
        yield sim
