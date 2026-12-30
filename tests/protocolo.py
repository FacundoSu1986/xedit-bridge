"""Integración opcional con el SDK oficial de MCP, por stdio y en dos procesos.

Ejecutar desde la raíz con python -B -m tests.protocolo.
La captura, el protocolo y el intérprete son los del puente. La API del motor,
su proceso de Windows y los diagnósticos nativos se simulan con datos propios.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import threading
from importlib.metadata import version
from pathlib import Path
from unittest.mock import patch

from scripts import comprobar_mcp
from tests.simulador.ejecutar import host
from tests.simulador.modelo import Modelo
from tests.simulador.puente import Simulacion
from tests.test_auditor import HERRAMIENTAS_HABILITABLES, HERRAMIENTAS_MCP
from tests.test_authoring import DANO, cambio, mundo, plan
from tests.test_confirmacion import solicitud
from tests.test_documentacion import bloques
from tests.test_lectura_ampliada import anidados
from xedit_bridge import (
    admission,
    authoring,
    config,
    jobs,
    labgate,
    locks,
    mcp_server,
    native,
    publication,
    runner,
)

REPO = Path(__file__).resolve().parent.parent


def servidor(escritura):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        cfg = config.Config(root / "root", {})
        cfg.root.mkdir()
        model = anidados()
        celda = model.por_nombre("Skyrim.esm").propio(("Skyrim.esm", 0x1235)).agregar("XCLC")
        celda.hijo("X").v = -1
        celda.hijo("Y").v = 1
        for f in model.archivos:
            for r in f.registros:
                if r.hijo("FULL") is not None:
                    r.hijo("FULL").v = "Espada de hierro"
        model.por_nombre("Ultimo.esp").registros[0].agregar("DESC").v = "Ñ" * 10000
        model.escribir(root / "Data")
        sim = Simulacion(cfg)

        def ejecutar(body, *args, **kwargs):
            if isinstance(body, str) and "EsperarCancelacion" in body:
                event = threading.Event()
                for _ in range(500):
                    jobs.checkpoint()
                    event.wait(0.01)
                raise TimeoutError("El cliente no canceló la consulta.")
            return sim.run(body, *args, **kwargs)

        with (
            patch.object(config, "load", return_value=cfg),
            patch.object(locks.ProcessMutex, "acquire", return_value=True),
            patch.object(labgate, "check_product"),
            patch.object(labgate, "check_admitted"),
            patch.object(runner.Bridge, "run", side_effect=ejecutar),
            patch.object(native, "check", side_effect=sim.check),
            patch.object(mcp_server, "WAIT_SECONDS", 0.01),
        ):
            admission.admit_snapshot(None, None, cfg, data_dir=root / "Data", language="english")
            if escritura:
                authoring.enable(cfg, root / "out", allow_replace=True)
                publication.allow_refresh(cfg, True)
            return mcp_server.serve()


def lote():
    # Un solo plan con las tres operaciones y las cinco acciones, sobre el modelo sintético.
    return plan(
        {
            "op": "new",
            "key": "categoria",
            "signature": "KYWD",
            "editor_id": "AceroLigero",
        },
        {
            "op": "copy",
            "key": "arma",
            "record": "IronSword",
            "editor_id": "AceroDelSur",
            "edits": [
                {"action": "remove", "path": "KWDA", "ref": "WeapTypeSword"},
                {"action": "add", "path": "KWDA - Keywords", "value": "@categoria"},
                {"action": "set", "path": DANO, "value": 14},
                {
                    "action": "flags",
                    "path": "DNAM - Data\\Flags",
                    "on": ["Non-playable"],
                },
            ],
        },
        {
            "op": "new",
            "key": "receta",
            "signature": "COBJ",
            "editor_id": "RecetaSur",
            "edits": [
                {"path": "CNAM", "value": "@arma"},
                {"path": "NAM1", "value": 1},
                {
                    "action": "add",
                    "path": "Items",
                    "fields": {
                        "CNTO - Item\\Item": "Ligero.esp:801",
                        "CNTO - Item\\Count": 2,
                    },
                },
            ],
        },
        {
            "op": "override",
            "key": "tabla",
            "record": "LItemSword",
            "edits": [
                {
                    "action": "add",
                    "path": "Leveled List Entries",
                    "fields": {
                        "LVLO - Base Data\\Level": 1,
                        "LVLO - Base Data\\Reference": "@arma",
                        "LVLO - Base Data\\Count": 1,
                    },
                }
            ],
        },
        {
            "op": "override",
            "key": "original",
            "record": "IronSword",
            "edits": [{"action": "copy", "path": "DATA - Game Data", "from": "Skyrim.esm"}],
        },
        name="Lote.esp",
    )


def verificar_lote(res):
    # Lectura independiente de la respuesta MCP con el lector del modelo, sin SSEEdit.

    with tempfile.TemporaryDirectory() as t:
        carpeta = Path(t) / "Data"
        orden = mundo().escribir(carpeta)
        shutil.copyfile(res["patch"]["path"], carpeta / "Lote.esp")
        mod = Modelo.desde(carpeta, [*orden, "Lote.esp"])
        parche = mod.por_nombre("Lote.esp")
        clave, arma, receta = [parche.propio(("Lote.esp", n)) for n in (0x800, 0x801, 0x802)]
        tabla = parche.propio(("Skyrim.esm", 0x9000))
        espada = parche.propio(("Skyrim.esm", 0x12EB7))
        assert arma.ruta(DANO).v == 14 and espada.ruta(DANO).v == 7
        assert clave.identidad in arma.referencias()
        assert ("Skyrim.esm", 0x1E711) not in arma.referencias()
        assert arma.ruta("DNAM\\Flags").v == "00000001"
        assert arma.identidad in receta.referencias() and arma.identidad in tabla.referencias()
        assert ("Ligero.esp", 0x801) in receta.referencias()
        return {
            "plan": lote(),
            "leido_con_modelo": True,
            "registros": len(parche.registros),
            "maestros": res["masters"],
            "dano_copia": arma.ruta(DANO).v,
            "dano_override": espada.ruta(DANO).v,
            "referencias_comprobadas": [
                "arma → categoría",
                "receta → arma",
                "receta → ingrediente ligero",
                "lista → arma",
            ],
            "flag_simulado": arma.ruta("DNAM\\Flags").v,
            "aviso": res["warnings"],
        }


async def sesion(escritura):
    from jsonschema.validators import validator_for
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-B", "-m", "tests.protocolo", "escritura" if escritura else "lectura"],
        cwd=REPO,
        env={"XEDIT_SIM_HOST": str(host().resolve())},
    )
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as client:
        init = await client.initialize()
        await client.send_ping()
        lista = (await client.list_tools()).tools
        tools = {t.name: t for t in lista}
        assert len(lista) == len(tools)
        assert set(tools) == HERRAMIENTAS_MCP | (HERRAMIENTAS_HABILITABLES if escritura else set())
        for t in tools.values():
            validator_for(t.inputSchema).check_schema(t.inputSchema)
        log = {}
        out = {
            "protocolo": init.protocolVersion,
            "version": init.serverInfo.version,
            "ping": True,
            "herramientas": len(tools),
            "llamadas": log,
        }

        async def rpc(name, arguments):
            if name in tools:
                schema = tools[name].inputSchema
                validator_for(schema)(schema).validate(arguments)
            response = await client.call_tool(name, arguments)
            data = json.loads(response.content[0].text)
            assert data == response.structuredContent and data["ok"] != response.isError
            if not data["ok"]:
                assert data.get("error_code")
            log[name] = log.get(name, 0) + 1
            return data

        async def pedir(name, arguments=None, expected=True):
            data = await rpc("xedit_" + name, arguments or {})
            for _ in range(2000):
                if data.get("status") != "running":
                    break
                data = await rpc("xedit_job", {"job_id": data["job_id"]})
            else:
                raise TimeoutError(name)
            if data["ok"] is not expected:
                raise AssertionError((name, str(data)[:1400]))
            return data["untrusted_data"] if expected else data

        async def recuperar(nombre, arguments):
            chunks = []
            args = dict(arguments)
            for _ in range(100):
                p = await pedir(nombre, args)
                assert p["offset"] == sum(map(len, chunks))
                chunks.append(p["chunk"])
                if not p["next_cursor"]:
                    break
                assert "review_token" not in p
                args["cursor"] = p["next_cursor"]
            else:
                raise TimeoutError(nombre)
            assert len(chunks) > 1
            texto = "".join(chunks)
            assert len(texto) == p["total_chars"]
            data = json.loads(texto)
            if nombre == "patch_details":
                assert p["review_complete"]
                data["review_token"] = p["review_token"]
            return data

        estado = await pedir("status")
        assert estado["ai_writing"]["enabled"] == escritura and estado["audit_only"] != escritura
        out["audit_only"] = estado["audit_only"]
        cap = await pedir("capabilities")
        assert cap["snapshot_id"]
        assert set(cap["tools"]) == set(tools)
        prueba = await comprobar_mcp.comprobar(
            client,
            init.serverInfo.version,
            set(tools),
            snapshot=cap["snapshot_id"],
            ganador="Armas.esp",
        )
        assert prueba["dano"] == 9 and prueba["publicacion_solicitada"] is False
        assert prueba["permisos"]["create"] == escritura
        out["prueba_cliente_local"] = {k: v for k, v in prueba.items() if k != "captura"}
        vista = await pedir("patch_preview", plan(cambio()))
        assert vista["publishable"] == escritura and "publish" not in vista["stages"]
        if not escritura:
            for tool in ("patch_commit", "patch_create", "refresh"):
                data = await pedir(tool, {} if tool == "refresh" else plan(cambio()), False)
                assert data["error_code"] == "PERMISSION_DENIED"
            return out
        guia = (REPO / "docs/CONTROL_IA.md").read_text(encoding="utf-8")
        ejecutados = []
        for ejemplo in bloques(guia, "json"):
            solicitud_doc = json.loads(ejemplo.replace("0123456789abcdef", cap["snapshot_id"]))
            herramienta = solicitud_doc["name"]
            assert herramienta in HERRAMIENTAS_MCP
            doc = await pedir(herramienta.removeprefix("xedit_"), solicitud_doc["arguments"])
            if herramienta in (
                "xedit_patch_preview",
                "xedit_merge",
                "xedit_translate",
                "xedit_leveled_list",
                "xedit_redirect",
            ):
                assert doc["publishable"] and doc["review_complete"]
            if "grid" in solicitud_doc["arguments"].get("where", {}):
                assert [row["record_key"] for row in doc["records"]] == ["Skyrim.esm:001235"]
            ejecutados.append(herramienta)
        out["ejemplos_guia"] = ejecutados
        ident = {"ident": "Skyrim.esm:012EB7"}
        informe = await pedir("compare", {"left": ident, "right": {**ident, "plugin": "Armas.esp"}})
        assert informe["same_record"] and informe["changes"][0]["after"] == "9"
        assert "Skyrim.esm" in (await pedir("dependencies", {"plugin": "Armas.esp"}))["masters"]
        await pedir("plugins")
        listas = await pedir("list_cycles", {"limit": 2})
        assert listas["clean"] and listas["checked_lists"] == 1
        await pedir("plugin_contents", {"plugin": "Armas.esp"})
        assert (await pedir("resolve", {"ident": "IronSword"}))["resolved"]["record_key"] == ident[
            "ident"
        ]
        assert (await pedir("schema", {**ident, "path": DANO}))["constraints"]["maximum"] == 65535
        assert (await pedir("scan", {"signature": "WEAP"}))["coverage_complete"]
        matching = await pedir(
            "scan",
            {
                "signature": "WEAP",
                "where": {
                    "has_overrides": True,
                    "fields": [{"path": DANO, "op": "eq", "value": "9"}],
                },
            },
        )
        assert [row["edid"] for row in matching["records"]] == ["IronSword"]
        query = await pedir("query", {"signature": "WEAP", "fields": [DANO]})
        assert any(row["edid"] == "IronSword" and row[DANO] == "9" for row in query["records"])
        rec = await pedir("record", ident)
        assert rec["record"][0]["file"] == "Skyrim.esm"
        element = await pedir("element", {**ident, "plugin": "Armas.esp", "path": DANO})
        assert element["value"] == "9"
        defaults = await pedir(
            "patch_preview",
            {
                "name": "Valores",
                "records": [
                    {
                        "record": "IronSword",
                        "edits": [{"action": "default", "path": DANO, "expected": "9"}],
                    }
                ],
            },
        )
        assert defaults["records"][0]["changes"][0]["after"] == "0"
        cofre = (await pedir("references", ident))["references"][0]
        assert cofre["edid"] == "Cofre"
        campos = (await pedir("record", {"ident": cofre["record_key"]}))["record"][0]["tree"]
        enlace = next(
            n for n in campos if n.get("links_to", {}).get("record_key") == ident["ident"]
        )
        await pedir(
            "redirect",
            {
                "name": "CambiarObjeto",
                "changes": [
                    {
                        "record": cofre["record_key"],
                        "path": enlace["p"],
                        "expected_ref": ident["ident"],
                        "ref": "Ultimo.esp:800",
                    }
                ],
            },
        )
        check = await pedir("check", {"plugin": "Armas.esp"})
        assert check["clean"] and check["check_complete"]
        assert (await pedir("conflict", {**ident, "fields": [DANO]}))["winner_file"] == "Armas.esp"
        await pedir("conflicts", {"signature": "WEAP"})
        snap = await pedir("snapshot", {"details": True})
        assert snap["order_matches"]
        await pedir("proposal", {**ident, "choices": [{"path": DANO, "value": "7"}]})
        sid = (await pedir("session", {"action": "open"}))["session_id"]
        requests = [{"op": "plugins"}, {"op": "element", "path": DANO, "ident": "IronSword"}]
        batch = await pedir("batch_read", {"session_id": sid, "requests": requests})
        assert batch["results"][1]["value"] == "9"
        assert (await pedir("session", {"action": "close", "session_id": sid}))[
            "integrity_verified"
        ]
        largo = await pedir("query", {"signature": "WEAP", "fields": ["DESC"]}, False)
        completo = await recuperar("result", {"result_id": largo["result_id"]})
        assert any(r.get("DESC") == "Ñ" * 10000 for r in completo["untrusted_data"]["records"])
        texto = "á" * 8000
        incompleto = await pedir(
            "patch_preview", plan(cambio("FULL", texto), name="Largo.esp"), False
        )
        assert incompleto["error_code"] == "RESPONSE_TRUNCATED"
        entero = await recuperar(
            "patch_details", {"preview_id": incompleto["untrusted_data"]["preview_id"]}
        )
        assert entero["records"][0]["changes"][0]["after"] == texto
        await pedir(
            "merge",
            {
                "name": "Fusion",
                "changes": [{"record": "IronSword", "from": "Skyrim.esm", "path": DANO}],
            },
        )
        await pedir(
            "translate",
            {
                "name": "Trad",
                "translations": [
                    {
                        "record": "IronSword",
                        "path": "FULL",
                        "expected": "Espada de hierro",
                        "text": "Filo",
                    }
                ],
            },
        )
        await pedir(
            "leveled_list",
            {
                "name": "Lista",
                "entries": [{"item": "IronSword", "record": "LItemSword", "level": 4, "count": 1}],
            },
        )
        await pedir(
            "recipe",
            {
                "name": "Receta",
                "recipes": [
                    {
                        "editor_id": "Crear",
                        "workbench": "WeapTypeSword",
                        "product": "IronSword",
                        "ingredients": [{"item": "LingoteRaro", "count": 2}],
                        "count": 1,
                    }
                ],
            },
        )

        trabajo = await rpc(
            "xedit_query", {"signature": "WEAP", "edid_contains": "EsperarCancelacion"}
        )
        assert trabajo["status"] == "running"
        jid = {"job_id": trabajo["job_id"]}
        assert (await rpc("xedit_cancel_job", jid))["status"] == "cancellation_requested"
        assert (await pedir("job", jid, False))["error_code"] == "CANCELLED"
        assert (await pedir("jobs"))["jobs"]
        creado = await pedir("patch_commit", solicitud(vista))
        assert creado["patch"]["sha256"] == vista["artifact_sha256"]
        assert (await pedir("patch_create", solicitud(vista)))["replayed"]
        out["cambio"] = vista["records"][0]["changes"]
        previo = await pedir("patch_preview", lote())
        assert len(previo["records"]) == 5
        combinado = await pedir("patch_commit", {**solicitud(previo), "idempotency_key": "lote"})
        out["lote"] = verificar_lote({**previo, **combinado})
        nuevo = await pedir("refresh")
        assert nuevo["snapshot_id"] == snap["snapshot_id"]
        # Instalar solo en la carpeta Data sintética del mismo servidor.
        archivo = Path(creado["patch"]["path"])
        assert archivo.name == "Prueba.esp" and archivo.parent.name == "out"
        destino = archivo.parent.parent / "Data" / archivo.name
        with archivo.open("rb") as origen, destino.open("xb") as copia:
            shutil.copyfileobj(origen, copia)
        nuevo = await pedir("refresh")
        assert nuevo["snapshot_id"] != snap["snapshot_id"]
        verificado = await pedir(
            "verify_patch", {"name": archivo.name, "snapshot_id": nuevo["snapshot_id"]}
        )
        assert verificado["all_win"] and verificado["artifact_matches"]
        diferencia = await pedir("snapshot_diff", {"base_snapshot_id": snap["snapshot_id"]})
        assert diferencia["added"] == ["Prueba.esp"]
        out["recaptura_verificada"] = True
        out["sin_probar"] = sorted(set(tools) - set(log))
        assert not out["sin_probar"], out["sin_probar"]
        return out


async def main():
    if not __debug__:
        raise RuntimeError("El ensayo requiere comprobaciones assert activas")
    print(
        json.dumps(
            {
                "mcp_sdk": version("mcp"),
                "jsonschema": version("jsonschema"),
                "motor": "Simulación + JVCL, CheckForErrors simulado",
                "lectura": await sesion(False),
                "escritura": await sesion(True),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    if not host() or not host().is_file():
        raise SystemExit("Definí XEDIT_SIM_HOST con el intérprete de las pruebas del repositorio.")
    if len(sys.argv) == 2:
        raise SystemExit(servidor(sys.argv[1] == "escritura"))
    asyncio.run(main())
