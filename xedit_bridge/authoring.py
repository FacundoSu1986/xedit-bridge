"""Creación de parches a partir de un plan: lo que una IA necesita para modear.

La regla es siempre la misma: nunca se modifica un plugin existente. Cada plan produce un
plugin **nuevo** con overrides, copias y registros nuevos, y solo se publica en la carpeta
que eligió la persona con ``bridge.py enable-ai``. Etapas:

1. ``inputs``: validar el plan completo sin abrir el motor;
2. ``create``: una sesión propia arma el parche en una copia privada del orden de carga;
3. ``verify``: otra sesión lee el archivo escrito y se compara campo por campo;
4. ``native_check``: ``CheckForErrors``; solo se aceptan errores que el original ya tenía;
5. ``publish``: copia atómica a la carpeta de salida.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import admission, authoring_pas, fsx, labgate, native, ops
from .config import Config, Profile
from .patch import Staging, _finish, _normalize_value, _stage, lost_text, publish
from .runner import Bridge, RunResult

SETTINGS = "authoring.json"
LEDGER = "authored.json"

MAX_RECORDS = 200
MAX_EDITS = 2000
MAX_NODES = 20_000
MAX_VALUE = 8192
MAX_REPORTED = 60

ACTIONS = ("set", "flags", "add", "remove", "copy")
OPS = ("override", "copy", "new")
#: Registros que necesitan una celda, un mundo o un diálogo contenedor: el motor no los
#: puede crear sueltos. Sí se pueden copiar o modificar a partir de uno existente.
NOT_CREATABLE = frozenset(
    "ACHR ACRE CELL GRUP INFO LAND NAVI NAVM PARW PBAR PBEA PCON PFLA PGRD PHZD PMIS REFR "
    "TES4 WRLD".split()
)
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\- ]{0,63}\.esp", re.IGNORECASE)
_KEY_RE = re.compile(r"[A-Za-z0-9_\-]{1,64}")
_EDID_RE = re.compile(r"[A-Za-z0-9_]{1,128}")
_PLUGIN_REF_RE = re.compile(r"(?i)[^\\/:*?\"<>|]+\.es[pml]:(?:0x)?[0-9a-f]{1,6}")
_FORMID_RE = re.compile(r"\b[0-9A-Fa-f]{8}\b")
_INDEX_RE = re.compile(r"\[\d+\]")
#: Datos que el motor recalcula al escribir el archivo; no son contenido del mod.
_BOOKKEEPING = ("version control info", "data size")


# --------------------------------------------------------------------------- permiso local


def settings(cfg: Config) -> dict[str, Any] | None:
    """Permiso de escritura dado por la persona en esta instalación, o ``None``."""
    path = cfg.root / SETTINGS
    fsx.physical(path)
    if not path.is_file():
        return None
    data = fsx.read(path)
    if (
        not isinstance(data, dict)
        or data.get("format") != 1
        or not isinstance(data.get("output"), str)
        or not Path(data["output"]).is_absolute()
    ):
        raise ValueError("Permiso de escritura inválido. Ejecutá 'bridge.py enable-ai' otra vez.")
    return data


def _ledger(cfg: Config) -> dict[str, dict]:
    path = cfg.root / LEDGER
    fsx.physical(path)
    data = fsx.read(path) if path.is_file() else {}
    if not isinstance(data, dict):
        raise ValueError(f"{LEDGER} inválido")
    return data


def _plugins_in(folder: Path) -> list[Path]:
    return sorted(
        p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".esp", ".esm", ".esl")
    )


def enable(cfg: Config, output: Path) -> dict[str, Any]:
    """Permitir que el cliente MCP cree parches, solo dentro de ``output``."""
    output = Path(output)
    if not output.is_absolute():
        raise ValueError("La carpeta de salida debe ser una ruta absoluta")
    fsx.physical(output)
    if output.resolve().is_relative_to(cfg.root.resolve()):
        raise ValueError("La carpeta de salida no puede estar dentro de .bridge")
    if output.is_dir():
        plugins = _plugins_in(output)
        if any(p.name.lower() == "skyrim.esm" for p in plugins):
            raise ValueError(
                "Esa es la carpeta Data del juego. Elegí una carpeta propia para los parches, "
                "por ejemplo un mod nuevo de MO2: <MO2>\\mods\\Parches IA"
            )
        ledger = _ledger(cfg)
        foreign = [p.name for p in plugins if p.name.lower() not in ledger]
        if foreign:
            raise ValueError(
                "La carpeta de salida ya tiene plugins de otro origen ("
                + ", ".join(foreign[:5])
                + "). Elegí una carpeta vacía."
            )
    output.mkdir(parents=True, exist_ok=True)
    fsx.replace(cfg.root / SETTINGS, {"format": 1, "output": str(output)})
    return {"ok": True, "enabled": True, "output": str(output)}


def disable(cfg: Config) -> dict[str, Any]:
    path = cfg.root / SETTINGS
    fsx.physical(path)
    path.unlink(missing_ok=True)
    return {"ok": True, "enabled": False}


# --------------------------------------------------------------------------- plan


class PlanError(ValueError):
    """El plan no es válido. El mensaje dice qué parte corregir."""


def _need(condition: bool, where: str, message: str) -> None:
    if not condition:
        raise PlanError(f"{where}: {message}")


def _known(item: Any, where: str, allowed: tuple[str, ...]) -> dict:
    _need(isinstance(item, dict), where, "must be an object")
    extra = sorted(set(item) - set(allowed))
    _need(not extra, where, f"unknown properties {extra}; allowed: {', '.join(allowed)}")
    return item


def _string(value: Any, where: str, limit: int) -> str:
    _need(isinstance(value, str), where, "must be a string")
    _need(len(value) <= limit, where, f"too long ({len(value)} > {limit} characters)")
    return value


def _segments(path: Any, where: str) -> list[str]:
    text = _string(path, f"{where}.path", ops.MAX_PATH).strip().strip("\\")
    segs = text.split("\\")
    _need(bool(text) and all(segs), where, "path is empty or has empty segments")
    _need(not any(set(seg) == {"."} for seg in segs), where, "relative segments are not allowed")
    if segs[0].lower() == "record header":
        _need(
            len(segs) == 2 and segs[1].lower() == "record flags",
            where,
            "only 'Record Header\\Record Flags' can be changed in the record header",
        )
    return segs


def _reference(value: Any, where: str, keys: set[str]) -> dict[str, Any]:
    """Convertir una referencia escrita por la persona o la IA en un objeto sin ambigüedad."""
    if value is None or (isinstance(value, str) and value.strip().upper() == "NULL"):
        return {"null": True}
    text = _string(value, where, ops.MAX_IDENT).strip()
    if text.startswith("@"):
        _need(text[1:] in keys, where, f"unknown record key {text!r}")
        return {"key": text[1:]}
    try:
        plugin, kind, ident = ops.parse_ident(text)
    except ValueError as exc:
        raise PlanError(f"{where}: {exc}") from None
    if kind == "formid" and plugin is None:
        _need(
            bool(ops.HEX8_RE.match(ident)),
            where,
            f"local FormID {ident!r} needs its plugin, e.g. Skyrim.esm:{ident}",
        )
    return {"file": plugin or "", "kind": kind, "value": ident}


def _value(item: dict, where: str, keys: set[str]) -> dict[str, Any]:
    """``value`` o ``ref``. Un ``value`` con forma de referencia se trata como tal."""
    _need(("value" in item) != ("ref" in item), where, "needs exactly one of 'value' or 'ref'")
    if "ref" in item:
        return {"ref": _reference(item["ref"], f"{where}.ref", keys)}
    return _plain(item["value"], f"{where}.value", keys)


def _plain(raw: Any, where: str, keys: set[str]) -> dict[str, Any]:
    if raw is None:
        return {"ref": {"null": True}}
    if isinstance(raw, bool):
        raise PlanError(f"{where}: use the option name or 0/1, not true/false")
    if isinstance(raw, (int, float)):
        return {"value": repr(raw)}
    text = _string(raw, where, MAX_VALUE)
    if text.startswith("@") or _PLUGIN_REF_RE.fullmatch(text.strip()):
        return {"ref": _reference(text, where, keys)}
    _need(not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text), where, "has control characters")
    return {"value": text}


def _names(raw: Any, where: str) -> list[str]:
    raw = [] if raw is None else raw
    _need(isinstance(raw, list) and len(raw) <= 64, where, "must be a list of up to 64 names")
    return [_string(name, where, 256) for name in raw]


def _edit(raw: Any, where: str, keys: set[str], own: dict | None) -> dict[str, Any]:
    """``own`` es el registro original cuando el plan hace una copia nueva."""
    allowed = ("action", "path", "value", "ref", "fields", "on", "off", "from", "record")
    item = _known(raw, where, allowed)
    action = item.get("action", "set")
    _need(action in ACTIONS, where, f"action must be one of {', '.join(ACTIONS)}")
    segs = _segments(item.get("path"), where)
    out: dict[str, Any] = {"action": action, "path": "\\".join(segs), "segs": segs}
    used = {"action", "path"}
    if action == "set":
        out.update(_value(item, where, keys))
        used |= {"value", "ref"}
    elif action == "flags":
        out["on"], out["off"] = (
            _names(item.get("on"), f"{where}.on"),
            _names(item.get("off"), f"{where}.off"),
        )
        _need(bool(out["on"] or out["off"]), where, "needs 'on' and/or 'off' flag names")
        if segs[0].lower() == "record header":
            _need(
                "deleted" not in {name.strip().lower() for name in out["on"]},
                where,
                "deleting records breaks other mods and saves; use the flag 'Initially Disabled'",
            )
        used |= {"on", "off"}
    elif action == "add":
        if "fields" in item:
            fields = item["fields"]
            _need(isinstance(fields, dict) and 0 < len(fields) <= 64, where, "'fields' is empty")
            _need(not {"value", "ref"} & set(item), where, "use 'fields' or 'value', not both")
            out["fields"] = [
                {
                    "path": "\\".join(_segments(name, f"{where}.fields")),
                    "segs": _segments(name, f"{where}.fields"),
                    **_plain(value, f"{where}.fields[{name!r}]", keys),
                }
                for name, value in fields.items()
            ]
        else:
            out.update(_value(item, where, keys))
        used |= {"value", "ref", "fields"}
    elif action == "remove":
        if "value" in item or "ref" in item:
            found = _value(item, where, keys)
            _need(
                "ref" in found and "null" not in found["ref"],
                where,
                "to remove one entry of a list, give the record it points to; to remove an "
                "element give only its path",
            )
            out.update(found)
        used |= {"value", "ref"}
    else:
        out["from"] = ""
        if item.get("from") is not None:
            out["from"] = ops._plugin_name(_string(item["from"], f"{where}.from", 255))
        if item.get("record") is not None:
            out["ident"] = _reference(item["record"], f"{where}.record", keys)
            _need("null" not in out["ident"], where, "'record' is empty")
        elif own:
            out["ident"] = own
        _need(
            bool(out["from"] or "ident" in out),
            where,
            "action 'copy' needs 'from' (a plugin that has this record) and/or 'record'",
        )
        used |= {"from", "record"}
    extra = sorted(set(item) - used)
    _need(not extra, where, f"{extra} not used by action {action!r}")
    return out


def compile_plan(plan: Any) -> dict[str, Any]:
    """Validar el plan completo y dejarlo en la forma que lee el programa Pascal."""
    plan = _known(plan, "plan", ("name", "light", "author", "description", "records"))
    name = _string(plan.get("name"), "plan.name", 80).strip()
    if "." + name.rpartition(".")[2].lower() not in (".esp", ".esm", ".esl"):
        name += ".esp"
    _need(
        bool(_NAME_RE.fullmatch(name)),
        "plan.name",
        "use letters, digits, spaces, dots, - or _ and the extension .esp",
    )
    light = plan.get("light", True)
    _need(isinstance(light, bool), "plan.light", "must be true or false")
    records = plan.get("records")
    _need(
        isinstance(records, list) and 0 < len(records) <= MAX_RECORDS,
        "plan.records",
        f"needs between 1 and {MAX_RECORDS} records",
    )
    assert isinstance(records, list)
    keys: list[str] = []
    for i, raw in enumerate(records):
        where = f"records[{i}]"
        _need(isinstance(raw, dict), where, "must be an object")
        key = raw.get("key", f"r{i + 1}")
        _need(isinstance(key, str) and bool(_KEY_RE.fullmatch(key)), where, "invalid 'key'")
        _need(key not in keys, where, f"key {key!r} is repeated")
        keys.append(key)
    known, total, compiled = set(keys), 0, []
    for i, raw in enumerate(records):
        where = f"records[{i}]"
        fields = ("op", "record", "signature", "editor_id", "key", "from", "edits")
        item = _known(raw, where, fields)
        op = item.get("op", "override")
        _need(op in OPS, where, f"op must be one of {', '.join(OPS)}")
        edid = _string(item.get("editor_id") or "", f"{where}.editor_id", 128)
        out: dict[str, Any] = {"key": keys[i], "op": op, "sig": "", "editor_id": edid, "from": ""}
        if op == "new":
            sig = _string(item.get("signature"), f"{where}.signature", 4).upper()
            _need(bool(ops.SIGNATURE_RE.match(sig)), where, "signature must be 4 characters")
            _need(
                sig not in NOT_CREATABLE,
                where,
                f"{sig} cannot be created on its own; use op 'copy' or 'override'",
            )
            _need(
                not {"record", "from"} & set(item),
                where,
                "op 'new' does not use 'record' or 'from'",
            )
            out["sig"] = sig
        else:
            _need("signature" not in item, where, "'signature' is only for op 'new'")
            _need(item.get("record") is not None, where, "needs 'record'")
            ident = _reference(item["record"], f"{where}.record", set())
            _need("null" not in ident, where, "needs 'record'")
            out["ident"] = ident
            if item.get("from") is not None:
                out["from"] = ops._plugin_name(_string(item["from"], f"{where}.from", 255))
        if op != "override":
            _need(bool(_EDID_RE.fullmatch(edid)), where, "needs a unique 'editor_id' (A-Z, 0-9, _)")
        elif edid:
            raise PlanError(f"{where}: changing the EditorID of an existing record breaks scripts")
        edits = item.get("edits") or []
        _need(isinstance(edits, list), where, "'edits' must be a list")
        total += len(edits)
        _need(total <= MAX_EDITS, "plan", f"at most {MAX_EDITS} edits")
        own = out.get("ident") if op == "copy" else None
        out["edits"] = [_edit(e, f"{where}.edits[{j}]", known, own) for j, e in enumerate(edits)]
        _need(
            bool(edits) or op != "override" or bool(out["from"]),
            where,
            "an override without edits changes nothing",
        )
        compiled.append(out)
    return {
        "patch": name,
        "light": light,
        "author": _string(plan.get("author") or "", "plan.author", 200),
        "description": _string(plan.get("description") or "", "plan.description", 1000),
        "max_nodes": MAX_NODES,
        "records": compiled,
    }


# --------------------------------------------------------------------------- comparaciones


def _content(nodes: list[dict]) -> list[tuple[str, str]]:
    """(ruta, valor) de un registro, sin los datos que el motor recalcula al guardar."""
    out = []
    for node in nodes:
        path = str(node.get("p", ""))
        if path and not any(word in path.lower() for word in _BOOKKEEPING):
            out.append((path, _normalize_value(str(node.get("v", "")))))
    return out


def _canonical(pairs: list[tuple[str, str]]) -> Any:
    """Árbol comparable: el orden de las entradas de una lista no cuenta, su contenido sí.

    El motor reordena las listas ordenadas (keywords, ingredientes) al guardar.
    """
    root: dict[str, Any] = {"v": "", "c": {}}
    for path, value in pairs:
        node = root
        for seg in path.split("\\"):
            node = node["c"].setdefault(seg, {"v": "", "c": {}})
        node["v"] = value

    def freeze(node: dict) -> Any:
        children = [(_INDEX_RE.sub("[]", k), freeze(c)) for k, c in node["c"].items()]
        return (node["v"], tuple(sorted(children, key=repr)))

    return freeze(root)


def changes(before: list[dict], after: list[dict]) -> list[dict[str, str]]:
    """Diferencias legibles entre dos versiones de un registro."""
    old, new = _content(before), _content(after)

    def loose(pair: tuple[str, str]) -> tuple[str, str]:
        return _INDEX_RE.sub("[]", pair[0]), pair[1]

    common = Counter(map(loose, old)) & Counter(map(loose, new))

    def rest(pairs: list[tuple[str, str]]) -> dict[str, str]:
        budget = common.copy()
        out = {}
        for pair in pairs:
            if budget[loose(pair)] > 0:
                budget[loose(pair)] -= 1
            else:
                out[pair[0]] = pair[1]
        return out

    left, right = rest(old), rest(new)
    result = []
    paths = [*right, *(p for p in left if p not in right)]
    for path in paths:
        if path.lower().startswith("record header") and "flags" not in path.lower():
            continue  # Un registro nuevo siempre tiene otro FormID: no es un cambio pedido.
        empty = not (left.get(path) or right.get(path))
        if empty and (
            path.lower().startswith("record header")
            or any(other.startswith(path + "\\") for other in paths)
        ):
            continue  # Grupo vacío: sus campos ya se informan.
        entry = {"path": path}
        if path in left:
            entry["before"] = left[path]
        if path in right:
            entry["after"] = right[path]
        result.append(entry)
    return result


#: Listas con contador propio. Uno equivocado puede cerrar el juego y no es un error para el motor.
_COUNTERS = {
    "KWDA - Keywords": "KSIZ - Keyword Count",
    "Items": "COCT - Count",
    "Leveled List Entries": "LLCT - Count",
    "Actor Effects": "SPCT - Count",
    "Perks": "PRKZ - Perk Count",
}


def _bad_counters(nodes: list[dict]) -> list[str]:
    """Contadores que no coinciden con la cantidad de entradas de su lista."""
    values = {str(n.get("p", "")): str(n.get("v", "")) for n in nodes}
    children = Counter(path.rpartition("\\")[0] for path in values)
    problems = []
    for path in values:
        parent, _, name = path.rpartition("\\")
        if name in _COUNTERS:
            counter = f"{parent}\\{_COUNTERS[name]}" if parent else _COUNTERS[name]
            got = values.get(counter, "missing")
            if got != str(children[path]):
                problems.append(f"{counter} is {got} but the list has {children[path]} entries")
    return problems


def _planned(path: str, record: dict) -> bool:
    """¿El cambio cae dentro de un elemento que el plan pidió tocar?"""
    top = path.split("\\")[0].lower()
    if top.startswith("edid") and record["editor_id"]:
        return True
    if "count" in top or "formid" in path.lower():
        return True
    for edit in record["edits"]:
        first = edit["segs"][0].lower()
        if top == first or top.startswith(first[:4] + " - ") or first.startswith(top[:4] + " - "):
            return True
    return False


def _accepted(got: str, want: str) -> bool:
    """¿El motor guardó el valor pedido? Los decimales se guardan con precisión simple."""
    left, right = (" ".join(str(x).split()).lower() for x in (got, want))
    if left == right:
        return True
    try:
        number = float(right)
    except ValueError:
        return False
    try:
        stored = float(left)
    except ValueError:
        # Una opción pedida por número se muestra con su nombre.
        return right.isdigit() and bool(left)
    return abs(stored - number) <= 1e-5 * max(1.0, abs(number))


def _check_edits(record: dict, result: dict) -> list[str]:
    errors = []

    def compare(want: dict, got: dict, where: str) -> None:
        if "value" in want and not _accepted(got.get("after", ""), want["value"]):
            errors.append(
                f"{where}: asked for {want['value']!r} but the engine stored {got.get('after', '')!r}"
            )

    for j, (edit, got) in enumerate(zip(record["edits"], result.get("edits") or [], strict=False)):
        where = f"record {record['key']}, edit {j + 1} ({edit['path']})"
        if edit["action"] in ("set", "add") and "fields" not in edit:
            compare(edit, got, where)
        for want, sub in zip(edit.get("fields") or [], got.get("fields") or [], strict=False):
            compare(want, sub, f"{where}, field {want['path']}")
        if edit["action"] == "copy" and got.get("want"):
            pair = [got["want"], got.get("got") or [{}]]
            roots = [_normalize_value(str(tree[0].get("v", ""))) for tree in pair]
            trees = [_canonical(_content(tree)) for tree in pair]
            if roots[0] != roots[1] or trees[0] != trees[1]:
                errors.append(f"{where}: the copied element is not the same as its source")
    return errors


def _description(text: str) -> str:
    # El índice de carga cambia entre sesiones con distintos plugins; el error es el mismo.
    return " ".join(_FORMID_RE.sub("#", _normalize_value(text)).split())


# --------------------------------------------------------------------------- ejecución


def _published(cfg: Config, name: str, output: Path) -> dict | None:
    """Entrada propia de un parche ya publicado que nadie modificó después."""
    entry = _ledger(cfg).get(name.lower())
    target = output / name
    if not entry or not target.is_file() or fsx.sha(target) != entry.get("sha256"):
        return None
    return entry


def _base(cfg: Config, prof: Profile, name: str) -> tuple[Profile, bool]:
    """Orden de carga sobre el que se construye: sin la versión anterior del mismo parche."""
    order = list(prof.load_order or [])
    existing = next((n for n in order if n.lower() == name.lower()), None)
    if existing is None:
        return prof, False
    entry = _ledger(cfg).get(name.lower())
    if not entry or entry.get("sha256") != prof.entries[existing]["sha256"]:
        raise ValueError(f"{name} already exists in the load order and was not created here")
    parents = prof.masters or {}
    users = [n for n, needs in parents.items() if existing in needs]
    if users:
        raise ValueError(f"{name} cannot be rebuilt: {', '.join(users)} depend on it")
    order.remove(existing)
    return (
        Profile(
            order[-1],
            prof.data_path,
            order,
            {n: e for n, e in prof.entries.items() if n != existing},
            snapshot_id=prof.snapshot_id,
            load_order=order,
            masters={n: m for n, m in parents.items() if n != existing},
            strings=dict(prof.strings),
            language=prof.language,
            missing_strings=list(prof.missing_strings),
        ),
        True,
    )


def build(
    cfg: Config,
    plan: Any,
    *,
    preview: bool = False,
    replace: bool = False,
    snapshot_id: str | None = None,
    timeout: int | None = None,
    output: Path | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Crear y verificar un parche. Con ``preview`` se hace todo menos publicarlo."""
    report: dict[str, Any] = {"ok": False, "preview": preview, "errors": [], "stages": {}}
    try:
        compiled = compile_plan(plan)
        report["name"] = compiled["patch"]
        cfg.bound_timeout(timeout)
        if output is None and not preview:
            allowed = settings(cfg)
            if allowed is None:
                raise ValueError(
                    "La escritura no está habilitada. La persona debe ejecutar: "
                    "bridge.py enable-ai --output <carpeta para los parches>"
                )
            output = Path(allowed["output"])
    except (ValueError, OSError, fsx.IntegrityChanged) as exc:
        report["errors"].append(f"inputs: {exc}")
        _stage(report, "inputs", False, error=str(exc))
        return report
    patch_root = cfg.work_dir / "patches" / uuid4().hex[:16]
    fsx.physical(patch_root)
    patch_root.mkdir(parents=True, exist_ok=False)
    job = _Build(cfg, compiled, report, patch_root, timeout, progress or (lambda _stage: None))
    try:
        fsx.write(patch_root / "plan.json", plan)
        job.run(snapshot_id, None if preview else output, replace)
    except _Stop:
        pass
    except (ValueError, OSError, RuntimeError) as exc:
        job.fail(job.stage, str(exc))
    finally:
        if job.staging is not None:
            job.staging.discard()
    report["report_path"] = str(patch_root / "report.json")
    return _finish(report, patch_root)


