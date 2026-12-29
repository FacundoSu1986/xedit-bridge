"""Lecturas acotadas sobre una única carga de SSEEdit.

El compilador solo acepta operaciones de lectura conocidas. El texto de los
plugins y los argumentos del cliente nunca se interpretan como programas.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import filters, ops, pascal, schema
from .config import Profile
from .runner import RunResult

MAX_CALLS = 32
MAX_BODY = 512_000
MAX_ROWS = 12_000

# También genera el esquema de cada variante de xedit_batch_read.
OPERATIONS = (
    "plugins",
    "plugin_contents",
    "resolve",
    "schema",
    "record",
    "element",
    "references",
    "conflict",
    "query",
    "scan",
    "conflicts",
)


@dataclass
class Task:
    op: str
    params: dict
    body: str
    units: int = 1

    def decode(self, data: dict) -> None:
        if self.op == "record":
            for item in data.get("record", []):
                ops.Ops._note_version(item)
        if self.op in ("element", "schema"):
            ops.Ops._note_version(data)
        if self.op == "schema":
            schema.describe(data)
        if self.op == "conflict":
            fields = self.params.get("fields", [])
            data.update(fields=fields, diff=ops.diff_versions(data["versions"], fields))
        ops.Ops._paged(RunResult(True, data=data), self.params.get("offset", 0))


def compile_item(api: ops.Ops, prof: Profile, item: dict[str, Any]) -> Task:
    op = item.get("op")
    if op not in OPERATIONS:
        raise ValueError(f"Unknown read operation: {op}")
    allowed = {"op"}
    if op != "plugins":
        allowed.add("plugin")
    if op in ("record", "element", "schema", "references", "conflict", "resolve"):
        allowed.add("ident")
    if op in ("query", "scan", "conflicts", "conflict"):
        allowed.add("fields")
    if op in ("query", "scan", "conflicts", "schema"):
        allowed.add("signature")
    if op in ("element", "schema"):
        allowed.update(("path", "max_children"))
    if op in ("query", "scan"):
        allowed.update(("edid_contains", "name_contains"))
    if op == "scan":
        allowed.update(("parent", "where"))
    if op == "conflicts":
        allowed.add("real_only")
    if op == "references":
        allowed.add("direction")
    if op in ("references", "query", "scan", "conflicts"):
        allowed.add("limit")
    if op in ("record", "conflict"):
        allowed.add("max_nodes")
    if op not in ("plugins", "plugin_contents", "resolve"):
        allowed.add("offset")
    if unknown := item.keys() - allowed:
        raise ValueError(f"Unsupported {op} arguments: {sorted(unknown)}")
    plugin = ops._in_order(prof, ops._plugin_name(item.get("plugin")))
    offset = ops._bounded("offset", item.get("offset", 0), ops.OFFSET_RANGE)
    limit = ops._bounded("limit", item.get("limit", 100), ops.LIMIT_RANGE)
    nodes = ops._bounded("max_nodes", item.get("max_nodes", 400), ops.NODES_RANGE)
    children = ops._bounded("max_children", item.get("max_children", 200), ops.LIMIT_RANGE)
    raw = item.get("fields", [])
    if not isinstance(raw, list) or not all(isinstance(f, str) for f in raw):
        raise ValueError("fields must be an array of paths")
    fields = ops._validate_fields([(f, f) for f in raw])
    if op == "plugins":
        return Task(op, item, pascal.body_plugins(), len(prof.plugins))
    if op == "plugin_contents":
        if not plugin:
            raise ValueError("plugin is required")
        return Task(op, item, pascal.body_contents(plugin))
    if op == "schema" and "ident" not in item:
        if plugin or "path" in item or offset:
            raise ValueError("schema needs ident for path, plugin or offset")
        sig = ops._signature(item["signature"]) if "signature" in item else ""
        return Task(op, item, pascal.body_definitions(sig), 200)
    if op in ("query", "scan", "conflicts"):
        sig = ops._signature(item["signature"]) if "signature" in item else "*"
        if sig == "*" and op != "scan":
            raise ValueError("signature is required")
        if op == "conflicts":
            real = item.get("real_only", False)
            if not isinstance(real, bool):
                raise ValueError("real_only must be boolean")
            return Task(
                op,
                item,
                pascal.body_conflicts_scan(sig, plugin, limit, fields, real, offset),
                limit,
            )
        ancestor = None
        if "parent" in item:
            owner, kind, value = ops.parse_ident(item["parent"], None)
            if not owner or kind != "formid":
                raise ValueError("parent requires Plugin.esp:localID")
            ancestor = (owner, kind, value)
        if "where" in item and not isinstance(item["where"], dict):
            raise ValueError("where must be an object")
        where = filters.normalize(item.get("where"), prof)
        if where:
            item = {**item, "where": where}
        terms = [
            ops._text(k, item.get(k), ops.MAX_IDENT) for k in ("edid_contains", "name_contains")
        ]
        return Task(
            op,
            item,
            pascal.body_query(
                sig,
                plugin,
                terms[0],
                limit,
                fields,
                terms[1],
                offset,
                op == "scan",
                ancestor,
                where,
            ),
            limit,
        )
    at = api._locate(item.get("ident"), plugin, None, prof.snapshot_id)
    if at.prof.snapshot_id != prof.snapshot_id:
        raise ValueError("A batch cannot mix snapshots")
    if op == "resolve":
        return Task(op, item, pascal.body_resolve(at.value, at.kind, at.plugin, at.version), 100)
    if op == "references":
        return Task(
            op,
            item,
            pascal.body_references(
                at.value,
                at.kind,
                at.plugin,
                limit,
                at.version,
                offset,
                item.get("direction", "incoming"),
            ),
            limit,
        )
    if op in ("element", "schema"):
        if "signature" in item:
            raise ValueError("Choose signature or ident")
        return Task(
            op,
            item,
            pascal.body_element(
                at.value,
                at.kind,
                at.plugin,
                ops._path(item.get("path")),
                children,
                at.version,
                offset,
            ),
            children,
        )
    if op == "conflict":
        return Task(
            op,
            item,
            pascal.body_conflict(at.value, at.kind, at.plugin, fields, nodes, at.version, offset),
            nodes,
        )
    return Task(
        op, item, pascal.body_record(at.value, at.kind, at.plugin, nodes, at.version, offset), nodes
    )


def compile_tasks(api: ops.Ops, prof: Profile, requests: list) -> list[Task]:
    if not isinstance(requests, list) or not 1 <= len(requests) <= MAX_CALLS:
        raise ValueError(f"Expected 1..{MAX_CALLS} read requests")
    tasks = []
    for i, row in enumerate(requests):
        if not isinstance(row, dict):
            raise ValueError(f"requests[{i}] must be an object")
        try:
            tasks.append(compile_item(api, prof, row))
        except ValueError as exc:
            raise ValueError(f"requests[{i}]: {exc}") from exc
    if sum(t.units for t in tasks) > MAX_ROWS or sum(len(t.body) for t in tasks) > MAX_BODY:
        raise ValueError("Batch too large. Reduce the number of requests or their limits.")
    return tasks


def run(api: ops.Ops, prof: Profile, tasks: list[Task], timeout: int | None) -> RunResult:
    body = pascal.body_batch([(t.op, t.body) for t in tasks])
    return decode(prof, tasks, api._run(body, prof, timeout))


def decode(prof: Profile, tasks: list[Task], result: RunResult) -> RunResult:
    if not result.ok:
        return result
    data = result.data
    order = [n.lower() for n in data.pop("loaded_order", []) if n.lower() != "skyrimse.exe"]
    data["order_matches"] = order == [n.lower() for n in prof.plugins]
    results = data.get("results", [])
    if (
        not data["order_matches"]
        or len(results) != len(tasks)
        or any(
            not isinstance(row, dict)
            or row.get("index") != index
            or row.get("op") != task.op
            or type(row.get("ok")) is not bool
            for index, (task, row) in enumerate(zip(tasks, results, strict=True))
        )
    ):
        return RunResult(
            False,
            error="The engine returned a different order or an incomplete batch",
            data={"complete": False, "order_matches": data["order_matches"]},
            duration=result.duration,
        )
    failed = []
    for task, row in zip(tasks, results, strict=True):
        row["snapshot_id"] = prof.snapshot_id
        if row["ok"]:
            task.decode(row)
        else:
            row["error_code"] = "READ_FAILED"
            failed.append(row["index"])
    data.update(ok=not failed, complete=not failed, failed_indexes=failed, engine_sessions=1)
    if failed:
        result.ok = False
        result.error = f"Some reads failed: {failed}"
    return result
