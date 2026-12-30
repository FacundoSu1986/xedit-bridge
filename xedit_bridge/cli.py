"""Command line front-end: `xedit ...`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, safety
from . import config as cfgmod
from .ops import Ops
from .runner import RunResult


def _emit(result: RunResult, as_json: bool) -> int:
    # Plugin text can carry terminal escapes or bidi tricks: strip them before
    # anything reaches a terminal (no size cut here, a human is reading).
    payload = {
        "ok": result.ok,
        "duration_s": round(result.duration, 2),
        "session": str(result.session) if result.session else None,
        "data": safety.complete(result.data),
    }
    errors = safety.complete(result.errors)
    if errors:
        payload["errors"] = errors
    if as_json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        if result.ok:
            print(json.dumps(payload["data"], indent=2, ensure_ascii=False))
        else:
            print("FAILED:", "; ".join(errors), file=sys.stderr)
            tail = safety.clean_text("\n".join(result.log.strip().splitlines()[-12:]))
            if tail:
                print("--- log tail ---", file=sys.stderr)
                print(tail, file=sys.stderr)
    if not result.ok:
        return 1
    if (result.data.get("authority") or "cycle_edges" in result.data) and not result.data.get(
        "clean"
    ):
        return 3
    return 0


def _common_flags(parser: argparse.ArgumentParser, suppress: bool = False) -> None:
    """Global flags accepted both before and after the sub-command."""
    default = argparse.SUPPRESS if suppress else None
    parser.add_argument("--config", default=default, help="path to config.json")
    parser.add_argument("--profile", default=default, help="profile name")
    parser.add_argument("--timeout", type=int, default=default, help="seconds")
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS if suppress else False,
        help="raw JSON envelope",
    )


def _sub(sub, name: str, help_text: str) -> argparse.ArgumentParser:
    parser = sub.add_parser(name, help=help_text)
    _common_flags(parser, suppress=True)
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bridge.py",
        description="Head-less SSEEdit/xEdit automation bridge",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    _common_flags(parser)
    sub = parser.add_subparsers(dest="cmd", required=True)

    _sub(sub, "status", "show configuration and environment")
    _sub(sub, "selftest", "run a trivial script and report the engine state")
    _sub(sub, "plugins", "list loaded plugins")
    _sub(sub, "capabilities", "operaciones, límites y permisos efectivos de MCP")
    resolver = _sub(sub, "resolve", "resolver identificador, versión y ganador")
    resolver.add_argument("ident")
    resolver.add_argument("--plugin")
    schema = _sub(sub, "schema", "definiciones del motor y campos observados en un registro")
    origen = schema.add_mutually_exclusive_group()
    origen.add_argument("--signature")
    origen.add_argument("--ident")
    schema.add_argument("--plugin")
    schema.add_argument("--path")
    schema.add_argument("--max-children", type=int, default=200)
    compare = _sub(sub, "compare", "comparar dos versiones o registros de la misma firma")
    compare.add_argument("left")
    compare.add_argument("right")
    compare.add_argument("--left-plugin")
    compare.add_argument("--right-plugin")
    dep = _sub(sub, "dependencies", "dependencias de un plugin en ambas direcciones")
    dep.add_argument("plugin")
    diff = _sub(sub, "snapshot-diff", "comparar los manifiestos de dos capturas")
    diff.add_argument("base")
    active = _sub(
        sub, "verify-patch", "verificar un parche publicado después de activarlo y recapturar"
    )
    active.add_argument("plugin")
    batch = _sub(sub, "batch-read", "procesar un archivo JSON de lecturas en una sola sesión")
    batch.add_argument("requests", type=Path)
    cycles = _sub(
        sub, "list-cycles", "comprobar referencias circulares en las listas de nivel ganadoras"
    )
    cycles.add_argument("--limit", type=int, default=50, help="máximo de ejemplos de ciclo")
    for command in (compare, dep, diff, active, batch, cycles):
        command.add_argument("--snapshot", help="ID de la captura, por defecto la última")
    scan = _sub(sub, "scan", "buscar por índice incluidos los registros anidados")
    scan.add_argument("signature", nargs="?", default="*")
    scan.add_argument("--parent", help="Plugin.esp:FormID del registro padre")
    scan.add_argument("--plugin")
    scan.add_argument(
        "--where", type=Path, help="archivo JSON con condiciones sobre registros y campos"
    )
    scan.add_argument("--edid-like")
    scan.add_argument("--name-like")
    scan.add_argument("--limit", type=int, default=100)
    scan.add_argument("--field", action="append", default=[])

    q = _sub(sub, "query", "list records of a signature")
    q.add_argument("signature")
    q.add_argument("--plugin")
    q.add_argument("--edid-like")
    q.add_argument("--name-like", help="text inside the in-game name")
    q.add_argument("--limit", type=int, default=100)
    q.add_argument("--offset", type=int, default=0, help="next_offset of the previous page")
    q.add_argument("--field", action="append", default=[], help="element path to include")

    r = _sub(sub, "record", "dump a record element tree")
    r.add_argument("ident", help="FormID (hex) or EditorID")
    r.add_argument("--plugin")
    r.add_argument("--max-nodes", type=int, default=400)

    co = _sub(sub, "contents", "summarize one plugin: masters and record types")
    co.add_argument("plugin")

    e = _sub(sub, "element", "show one element: value, options, flags and children")
    e.add_argument("ident", help="Plugin.esp:000804, FormID (hex) or EditorID")
    e.add_argument("path", nargs="?", help="element path as printed by 'record'")
    e.add_argument("--plugin")
    e.add_argument("--max-children", type=int, default=200)

    rf = _sub(sub, "references", "list the records that use this one")
    rf.add_argument("ident", help="Plugin.esp:000804, FormID (hex) or EditorID")
    rf.add_argument("--plugin")
    rf.add_argument("--limit", type=int, default=100)
    rf.add_argument("--direction", choices=("incoming", "outgoing"), default="incoming")

    c = _sub(sub, "check", "run native CheckForErrors on an admitted plugin")
    c.add_argument("--plugin")
    c.add_argument("--max-errors", type=int, default=50)

    cf = _sub(sub, "conflict", "show the override chain and winner for one record")
    cf.add_argument("ident", help="FormID (hex) or EditorID")
    cf.add_argument("--plugin")
    cf.add_argument("--field", action="append", default=[], help="element path to compare")
    cf.add_argument("--max-nodes", type=int, default=400)
    cf.add_argument("--snapshot", help="snapshot id (default: last admission/snapshot)")

    for command in (r, e, rf, cf, scan, schema):
        command.add_argument(
            "--offset", type=int, default=0, help="next_offset of the previous page"
        )

    cs = _sub(sub, "conflicts", "list records of a signature that have overrides")
    cs.add_argument("signature", help="4-char record signature, e.g. WEAP")
    cs.add_argument("--plugin")
    cs.add_argument("--limit", type=int, default=100)
    cs.add_argument("--offset", type=int, default=0, help="next_offset of the previous page")
    cs.add_argument("--real-only", action="store_true", help="only versions that really clash")
    cs.add_argument("--field", action="append", default=[], help="element path to include")
    cs.add_argument("--snapshot", help="snapshot id (default: last admission/snapshot)")

    sn = _sub(sub, "snapshot", "show snapshot inventory and effective load order")
    sn.add_argument("--snapshot", help="snapshot id (default: last snapshot/admission)")

    pp = _sub(sub, "propose", "build a decision proposal for one record (Fase 3, local)")
    pp.add_argument("ident", help="FormID (hex) or EditorID")
    pp.add_argument("--plugin")
    pp.add_argument(
        "--choose",
        action="append",
        default=[],
        metavar="PATH=VALUE",
        help="field path and chosen value (repeatable, up to 2 WEAP numeric fields)",
    )
    pp.add_argument("--snapshot", help="snapshot id (default: last admission/snapshot)")

    pr = _sub(sub, "proposal", "review or approve a stored decision proposal")
    pr.add_argument("--id", help="proposal id (default: most recent)")
    pr.add_argument(
        "--approve",
        action="store_true",
        help="bind human approval to the proposal hash (local only)",
    )

    ex = _sub(
        sub,
        "export",
        "export the approved proposal as a validated ESP (Fase 4, local)",
    )
    ex.add_argument(
        "--output",
        type=Path,
        required=True,
        help="destination folder; fails if the patch name already exists there",
    )
    ex.add_argument("--name", help="patch file name (default: XBProposal_<id8>.esp)")
    ex.add_argument("--id", help="proposal id (default: most recent)")

    en = _sub(sub, "enable-ai", "permitir que la IA cree parches nuevos en una carpeta")
    en.add_argument(
        "--allow-replace", action="store_true", help="permitir también rehacer los parches propios"
    )
    en.add_argument(
        "--output",
        type=Path,
        required=True,
        help="carpeta propia para los parches, por ejemplo <MO2>\\mods\\Parches IA",
    )
    en.add_argument(
        "--require-approval",
        action="store_true",
        help="exigir una aprobación local para cada vista previa",
    )
    _sub(sub, "disable-ai", "revocar escritura y recaptura por MCP")
    rf = _sub(
        sub, "enable-refresh", "permitir recaptura por MCP sin habilitar escritura de plugins"
    )
    rf.add_argument(
        "--prune", action="store_true", help="retirar capturas antiguas, conservar las dos últimas"
    )
    _sub(sub, "disable-refresh", "revocar recaptura por MCP")
    info = _sub(sub, "preview-info", "revisar el informe y plan completos")
    info.add_argument("--id", required=True)
    approve = _sub(sub, "approve-preview", "aprobar la huella del informe revisado")
    approve.add_argument("--id", required=True)
    approve.add_argument("--review-token", required=True)
    _sub(sub, "recover-publication", "reconciliar una publicación interrumpida")

    pa = _sub(sub, "patch", "crear un parche nuevo a partir de un plan JSON")
    pa.add_argument("plan", type=Path, help="archivo JSON (ver docs/PARCHES.md)")
    pa.add_argument("--preview", action="store_true", help="verificar sin guardar el parche")
    pa.add_argument("--snapshot", help="ID de la captura seleccionada")
    pa.add_argument("--replace", action="store_true", help="rehacer un parche creado acá")
    pa.add_argument("--output", type=Path, help="carpeta (por defecto, la de enable-ai)")

    rs = _sub(sub, "refresh-snapshot", "repetir la última captura del orden de carga")
    rs.add_argument("--keep", type=int, default=2, help="snapshots que se conservan")

    admit_snap = sub.add_parser(
        "admit-snapshot",
        allow_abbrev=False,
        help="copy the whole effective load order as one snapshot",
    )
    admit_snap.add_argument("--config", default=argparse.SUPPRESS)
    admit_snap.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    snap_source = admit_snap.add_mutually_exclusive_group(required=True)
    snap_source.add_argument("--mo2", type=Path, help="Folder containing ModOrganizer.ini")
    snap_source.add_argument("--data", type=Path, help="Folder containing all plugins")
    admit_snap.add_argument("--profile", help="MO2 profile name")
    admit_snap.add_argument(
        "--language", help="idioma de los textos, p. ej. spanish (por defecto, el del juego)"
    )

    setup = sub.add_parser(
        "setup", allow_abbrev=False, help="prepare a private working copy of SSEEdit 4.1.5f"
    )
    setup.add_argument("--config", default=argparse.SUPPRESS)
    setup.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    source = setup.add_mutually_exclusive_group(required=True)
    source.add_argument("--xedit", type=Path)
    source.add_argument(
        "--refresh",
        action="store_true",
        help="verificar las copias y aceptar el código actualizado",
    )

    clean = sub.add_parser(
        "clean",
        allow_abbrev=False,
        help="revisar sesiones locales antiguas y copias fuera del índice",
    )
    clean.add_argument("--config", default=argparse.SUPPRESS)
    clean.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    clean.add_argument(
        "--keep-last", type=int, default=10, help="sesiones recientes que se conservan"
    )
    clean.add_argument(
        "--unused-admissions",
        action="store_true",
        help="incluir versiones de plugins fuera del índice",
    )
    clean.add_argument(
        "--old-snapshots",
        action="store_true",
        help="incluir todos los snapshots menos el último",
    )
    clean.add_argument(
        "--mcp-history",
        action="store_true",
        help="incluir los trabajos MCP terminados y sus respuestas antiguas respetando --keep-last",
    )
    clean.add_argument("--apply", action="store_true", help="eliminar los elementos seleccionados")

    _sub(sub, "mcp", "run the MCP server on stdio")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    try:
        return _execute(args)
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        if args.json and args.cmd != "mcp":
            return _emit(RunResult(ok=False, error=str(exc)), True)
        print("Error:", safety.clean_text(str(exc)), file=sys.stderr)
        return 1


def _execute(args: argparse.Namespace) -> int:
    if args.cmd == "mcp":
        from .mcp_server import serve

        return serve(args.config)

    if args.cmd == "setup":
        if args.refresh:
            from .maintenance import refresh

            print(json.dumps(refresh(Path(args.config or cfgmod.CONFIG_PATH)), indent=2))
        else:
            if args.config:
                raise ValueError("Usá --config únicamente con setup --refresh")
            path = cfgmod.setup(args.xedit)
            print(
                json.dumps({"ok": True, "config": str(path)})
                if args.json
                else f"Configured: {path}"
            )
        return 0
    cfg = cfgmod.load(Path(args.config) if args.config else None)
    if args.cmd == "clean":
        from .maintenance import clean

        report = clean(
            cfg,
            args.keep_last,
            args.unused_admissions,
            args.apply,
            args.old_snapshots,
            mcp_history=args.mcp_history,
        )
        print(json.dumps(safety.complete(report), indent=2))
        return 0 if report["ok"] else 1

    if args.cmd == "admit-snapshot":
        from . import admission

        try:
            result = admission.admit_snapshot(
                args.mo2, args.profile, cfg, data_dir=args.data, language=args.language
            )
        except (ValueError, OSError, RuntimeError, KeyError) as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        print(json.dumps(safety.complete(result), indent=2))
        return 0 if result.get("ok") else 1

    if args.cmd == "export":
        from . import patch as patch_mod

        report = patch_mod.export(
            cfg,
            args.output,
            proposal_id=args.id,
            name=args.name,
            timeout=args.timeout,
        )
        print(json.dumps(safety.complete(report), indent=2, ensure_ascii=False))
        return 0 if report.get("ok") else 1

    if args.cmd in (
        "enable-refresh",
        "disable-refresh",
        "preview-info",
        "approve-preview",
        "recover-publication",
    ):
        from . import publication, review

        if args.cmd == "preview-info":
            result = review.inspect(cfg, args.id)
        elif args.cmd == "approve-preview":
            result = review.approve(cfg, args.id, args.review_token)
        elif args.cmd == "recover-publication":
            publication.recover(cfg)
            result = {"ok": True}
        else:
            result = publication.allow_refresh(
                cfg, args.cmd == "enable-refresh", prune=getattr(args, "prune", False)
            )
        print(json.dumps(safety.complete(result), indent=2, ensure_ascii=False))
        return 0

    if args.cmd in ("enable-ai", "disable-ai"):
        from . import authoring

        if args.cmd == "enable-ai":
            permission = authoring.enable(
                cfg,
                args.output.absolute(),
                allow_replace=args.allow_replace,
                approval=args.require_approval,
            )
        else:
            permission = authoring.disable(cfg)
        permission["next"] = "Reiniciá el cliente de IA para que vea el cambio."
        print(json.dumps(safety.complete(permission), indent=2, ensure_ascii=False))
        return 0

    ops = Ops(cfg)
    if args.cmd == "capabilities":
        from .mcp_server import capabilities

        return _emit(RunResult(True, data=capabilities(cfg)), args.json)
    if args.cmd == "resolve":
        return _emit(ops.resolve(args.ident, args.plugin, args.profile, args.timeout), args.json)
    if args.cmd == "schema":
        return _emit(
            ops.schema(
                ident=args.ident,
                signature=args.signature,
                plugin=args.plugin,
                path=args.path,
                max_children=args.max_children,
                profile=args.profile,
                timeout=args.timeout,
                offset=args.offset,
            ),
            args.json,
        )
    if args.cmd in {
        "compare",
        "dependencies",
        "snapshot-diff",
        "batch-read",
        "verify-patch",
        "list-cycles",
        "patch",
    }:
        if args.profile and args.snapshot and args.snapshot != args.profile:
            raise ValueError("--profile y --snapshot difieren")
        args.snapshot = args.snapshot or args.profile
    if args.cmd == "compare":
        return _emit(
            ops.compare(
                {"ident": args.left, "plugin": args.left_plugin},
                {"ident": args.right, "plugin": args.right_plugin},
                args.snapshot,
                args.timeout,
            ),
            args.json,
        )
    if args.cmd in ("dependencies", "snapshot-diff"):
        from . import inspection

        data = (
            inspection.dependencies(cfg, args.plugin, args.snapshot)
            if args.cmd == "dependencies"
            else inspection.snapshot_diff(cfg, args.base, args.snapshot)
        )
        return _emit(RunResult(True, data=data), args.json)
    if args.cmd == "batch-read":
        requests = json.loads(args.requests.read_text(encoding="utf-8-sig"))
        return _emit(ops.batch_read(requests, args.snapshot, args.timeout), args.json)
    if args.cmd == "list-cycles":
        return _emit(ops.list_cycles(args.limit, args.snapshot, args.timeout), args.json)
    if args.cmd == "verify-patch":
        return _emit(ops.verify_patch(args.plugin, args.snapshot, args.timeout), args.json)
    if args.cmd == "patch":
        plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
        patched = ops.patch(
            plan,
            preview=args.preview,
            snapshot_id=args.snapshot,
            replace=args.replace,
            timeout=args.timeout,
            output=args.output.absolute() if args.output else None,
            progress=lambda stage: print(f"[{stage}]", file=sys.stderr),
        )
        print(json.dumps(safety.complete(patched.data), indent=2, ensure_ascii=False))
        return 0 if patched.ok else 1
    if args.cmd == "refresh-snapshot":
        return _emit(ops.refresh_snapshot(args.keep), args.json)
    if args.cmd == "contents":
        return _emit(ops.contents(args.plugin, args.profile, args.timeout), args.json)
    if args.cmd == "element":
        return _emit(
            ops.element(
                args.ident,
                path=args.path,
                plugin=args.plugin,
                max_children=args.max_children,
                offset=args.offset,
                profile=args.profile,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "references":
        return _emit(
            ops.references(
                args.ident,
                direction=args.direction,
                offset=args.offset,
                plugin=args.plugin,
                limit=args.limit,
                profile=args.profile,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "status":
        print(json.dumps(safety.complete(cfg.status()), indent=2))
        return 0

    if args.cmd == "selftest":
        return _emit(ops.selftest(args.profile, args.timeout), args.json)
    if args.cmd == "plugins":
        return _emit(ops.plugins(args.profile, args.timeout), args.json)
    if args.cmd in ("query", "scan"):
        fields = [(f, f) for f in args.field]
        where = None
        if getattr(args, "where", None):
            where = json.loads(args.where.read_text(encoding="utf-8-sig"))
            if not isinstance(where, dict):
                raise ValueError("--where requires a JSON object")
        return _emit(
            ops.query(
                args.signature,
                indexed=args.cmd == "scan",
                parent=getattr(args, "parent", None),
                where=where,
                plugin=args.plugin,
                edid_contains=args.edid_like,
                name_contains=args.name_like,
                limit=args.limit,
                offset=args.offset,
                fields=fields,
                profile=args.profile,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "record":
        return _emit(
            ops.record(
                args.ident,
                plugin=args.plugin,
                max_nodes=args.max_nodes,
                offset=args.offset,
                profile=args.profile,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "check":
        return _emit(
            ops.check(
                plugin=args.plugin,
                max_errors=args.max_errors,
                profile=args.profile,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "conflict":
        fields = [(f, f) for f in args.field]
        return _emit(
            ops.conflict(
                args.ident,
                plugin=args.plugin,
                fields=fields,
                max_nodes=args.max_nodes,
                offset=args.offset,
                profile=args.profile,
                snapshot_id=args.snapshot,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "conflicts":
        fields = [(f, f) for f in args.field]
        return _emit(
            ops.conflicts(
                args.signature,
                plugin=args.plugin,
                limit=args.limit,
                offset=args.offset,
                real_only=args.real_only,
                fields=fields,
                profile=args.profile,
                snapshot_id=args.snapshot,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "snapshot":
        return _emit(
            ops.snapshot(
                profile=args.profile,
                snapshot_id=args.snapshot,
                timeout=args.timeout,
            ),
            args.json,
        )
    if args.cmd == "propose":
        return _emit(
            ops.propose(
                args.ident,
                args.choose,
                plugin=args.plugin,
                profile=args.profile,
                snapshot_id=args.snapshot,
                timeout=args.timeout,
                persist=True,
            ),
            args.json,
        )
    if args.cmd == "proposal":
        return _emit(
            ops.show_proposal(args.id, approve=args.approve),
            args.json,
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