class _Stop(Exception):
    """Una etapa falló; el motivo ya está en el informe."""


class _Build:
    def __init__(
        self,
        cfg: Config,
        plan: dict,
        report: dict,
        root: Path,
        timeout: int | None,
        progress: Callable[[str], None],
    ) -> None:
        self.cfg, self.plan, self.report, self.root = cfg, plan, report, root
        self.timeout, self.progress = timeout, progress
        self.bridge = Bridge(cfg)
        self.staging: Staging | None = None
        self.stage = "inputs"
        self.warnings: list[str] = report.setdefault("warnings", [])

    def fail(self, stage: str, *messages: str) -> None:
        self.report["ok"] = False
        self.report["errors"].extend(f"{stage}: {m}" for m in messages)
        _stage(self.report, stage, False, error=messages[0] if messages else "failed")

    def stop(self, *messages: str) -> None:
        self.fail(self.stage, *messages)
        raise _Stop

    def enter(self, stage: str) -> None:
        self.stage = stage
        self.progress(stage)

    def session(self, result: RunResult) -> dict:
        _stage(
            self.report,
            self.stage,
            result.ok,
            session=str(result.session or ""),
            duration_s=round(result.duration, 3),
        )
        if not result.ok:
            self.stop(*(result.errors or ["the engine session failed"]))
        return result.data

    # -- etapas
    def run(self, snapshot_id: str | None, output: Path | None, replace: bool) -> None:
        name = self.plan["patch"]
        self.enter("inputs")
        labgate.check_product(self.cfg)
        prof = admission.snapshot_for(self.cfg, snapshot_id)
        self.report["snapshot_id"] = prof.snapshot_id
        base, rebuilt = _base(self.cfg, prof, name)
        previous = _published(self.cfg, name, output) if output else None
        if output and (output / name).exists():
            if not replace:
                self.stop(f"{name} already exists in {output}; use replace=true to rebuild it")
            if previous is None:
                self.stop(
                    f"{output / name} was not created here or was edited; choose another name"
                )
        labgate.check_admitted(self.cfg, prof)
        self.staging = Staging(base, self.root)
        _stage(self.report, "inputs", True, plugins=len(base.plugins))

        self.enter("create")
        written = self.root / "written.esp"
        created = self.session(
            self.bridge.run(
                lambda session: authoring_pas.body_create(str(session / "plan.json"), str(written)),
                self.staging.profile(),
                timeout=self.timeout,
                gate=partial(labgate.patch_transaction, allowed_new={name}),
                kill_after_sentinel=True,
                files={"plan.json": self.plan},
                prelude=authoring_pas.PRELUDE,
            )
        )
        if created.get("tree_truncated"):
            self.stop(f"a record has more than {MAX_NODES} elements and cannot be verified")
        results = created.get("records") or []
        if len(results) != len(self.plan["records"]):
            self.stop("the engine did not report every planned record")
        problems = []
        for record, result in zip(self.plan["records"], results, strict=True):
            problems += _check_edits(record, result)
            lost = lost_text(result.get("after") or [])
            if lost:
                problems.append(f"record {record['key']}: {lost}")
        if problems:
            self.stop(*problems)
        if not written.is_file() or written.stat().st_size == 0:
            self.stop("the engine reported success but wrote no bytes")
        masters = self.staging.add(written, name)
        self._describe(results, masters)

        self.enter("verify")
        self._verify(results, created)

        self.enter("native_check")
        self._native(results)

        self.report["ok"] = True
        self._notes(results, base, rebuilt, prof)
        if output is None:
            self.report["next_steps"] = [
                "Es una vista previa: no se guardó ningún plugin. Revisá 'records' y, si está "
                "bien, creá el parche con el mismo plan."
            ]
            return
        self.enter("publish")
        self._publish(output / name, previous)

    def _describe(self, results: list[dict], masters: list[str]) -> None:
        name = self.plan["patch"]
        described = []
        for record, result in zip(self.plan["records"], results, strict=True):
            formid = str(result.get("formid", ""))
            item: dict[str, Any] = {
                "key": record["key"],
                "op": record["op"],
                "signature": result.get("sig"),
                "editor_id": result.get("edid"),
                "formid": formid,
            }
            if record["op"] != "override":
                local = formid[-3:] if formid.startswith("FE") else formid[-6:]
                item["record"] = f"{name}:{local.zfill(6)}"
            if result.get("source_file"):
                item["based_on"] = result["source_file"]
            diff = changes(result.get("before") or [], result.get("after") or [])
            item["changes"] = diff[:MAX_REPORTED]
            if len(diff) > MAX_REPORTED:
                item["more_changes"] = len(diff) - MAX_REPORTED
            if record["op"] == "override":
                if not diff:
                    self.warnings.append(f"{record['key']}: el registro queda igual que antes")
                outside = [c["path"] for c in diff if not _planned(c["path"], record)]
                if outside:
                    item["outside_plan"] = outside[:20]
                    self.warnings.append(
                        f"{record['key']}: el motor también cambió campos que el plan no nombra: "
                        + ", ".join(outside[:5])
                    )
            notes = [e["note"] for e in result.get("edits") or [] if e.get("note")]
            if notes:
                item["notes"] = notes
            described.append(item)
        self.report["records"] = described
        self.report["masters"] = masters
        self.report["light"] = self.plan["light"]

    def _verify(self, results: list[dict], created: dict) -> None:
        assert self.staging
        name = self.plan["patch"]
        formids = [str(r["formid"]) for r in results]
        data = self.session(
            self.bridge.run(
                authoring_pas.body_verify(name, formids, MAX_NODES),
                self.staging.profile(),
                timeout=self.timeout,
                gate=partial(labgate.patch_transaction, allowed_new=()),
                prelude=authoring_pas.PRELUDE,
            )
        )
        problems = []
        read = {str(r.get("formid")): r for r in data.get("records") or []}
        for record, result in zip(self.plan["records"], results, strict=True):
            stored = read.get(str(result["formid"])) or {}
            if stored.get("wins") is not True:
                problems.append(f"record {record['key']} is not the winning version")
                continue
            want, got = _content(result.get("after") or []), _content(stored.get("tree") or [])
            if _canonical(want) != _canonical(got):
                diff = changes(result.get("after") or [], stored.get("tree") or [])
                problems.append(
                    f"record {record['key']} was not stored as planned: "
                    + json.dumps(diff[:5], ensure_ascii=False)
                )
            known = _bad_counters(result.get("before") or [])
            problems += [
                f"record {record['key']}: {problem}"
                for problem in _bad_counters(stored.get("tree") or [])
                if problem not in known
            ]
        if data.get("patch_record_count") != created.get("patch_record_count"):
            problems.append("the written file has a different number of records")
        if problems:
            self.stop(*problems)
        extra = int(data.get("patch_record_count") or 0) - len(results)
        if extra > 0:
            self.warnings.append(
                f"El parche incluye {extra} registro(s) contenedor(es) (celda, mundo o diálogo) "
                "que el motor necesita para los registros del plan."
            )
        _stage(self.report, "verify", True, records=len(results))

    def _native(self, results: list[dict]) -> None:
        assert self.staging
        result = native.check(
            self.bridge,
            self.staging.profile(),
            self.plan["patch"],
            max_errors=500,
            timeout=self.timeout,
            gate=partial(labgate.patch_transaction, allowed_new=()),
        )
        data = result.data
        complete = (
            result.ok
            and data.get("check_complete") is True
            and data.get("prospective_integrity") == "PASS"
        )
        _stage(
            self.report,
            "native_check",
            complete,
            session=str(result.session or ""),
            duration_s=round(result.duration, 3),
            clean=data.get("clean"),
        )
        if not complete:
            self.stop(*(result.errors or ["incomplete CheckForErrors"]))
        inherited = Counter(
            _description(text) for r in results for text in r.get("inherited_errors") or []
        )
        kept: list[str] = []
        caused: list[str] = []
        for finding in data.get("findings") or []:
            text = _description(str(finding.get("description", "")))
            (kept if inherited[text] > 0 else caused).append(
                f"{finding.get('path', '')} -> {finding.get('description', '')}"
            )
        if caused:
            self.stop(*caused[:20])
        if kept:
            self.report["inherited_errors"] = kept[:20]
            self.warnings.append(
                f"{len(kept)} error(es) ya estaban en el registro original y el parche los hereda."
            )

    def _notes(self, results: list[dict], base: Profile, rebuilt: bool, prof: Profile) -> None:
        name = self.plan["patch"]
        sources = {str(r["source_file"]) for r in results if r.get("source_file")}
        needed = sources | set(self.report["masters"])
        self.report["must_load_after"] = [n for n in base.plugins if n in needed]
        order = list(prof.load_order or [])
        if rebuilt:
            at = [n.lower() for n in order].index(name.lower())
            late = [n for n in self.report["must_load_after"] if order.index(n) > at]
            if late:
                self.warnings.append(
                    f"En MO2, {name} carga antes que {', '.join(late)}: movelo al final del orden."
                )
        if any(r["op"] != "override" for r in self.plan["records"]) and rebuilt:
            self.warnings.append(
                "Los registros nuevos conservan su FormID solo si siguen en el mismo orden del "
                "plan. No los reordenes ni quites uno del medio si ya hay una partida guardada."
            )
        if prof.missing_strings:
            self.warnings.append(
                "Faltan los textos de: " + ", ".join(prof.missing_strings) + " (idioma "
                f"{prof.language})."
            )

    def _publish(self, target: Path, previous: dict | None) -> None:
        assert self.staging
        name = self.plan["patch"]
        sha256 = self.staging.entries[name]["sha256"]
        if previous is not None:
            backup = self.root / "previous.esp"
            backup.write_bytes(target.read_bytes())
            self.report["backup"] = str(backup)
        try:
            publish(self.staging.data / name, target, sha256, replace=previous is not None)
        except (OSError, fsx.IntegrityChanged) as exc:
            self.stop(f"could not write {target}: {exc}")
        ledger = _ledger(self.cfg)
        ledger[name.lower()] = {
            "path": str(target),
            "sha256": sha256,
            "run": self.root.name,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        fsx.replace(self.cfg.root / LEDGER, ledger)
        self.report["patch"] = {
            "path": str(target),
            "sha256": sha256,
            "bytes": target.stat().st_size,
        }
        after = self.report["must_load_after"]
        self.report["next_steps"] = [
            f"Activá {name} en MO2" + (f", después de {after[-1]}." if after else "."),
            "Actualizá el snapshot (xedit_refresh o 'bridge.py refresh-snapshot') para que las "
            "próximas consultas incluyan el parche.",
        ]
        _stage(self.report, "publish", True, path=str(target))
