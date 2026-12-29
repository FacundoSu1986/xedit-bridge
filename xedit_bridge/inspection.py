"""Consultas sobre manifiestos comprobados y comparaciones de registros completos."""

from __future__ import annotations

from . import admission, authoring, batch, fsx, ops, pascal
from .config import Config, Profile
from .runner import RunResult


def dependencies(cfg: Config, plugin: str, snapshot_id: str | None = None) -> dict:
    prof = admission.snapshot_for(cfg, snapshot_id)
    name = ops._in_order(prof, ops._plugin_name(plugin))
    if not name or not prof.masters:
        raise ValueError("Expected a plugin and a full snapshot")
    children: dict[str, list[str]] = {n: [] for n in prof.plugins}
    for child in prof.plugins:
        for parent in prof.masters[child]:
            children[parent].append(child)

    def closure(graph: dict[str, list[str]], start: str) -> list[str]:
        pending = graph[start].copy()
        visited: set[str] = set()
        while pending:
            node = pending.pop()
            if node == start:
                raise ValueError("Cycle in snapshot dependencies")
            if node not in visited:
                visited.add(node)
                pending.extend(graph[node])
        return [n for n in prof.plugins if n in visited]

    return {
        "source": "snapshot_manifest",
        "snapshot_id": prof.snapshot_id,
        "plugin": name,
        "direct_masters": prof.masters[name],
        "masters": closure(prof.masters, name),
        "direct_dependents": children[name],
        "dependents": closure(children, name),
    }


def _origin(prof: Profile) -> dict:
    path = prof.data_path.parent / "manifest.json"
    fsx.physical(path)
    manifest = fsx.read(path)
    return {key: manifest.get(key) for key in ("source", "instance", "profile")}


def snapshot_diff(cfg: Config, base_snapshot_id: str, snapshot_id: str | None = None) -> dict:
    if not base_snapshot_id:
        raise ValueError("base_snapshot_id is required")
    before = admission.snapshot_for(cfg, base_snapshot_id)
    after = admission.snapshot_for(cfg, snapshot_id)
    old = {n.casefold(): n for n in before.plugins}
    new = {n.casefold(): n for n in after.plugins}
    added = [n for key, n in new.items() if key not in old]
    removed = [n for key, n in old.items() if key not in new]
    # Al insertar un archivo no se reordenan automáticamente todos los que le siguen.
    common = [key for key in new if key in old]
    prior = {key: i for i, key in enumerate(k for k in old if k in new)}
    reordered = [
        {"plugin": new[k], "from": prior[k], "to": i} for i, k in enumerate(common) if prior[k] != i
    ]
    changed = []
    for key in common:
        a = before.entries[old[key]]["sha256"]
        b = after.entries[new[key]]["sha256"]
        if a != b:
            changed.append({"plugin": new[key], "before": a, "after": b})
    strings = [
        name
        for name in sorted(before.strings.keys() | after.strings.keys())
        if before.strings.get(name, {}).get("sha256") != after.strings.get(name, {}).get("sha256")
    ]
    same = not (
        added
        or removed
        or reordered
        or changed
        or strings
        or before.language != after.language
        or before.missing_strings != after.missing_strings
    )
    left, right = _origin(before), _origin(after)
    return {
        "source": "snapshot_manifests",
        "base_snapshot_id": before.snapshot_id,
        "snapshot_id": after.snapshot_id,
        "before": left,
        "after": right,
        "same_origin": left == right,
        "same_content": same,
        "added": added,
        "removed": removed,
        "changed": changed,
        "reordered": reordered,
        "positions": "zero_based_among_shared_plugins",
        "language_before": before.language,
        "language_after": after.language,
        "changed_strings": strings,
        "missing_strings_before": before.missing_strings,
        "missing_strings_after": after.missing_strings,
    }


def compare(
    api: ops.Ops,
    left: dict,
    right: dict,
    snapshot_id: str | None = None,
    timeout: int | None = None,
) -> RunResult:
    """Dos árboles en una misma ejecución y numeración, excluyendo datos que recalcula el motor."""
    prof = admission.snapshot_for(api.cfg, snapshot_id)
    tasks = []
    for side in (left, right):
        if not isinstance(side, dict) or "ident" not in side or set(side) - {"ident", "plugin"}:
            raise ValueError("Each side needs ident and optionally plugin")
        at = api._locate(side["ident"], side.get("plugin"), None, prof.snapshot_id)
        if at.prof.snapshot_id != prof.snapshot_id:
            raise ValueError("Cannot mix snapshots")
        body = pascal.body_record(at.value, at.kind, at.plugin, authoring.MAX_NODES, at.version)
        tasks.append(batch.Task("record", side, body, authoring.MAX_NODES))
    result = batch.run(api, prof, tasks, timeout)
    if not result.ok:
        return result
    sides = []
    trees = []
    for row in result.data["results"]:
        records = row.get("record", [])
        if (
            len(records) != 1
            or row.get("truncated")
            or row.get("tree_truncated")
            or not records[0].get("tree")
            or len(records[0]["tree"]) != records[0].get("nodes")
        ):
            raise ValueError("Cannot compare incomplete record trees")
        sides.append({k: v for k, v in records[0].items() if k != "tree"})
        trees.append(records[0]["tree"])
    a, b = sides
    if a["sig"] != b["sig"]:
        raise ValueError("Compare records with the same signature")
    changes = authoring.changes(*trees)
    result.data = {
        "snapshot_id": prof.snapshot_id,
        "left": a,
        "right": b,
        "engine_sessions": 1,
        "order_matches": True,
        "same_record": a["record_key"] == b["record_key"],
        "identical": not changes,
        "scope": "editable_content",
        "count": len(changes),
        "changes": changes,
    }
    return result
