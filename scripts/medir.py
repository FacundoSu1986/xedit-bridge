"""Comparar el mismo lote de lecturas con procesos independientes y una sesión.

Usar desde la raíz del puente en Windows con una captura ya preparada.
El informe no contiene registros, textos de los plugins ni nombres de archivo.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xedit_bridge import __version__, admission, config, jobs, ops, review, safety
from xedit_bridge.read_session import ReadSession

CONSULTAS = [
    {"op": "resolve", "ident": "Skyrim.esm:012EB7"},
    {"op": "element", "ident": "Skyrim.esm:012EB7", "path": r"DATA - Game Data\Damage"},
]


def ejecutar(api, snapshot_id, repeticiones, timeout, lote):
    if type(repeticiones) is not int or not 1 <= repeticiones <= 32:
        raise ValueError("Usá de 1 a 32 repeticiones")
    prof = admission.snapshot_for(api.cfg, snapshot_id)
    sid = prof.snapshot_id
    timeout = api.cfg.bound_timeout(timeout)
    base = None
    avisos = []
    etapas = {}
    if repeticiones < 20:
        avisos.append("Con menos de 20 muestras el p95 es el máximo observado.")

    def medir(nombre, consultar):
        nonlocal base
        tiempos = []
        memoria = []
        for _ in range(repeticiones):
            inicio = time.monotonic()
            resp = consultar(lote, sid, timeout)
            tiempos.append(time.monotonic() - inicio)
            data = resp.data
            if not resp.ok or not data.get("complete") or not data.get("order_matches"):
                raise ValueError(f"El lote {nombre} falló o el orden de carga no coincide")
            if len(data["results"]) != len(lote) or any(
                fila.get("snapshot_id") != sid or not fila.get("ok") for fila in data["results"]
            ):
                raise ValueError("El lote está incompleto o pertenece a otra captura")
            huella = review.fingerprint(data["results"])
            if base is None:
                base = huella
                if any(r.get("truncated") for r in data["results"]):
                    avisos.append("La comparación solo cubre las páginas solicitadas.")
            if base != huella:
                raise ValueError(f"El contenido del lote {nombre} difiere de la primera lectura")
            if data.get("peak_job_memory_bytes"):
                memoria.append(data["peak_job_memory_bytes"])
        etapas[nombre] = {
            **jobs.percentiles(tiempos),
            "total_s": round(sum(tiempos), 3),
            "peak_job_memory_bytes": max(memoria, default=None),
        }

    medir("independiente", api.batch_read)
    lector = ReadSession(api, sid)
    inicio = time.monotonic()
    apertura = lector.open(timeout)
    try:
        medir("sesion", lector.read)
    except BaseException:
        if not lector.done.is_set():
            lector.close(timeout)
        raise
    cierre = lector.close(timeout)
    if (
        not cierre["integrity_verified"]
        or cierre.get("expired")
        or cierre["batches"] != repeticiones
    ):
        raise ValueError("Cierre de sesión o integridad sin confirmar")
    etapas["sesion"]["peak_job_memory_bytes"] = cierre.get("peak_job_memory_bytes") or None
    if any(datos["peak_job_memory_bytes"] is None for datos in etapas.values()):
        avisos.append("La memoria máxima no estuvo disponible en todos los modos.")
    return {
        "version": __version__,
        "snapshot_id": sid,
        "plugins": len(prof.plugins),
        "consultas_por_lote": len(lote),
        "resultados_identicos": True,
        "integridad_final": True,
        "apertura_s": apertura["startup_s"],
        "sesion_con_apertura_y_cierre_s": round(time.monotonic() - inicio, 3),
        **etapas,
        "advertencias": avisos,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", help="ID de la captura. Por defecto, la última.")
    parser.add_argument("--repeticiones", type=int, default=3, help="Por modo, entre 1 y 32.")
    parser.add_argument(
        "--lote", type=Path, help="Archivo JSON con la lista requests de xedit_batch_read."
    )
    parser.add_argument(
        "--timeout", type=int, help="Segundos por llamada, sujeto a los límites del puente."
    )
    a = parser.parse_args()
    try:
        lote = CONSULTAS if a.lote is None else json.loads(a.lote.read_text(encoding="utf-8-sig"))
        datos = ejecutar(ops.Ops(config.load()), a.snapshot, a.repeticiones, a.timeout, lote)
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(json.dumps({"ok": False, "error": safety.clean_text(str(exc), 1000)}))
        return 1
    print(json.dumps({"ok": True, **datos}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
