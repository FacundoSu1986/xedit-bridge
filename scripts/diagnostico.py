"""Diagnóstico acotado para xEdit Bridge 2.0.0 ya configurado en Windows.

Ejecutalo desde el directorio del puente. Usa la última captura y una vista
previa en el área privada del bridge. No instala nada, no habilita permisos,
no publica, no cambia el orden de carga y no inicia el juego.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ID = "Skyrim.esm:012EB7"
DANO = r"DATA - Game Data\Damage"


def exigir(condicion, mensaje):
    if not condicion:
        raise ValueError(mensaje)


def llamar(*args):
    operacion = args[0]
    exigir(
        operacion
        in (
            "status",
            "selftest",
            "snapshot",
            "conflict",
            "patch",
            "capabilities",
            "batch-read",
            "resolve",
            "schema",
            "scan",
            "compare",
            "dependencies",
        ),
        "Operación fuera del diagnóstico.",
    )
    if operacion == "patch":
        exigir(
            len(args) == 5
            and args[2] == "--preview"
            and args[3] == "--snapshot"
            and re.fullmatch("[0-9a-f]{16}", args[4]),
            "Solo se admite una vista previa.",
        )
    p = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(ROOT / "bridge.py"),
            *args,
            "--json",
        ],
        stdout=subprocess.PIPE,
        check=False,
    )
    try:
        r = json.loads(p.stdout.decode("utf-8-sig"))
    except (ValueError, UnicodeError):
        raise ValueError(
            f"{operacion} no devolvió JSON válido. Revisá la consola y los logs locales."
        ) from None
    exigir(
        isinstance(r, dict) and p.returncode == 0 and r.get("ok", True) is True,
        f"Falló {operacion}. Revisá la consola y el informe local de esa operación.",
    )
    return r if operacion in ("status", "patch") else r["data"]


def ruta(d):
    return os.path.normcase(os.path.normpath(os.path.abspath(d)))


def ejecutar(consulta, origen, perfil, ganador=None):
    inicio = time.monotonic()
    estado = consulta("status")
    actual = estado.get("last_snapshot")
    exigir(
        isinstance(actual, str) and re.fullmatch("[0-9a-f]{16}", actual),
        "Primero necesitás una captura completa con admit-snapshot.",
    )
    exigir(
        estado.get("engine") == "SSEEdit 4.1.5f" and estado.get("game") == "sse",
        "Motor o juego distinto del revisado.",
    )
    capacidades = consulta("capabilities")
    exigir(
        capacidades.get("snapshot_id") == actual
        and capacidades["patch"]["requires_preview"] is True,
        "Faltan capacidades de revisión verificada.",
    )
    motor = consulta("selftest", "--profile", actual)
    exigir(
        motor.get("json_ok") is True
        and motor.get("hex_roundtrip") == "0A000801"
        and motor.get("lower_roundtrip") == "abc"
        and motor.get("master", "").lower() == "skyrim.esm",
        "El motor no superó selftest.",
    )
    snap = consulta("snapshot", "--snapshot", actual)
    info = snap["snapshot"]
    exigir(
        snap.get("order_matches") is True and info.get("snapshot_id") == actual,
        "La carga efectiva del motor y la captura difieren.",
    )
    exigir(
        info.get("source") == ("mo2" if perfil is not None else "data")
        and info.get("profile") == perfil
        and bool(info.get("instance"))
        and ruta(info["instance"]) == ruta(origen),
        "El manifiesto corresponde a otro origen o perfil.",
    )
    orden = info["load_order"]
    exigir("skyrim.esm" in {n.lower() for n in orden}, "Falta Skyrim.esm.")
    comparacion = consulta("conflict", ID, "--snapshot", actual, "--field", DANO)
    exigir(
        comparacion.get("snapshot_id") == actual and not comparacion.get("tree_truncated"),
        "Conflicto incompleto o de otra captura.",
    )
    previo = comparacion["winner_file"]
    exigir(
        previo in orden and (not ganador or previo.lower() == ganador.lower()),
        "El ganador no coincide con el esperado.",
    )
    lectura = consulta("resolve", ID, "--plugin", previo, "--profile", actual)
    exigir(
        lectura["resolved"]["record_key"] == ID and lectura["resolved"]["file"] == previo,
        "Registro ambiguo o versión inesperada.",
    )
    esquema = consulta("schema", "--ident", ID, "--path", DANO, "--profile", actual)
    exigir(
        esquema["engine_observed"] and esquema["constraints"]["maximum"] == 65535,
        "Esquema de arma no reconocido.",
    )
    diferencias = consulta("compare", ID, ID, "--right-plugin", previo, "--snapshot", actual)
    exigir(
        diferencias["same_record"]
        and diferencias["order_matches"]
        and diferencias["right"]["file"] == previo,
        "Comparación de versiones inválida.",
    )
    exigir(
        consulta("dependencies", previo, "--snapshot", actual)["snapshot_id"] == actual,
        "Dependencias de otra captura.",
    )
    dano = int(comparacion["diff"][0]["winner_value"])
    exigir(0 <= dano <= 65535, "Valor de daño inesperado.")
    propuesto = dano + 1 if dano < 65535 else dano - 1
    plan = {
        "name": "RevisionTemporal.esp",
        "records": [
            {"record": ID, "edits": [{"path": DANO, "expected": str(dano), "value": propuesto}]}
        ],
    }
    with tempfile.TemporaryDirectory() as temp:
        p = Path(temp) / "plan.json"
        p.write_text(json.dumps(plan), encoding="utf-8")
        batch = Path(temp) / "lecturas.json"
        batch.write_text(
            json.dumps(
                [
                    {"op": "element", "ident": ID, "plugin": previo, "path": DANO},
                    {"op": "references", "ident": ID, "direction": "outgoing", "limit": 10},
                    {"op": "scan", "signature": "WEAP", "limit": 1},
                ]
            ),
            encoding="utf-8",
        )
        lote = consulta("batch-read", str(batch), "--snapshot", actual)
        exigir(
            lote["complete"]
            and lote["order_matches"]
            and lote["results"][0]["value"] == str(dano)
            and lote["results"][2]["count"] == 1,
            "Lote incompleto o ganador distinto.",
        )
        vista = consulta("patch", str(p), "--preview", "--snapshot", actual)
    exigir(
        vista.get("snapshot_id") == actual and consulta("status").get("last_snapshot") == actual,
        "La captura cambió durante el diagnóstico.",
    )
    fases = vista["stages"]
    exigir(
        vista.get("preview") is True
        and vista.get("ok") is True
        and "publish" not in fases
        and "patch" not in vista,
        "La ejecución no tiene el formato de vista previa esperado.",
    )
    exigir(
        all(fases[k].get("ok") is True for k in ("inputs", "create", "verify", "native_check"))
        and fases["native_check"].get("clean") is True
        and not vista.get("inherited_errors"),
        "Vista previa incompleta o con errores nativos.",
    )
    reg = vista["records"]
    exigir(
        len(reg) == 1
        and reg[0].get("based_on") == previo
        and reg[0].get("record_key") == ID
        and reg[0].get("previous_winner") == previo
        and not reg[0].get("more_changes")
        and not reg[0].get("outside_plan")
        and reg[0].get("signature") == "WEAP"
        and previo in vista.get("must_load_after", []),
        "El registro, la procedencia o la posición recomendada requieren revisión.",
    )
    exigir(
        reg[0].get("changes") == [{"path": DANO, "before": str(dano), "after": str(propuesto)}],
        "La vista previa contiene cambios distintos del solicitado.",
    )
    avisos = len(vista.get("warnings", []))
    faltan = len(info.get("missing_strings", []))
    return {
        "resultado": "REVISAR" if avisos or faltan else "OK",
        "perfil": perfil,
        "snapshot_id": actual,
        "plugins": len(orden),
        "orden_coincide_con_captura": True,
        "registro": ID,
        "lote_verificado": True,
        "version": capacidades["version"],
        "idioma": info.get("language"),
        "sha256_ensayo": vista.get("artifact_sha256"),
        "ganador": previo,
        "dano_actual": dano,
        "dano_en_vista_previa": propuesto,
        "chequeo_nativo_limpio": True,
        "publicacion_solicitada": False,
        "avisos_vista_previa": avisos,
        "plugins_sin_textos": faltan,
        "duracion_segundos": round(time.monotonic() - inicio, 1),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    grupo = ap.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--mo2", type=Path, help="Ruta absoluta de la instancia capturada.")
    grupo.add_argument("--data", type=Path, help="Ruta absoluta de Data, si capturaste con --data.")
    ap.add_argument("--perfil", help="Perfil de MO2 esperado, respetando mayúsculas.")
    ap.add_argument(
        "--ganador",
        help="Nombre opcional del plugin que debería ganar la espada de hierro.",
    )
    args = ap.parse_args()
    if (args.mo2 is not None) != (args.perfil is not None):
        ap.error("Usá --mo2 junto con --perfil o usá solamente --data.")
    origen = args.mo2 or args.data
    if not origen.is_absolute():
        ap.error("Usá una ruta absoluta.")
    try:
        exigir(
            sys.platform == "win32" and sys.maxsize > 2**32 and sys.version_info >= (3, 11),
            "Se necesita Windows y Python de 64 bits, versión 3.11 o superior.",
        )
        exigir(
            (ROOT / "bridge.py").is_file() and (ROOT / "xedit_bridge/authoring.py").is_file(),
            "Ejecutá este archivo desde la raíz de xedit-bridge.",
        )
        resultado = ejecutar(llamar, origen, args.perfil, args.ganador)
        print(json.dumps(resultado, indent=2))
        return 0 if resultado["resultado"] == "OK" else 2
    except (ValueError, KeyError, IndexError, OSError, TypeError, AttributeError) as e:
        print(json.dumps({"resultado": "INCONCLUSO", "motivo": str(e)}, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
