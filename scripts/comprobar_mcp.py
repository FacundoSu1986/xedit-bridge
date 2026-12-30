"""Comprobar la conexión MCP local y una lectura. No cambia permisos ni publica parches.

En Windows, desde la raíz del repo y con el SDK de tests/requirements-sdk.txt,
ejecutar python -B -m scripts.comprobar_mcp [--snapshot ID] [--ganador Nombre.esp].
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

from scripts.diagnostico import DANO, ID, exigir

RAIZ = Path(__file__).resolve().parents[1]


async def _llamar(cliente, nombre, args):
    r = await cliente.call_tool(nombre, args)
    datos = r.structuredContent
    exigir(
        isinstance(datos, dict)
        and datos == json.loads(r.content[0].text)
        and datos.get("ok") is (not r.isError),
        f"{nombre} devolvió respuestas inconsistentes.",
    )
    return datos


async def _recuperar(cliente, ident):
    exigir(
        isinstance(ident, str) and re.fullmatch("[0-9a-f]{32}", ident),
        "Resultado sin identificador.",
    )
    args = {"result_id": ident}
    trozos = []
    acumulado = 0
    largo = None
    for _ in range(8192):
        r = await _llamar(cliente, "xedit_result", args)
        exigir(r["ok"], "No se pudo recuperar la página.")
        p = r["untrusted_data"]
        if largo is None:
            largo = p["total_chars"]
        exigir(
            p["result_id"] == ident
            and p["offset"] == acumulado
            and p["total_chars"] == largo
            and 0 < largo <= 64 * 1024 * 1024
            and isinstance(p["chunk"], str)
            and 0 < len(p["chunk"]) <= largo - acumulado,
            "Página incompleta, repetida o de otra respuesta.",
        )
        trozos.append(p["chunk"])
        acumulado += len(p["chunk"])
        if p["next_cursor"] is None:
            exigir(acumulado == largo, "Faltan páginas del resultado.")
            return json.loads("".join(trozos))
        args = {"result_id": ident, "cursor": p["next_cursor"]}
    raise ValueError("Se excedió el límite de páginas del diagnóstico.")


async def leer(cliente, nombre, args):
    exigir(
        nombre in ("xedit_status", "xedit_capabilities", "xedit_batch_read"),
        "La prueba solo admite lecturas.",
    )
    r = await _llamar(cliente, nombre, args)
    ident = r.get("job_id")
    while r.get("status") == "running":
        exigir(
            r["ok"]
            and r.get("tool") == nombre
            and r.get("job_id") == ident
            and isinstance(ident, str)
            and re.fullmatch("[0-9a-f]{12}", ident),
            "Trabajo de otra operación.",
        )
        r = await _llamar(cliente, "xedit_job", {"job_id": ident})
    if r.get("error_code") == "RESPONSE_TRUNCATED":
        r = await _recuperar(cliente, r.get("result_id"))
    exigir(r.get("ok") is True, f"Falló {nombre}. Revisá el historial local del servidor.")
    return r["untrusted_data"]


async def comprobar(cliente, version, herramientas, *, snapshot=None, ganador=None, timeout=300):
    estado = await leer(cliente, "xedit_status", {})
    sid = estado.get("last_snapshot")
    exigir(
        isinstance(sid, str)
        and re.fullmatch("[0-9a-f]{16}", sid)
        and (snapshot is None or sid == snapshot),
        "Falta la captura o la activa es distinta de la esperada.",
    )
    cap = await leer(cliente, "xedit_capabilities", {})
    permisos = cap["permissions"]
    exigir(
        cap["snapshot_id"] == sid
        and cap["game"] == "sse"
        and cap["engine"] == "SSEEdit 4.1.5f"
        and cap["version"] == version
        and cap["permissions"] == estado["permissions"]
        and permisos["read"] is True
        and estado["audit_only"] is (not permisos["create"])
        and set(cap["tools"]) == herramientas
        and all(
            (op in herramientas) == permisos["create"]
            for op in ("xedit_patch_commit", "xedit_patch_create")
        )
        and ("xedit_refresh" in herramientas) == permisos["refresh"],
        "El catálogo, los permisos o el motor no coinciden.",
    )
    lecturas = [
        {"op": "plugins"},
        {"op": "resolve", "ident": ID},
        {"op": "conflict", "ident": ID, "fields": [DANO], "max_nodes": 2000},
    ]
    lote = await leer(
        cliente, "xedit_batch_read", {"requests": lecturas, "snapshot_id": sid, "timeout": timeout}
    )
    exigir(
        lote.get("complete") is True
        and lote.get("order_matches") is True
        and lote.get("engine_sessions") == 1
        and len(lote["results"]) == len(lecturas)
        and all(
            f.get("ok") is True
            and not f.get("truncated")
            and f["snapshot_id"] == sid
            and f["index"] == i
            and f["op"] == lecturas[i]["op"]
            for i, f in enumerate(lote["results"])
        ),
        "El motor devolvió un lote incompleto, otra captura u otro orden de carga.",
    )
    catalogo, resolucion, conflicto = lote["results"]
    plugins = [p["name"] for p in catalogo["plugins"] if p["name"].lower() != "skyrimse.exe"]
    registro = resolucion["resolved"]
    versiones = conflicto["versions"]
    ultima = versiones[-1]
    nombre = conflicto["winner_file"]
    exigir(
        len(plugins) == cap["plugins"]
        and nombre in plugins
        and ID == registro["record_key"] == conflicto["record_key"] == ultima["record_key"]
        and registro["winner_file"] == nombre == ultima["file"]
        and ultima["sig"] == "WEAP"
        and not ultima.get("deleted")
        and ultima.get("is_winner") is True
        and sum(v["is_winner"] is True for v in versiones) == 1
        and (ganador is None or nombre.lower() == ganador.lower())
        and re.fullmatch(r"[0-9]+", ultima[DANO]),
        "No se pudo confirmar la identidad, el ganador o el daño de la espada.",
    )
    final = await leer(cliente, "xedit_status", {})
    exigir(
        final.get("last_snapshot") == sid and final.get("permissions") == permisos,
        "Cambió el contexto de la prueba.",
    )
    return {
        "resultado": "OK",
        "version": version,
        "herramientas": len(herramientas),
        "captura": sid,
        "plugins": len(plugins),
        "permisos": permisos,
        "registro": ID,
        "ganador": nombre,
        "dano": int(ultima[DANO]),
        "publicacion_solicitada": False,
    }


async def conectar(args):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    comando = ["-I", "-S", "-B", str(RAIZ / "run_mcp.py")]
    if args.config:
        comando.append(str(args.config.resolve()))
    params = StdioServerParameters(command=sys.executable, args=comando, cwd=RAIZ)
    async with (
        asyncio.timeout(args.timeout + 120),
        stdio_client(params) as canales,
        ClientSession(*canales) as cliente,
    ):
        inicio = await cliente.initialize()
        await cliente.send_ping()
        lista = (await cliente.list_tools()).tools
        nombres = {t.name for t in lista}
        exigir(len(lista) == len(nombres), "El catálogo incluye herramientas repetidas.")
        resultado = await comprobar(
            cliente,
            inicio.serverInfo.version,
            nombres,
            snapshot=args.snapshot,
            ganador=args.ganador,
            timeout=args.timeout,
        )
        return {**resultado, "protocolo": inicio.protocolVersion}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--snapshot", help="Identificador esperado de la captura activa.")
    parser.add_argument("--ganador", help="Plugin que debería ganar el registro de prueba.")
    parser.add_argument(
        "--timeout", type=int, default=300, help="Segundos para el lote de SSEEdit."
    )
    args = parser.parse_args()
    if not 5 <= args.timeout <= 1800:
        parser.error("Usá un timeout de 5 a 1800 segundos.")
    try:
        print(json.dumps(asyncio.run(conectar(args)), indent=2))
        return 0
    except ImportError:
        motivo = "Instalá el cliente de tests/requirements-sdk.txt en tu entorno de pruebas."
    except Exception as exc:
        while isinstance(exc, BaseExceptionGroup):
            exc = exc.exceptions[0]
        motivo = (
            str(exc)
            if type(exc) is ValueError
            else "Revisá la instalación de Windows, la captura y el log del cliente MCP."
        )
    print(json.dumps({"resultado": "INCONCLUSO", "motivo": motivo}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
