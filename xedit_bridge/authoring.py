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
import math
import re
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import (
    admission,
    authoring_pas,
    fsx,
    labgate,
    leveled,
    native,
    ops,
    publication,
    safety,
    schema,
)
from .config import Config, Profile
from .patch import Staging, _finish, _normalize_value, _stage, lost_text
from .runner import Bridge, RunResult

SETTINGS = publication.SETTINGS
LEDGER = publication.LEDGER
settings = publication.settings
enable = publication.enable
disable = publication.disable
_ledger = publication.ledger

MAX_RECORDS = 200
MAX_EDITS = 2000
MAX_NODES = 20_000
MAX_VALUE = 8192

ACTIONS = ("set", "flags", "add", "remove", "move", "copy", "default")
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
_INDEX_RE = re.compile(r"\[\d+\]")
#: Datos que el motor recalcula al escribir el archivo; no son contenido del mod.
_BOOKKEEPING = ("version control info", "data size")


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
    _need(
        safety.clean_text(value) == value,
        where,
        "has control characters or an invalid surrogate",
    )
    _need(len(value) <= limit, where, f"too long ({len(value)} > {limit} characters)")
    return value


def _segments(path: Any, where: str) -> list[str]:
    text = _string(path, f"{where}.path", ops.MAX_PATH).strip().strip("\\")
    segs = text.split("\\")
    _need(bool(text) and all(segs), where, "path is empty or has empty segments")
    _need(not any(set(seg) == {"."} for seg in segs), where, "relative segments are not allowed")
    first = segs[0].strip().casefold()
    _need(
        first.split(" - ", 1)[0] != "edid" and first != "editor id",
        where,
        "use editor_id on a new record, never edit EDID directly",
    )
    _need(first != "[0]", where, "cannot edit the record header by index")
    if first == "record header":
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
        _need(not isinstance(raw, float) or math.isfinite(raw), where, "expected a finite number")
        return {"value": repr(raw)}
    text = _string(raw, where, MAX_VALUE)
    if text.startswith("@") or _PLUGIN_REF_RE.fullmatch(text.strip()):
        return {"ref": _reference(text, where, keys)}
    return {"value": text}


def _names(raw: Any, where: str) -> list[str]:
    raw = [] if raw is None else raw
    _need(isinstance(raw, list) and len(raw) <= 64, where, "must be a list of up to 64 names")
    return [_string(name, where, 256) for name in raw]


def _edit(raw: Any, where: str, keys: set[str], own: dict | None) -> dict[str, Any]:
    """``own`` es el registro original cuando el plan hace una copia nueva."""
    allowed = (
        "action",
        "path",
        "value",
        "ref",
        "fields",
        "on",
        "off",
        "from",
        "record",
        "expected",
        "expected_ref",
        "text",
        "unique",
        "all_matches",
        "combine_counts",
        "index",
        "to_index",
        "template",
    )
    item = _known(raw, where, allowed)
    action = item.get("action", "set")
    _need(action in ACTIONS, where, f"action must be one of {', '.join(ACTIONS)}")
    segs = _segments(item.get("path"), where)
    if action == "remove" and len(segs) > 1 and re.fullmatch(r"\[[0-9]+\]", segs[-1]):
        _need("index" not in item, where, "give the index only once")
        item = {**item, "index": int(segs.pop()[1:-1])}
    if segs[0].strip().casefold() == "record header":
        _need(action == "flags", where, "only flags can be changed in the record header")
    out: dict[str, Any] = {"action": action, "path": "\\".join(segs), "segs": segs}
    used = {"action", "path"}
    if "expected_ref" in item:
        _need(
            action == "set" and "ref" in item and "text" not in item,
            where,
            "expected_ref requires set with ref",
        )
        try:
            out["expected_ref"] = ops.stable_key(item["expected_ref"])
        except ValueError as exc:
            raise PlanError(f"{where}.expected_ref: {exc}") from None
        used.add("expected_ref")
    if "expected" in item:
        _need(
            action in ("set", "copy", "flags", "remove", "default"),
            where,
            "expected requires an existing field",
        )
        out["expected"] = _string(item["expected"], where + ".expected", MAX_VALUE)
        used.add("expected")
    if action == "default":
        _need("expected" in item, where, "default requires the existing value in expected")
    elif action == "set":
        if "text" in item:
            out.update(value=_string(item["text"], where + ".text", MAX_VALUE), text_only=True)
            used.add("text")
        else:
            out.update(_value(item, where, keys))
            used |= {"value", "ref"}
    elif action == "flags":
        out["on"], out["off"] = (
            _names(item.get("on"), f"{where}.on"),
            _names(item.get("off"), f"{where}.off"),
        )
        _need(bool(out["on"] or out["off"]), where, "needs 'on' and/or 'off' flag names")
        _need(
            not {n.strip().casefold() for n in out["on"]}
            & {n.strip().casefold() for n in out["off"]},
            where,
            "contradictory flags",
        )
        if segs[0].strip().casefold() == "record header":
            _need(
                "deleted" not in {name.strip().lower() for name in out["on"]},
                where,
                "deleting records breaks other mods and saves; use the flag 'Initially Disabled'",
            )
        used |= {"on", "off"}
    elif action == "add":
        if "template" in item:
            selected = _string(item["template"], where + ".template", ops.MAX_PATH)
            _need(
                bool(selected.strip()) and not any(c in selected for c in "\n\r\t"),
                where,
                "invalid template name",
            )
            out["template"] = selected
            used.add("template")
        unique = item.get(
            "unique", segs[-1].casefold() in ("leveled list entries", "kwda", "kwda - keywords")
        )
        _need(isinstance(unique, bool), where, "unique must be true or false")
        out["unique"] = unique
        used.add("unique")
        if "fields" in item:
            fields = item["fields"]
            _need(isinstance(fields, dict) and 0 < len(fields) <= 64, where, "'fields' is empty")
            _need(not {"value", "ref"} & set(item), where, "use 'fields' or 'value', not both")
            out["fields"] = [
                {
                    "path": "\\".join(_segments(name, f"{where}.fields")),
                    "segs": _segments(name, f"{where}.fields"),
                    **(
                        _value(value, f"{where}.fields[{name!r}]", keys)
                        if isinstance(value, dict) and set(value) == {"ref"}
                        else _plain(value, f"{where}.fields[{name!r}]", keys)
                    ),
                }
                for name, value in fields.items()
            ]
        else:
            out.update(_value(item, where, keys))
        if "combine_counts" in item:
            _need(type(item["combine_counts"]) is bool, where, "combine_counts must be boolean")
            used.add("combine_counts")
            if item["combine_counts"]:
                fields = item.get("fields", {})
                count = fields.get(r"CNTO\Count")
                _need(
                    segs == ["Items"]
                    and not unique
                    and set(fields) == {r"CNTO\Item", r"CNTO\Count"}
                    and type(count) is int
                    and 0 < count <= 2147483647
                    and any(
                        f["path"] == r"CNTO\Item" and "ref" in f and "null" not in f["ref"]
                        for f in out["fields"]
                    ),
                    where,
                    "combine_counts needs a positive CNTO count and a single item reference",
                )
                out["combine_counts"] = True
        used |= {"value", "ref", "fields"}
    elif action == "move" or (action == "remove" and "index" in item):
        for column in ("index", "to_index") if action == "move" else ("index",):
            index = item.get(column)
            _need(
                type(index) is int and 0 <= index < MAX_NODES,
                where,
                f"{column} must be a zero-based index below {MAX_NODES}",
            )
            out[column] = index
            used.add(column)
        if action == "move":
            _need(out["index"] != out["to_index"], where, "move requires different positions")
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
            if "all_matches" in item:
                _need(type(item["all_matches"]) is bool, where, "all_matches must be boolean")
                out["all_matches"] = item["all_matches"]
                used.add("all_matches")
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
        bool(_NAME_RE.fullmatch(name))
        and not re.fullmatch(
            r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", name.split(".", 1)[0].rstrip(), re.I
        ),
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
        _need(key.lower() not in {k.lower() for k in keys}, where, f"key {key!r} is repeated")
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
        edits = item.get("edits", [])
        _need(isinstance(edits, list), where, "'edits' must be a list")
        total += len(edits)
        _need(total <= MAX_EDITS, "plan", f"at most {MAX_EDITS} edits")
        own = out.get("ident") if op == "copy" else None
        out["edits"] = [_edit(e, f"{where}.edits[{j}]", known, own) for j, e in enumerate(edits)]
        assigned = set()
        for edit in out["edits"]:
            if edit.get("combine_counts"):
                _need(
                    op == "new" and out["sig"] == "COBJ",
                    where,
                    "combine_counts only applies to new recipes",
                )
            if edit["action"] in ("set", "default"):
                path = tuple(seg.strip().casefold() for seg in edit["segs"])
                _need(path not in assigned, where, "duplicate set for " + edit["path"])
                assigned.add(path)
        _need(
            bool(edits) or op != "override" or bool(out["from"]),
            where,
            "an override without edits changes nothing",
        )
        compiled.append(out)
    return {
        "patch": name,
        "light": light,
        "author": _string(plan.get("author", ""), "plan.author", 200),
        "description": _string(plan.get("description", ""), "plan.description", 1000),
        "max_nodes": MAX_NODES,
        "records": compiled,
    }


# --------------------------------------------------------------------------- comparaciones


def _content(nodes: list[dict]) -> list[tuple[str, str]]:
    """(ruta, valor) de un registro, sin los datos que el motor recalcula al guardar."""
    out = []
    for node in nodes:
        if node.get("read_error"):
            raise PlanError("Unreadable value at " + str(node.get("p", "")))
        path = str(node.get("p", ""))
        if not path or (
            path.lower().startswith("record header\\")
            and any(word in path.lower() for word in _BOOKKEEPING)
        ):
            continue
        value = str(node.get("v", ""))
        out.append((path, _normalize_value(value) if node.get("reference") else value))
    return out


def _canonical(pairs: list[tuple[str, str]], sorted_paths: frozenset[str] = frozenset()) -> Any:
    """Solo se ignora el orden donde xEdit declara una lista que ordena al guardar."""
    root: dict[str, Any] = {"v": "", "c": {}}
    for path, value in pairs:
        node = root
        for seg in path.split("\\"):
            node = node["c"].setdefault(seg, {"v": "", "c": {}})
        node["v"] = value

    def freeze(node: dict, path: str) -> Any:
        children = []
        for seg, child in node["c"].items():
            key = "[]" if path in sorted_paths and _INDEX_RE.fullmatch(seg) else seg
            children.append((key, freeze(child, f"{path}\\{seg}" if path else seg)))
        return node["v"], tuple(sorted(children, key=repr))

    return freeze(root, "")


def _tree(nodes: list[dict]) -> Any:
    return _canonical(_content(nodes), frozenset(n["p"] for n in nodes if n.get("sorted")))


def changes(before: list[dict], after: list[dict]) -> list[dict[str, str]]:
    """Diferencias por ruta, sin mezclar valores de dos entradas distintas."""
    if _tree(before) == _tree(after):
        return []
    old, new = dict(_content(before)), dict(_content(after))
    left = {p: v for p, v in old.items() if new.get(p) != v}
    right = {p: v for p, v in new.items() if old.get(p) != v}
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
            if name == "Leveled List Entries" and children[path] > 255:
                problems.append("Leveled list exceeds LLCT capacity (255)")
            if got != str(children[path]):
                problems.append(f"{counter} is {got} but the list has {children[path]} entries")
    return problems


def _planned(path: str, record: dict) -> bool:
    """Aceptar la ruta solicitada, sus hijos y solo los contadores relacionados."""

    def equivalent(seg, requested):
        return seg == requested or (" - " in seg and requested in seg.split(" - ", 1))

    actual = path.casefold().split("\\")
    if actual[0].startswith("edid") and record["editor_id"]:
        return True
    for edit in record["edits"]:
        wanted = [s.strip().casefold() for s in edit["segs"]]
        if len(actual) >= len(wanted) and all(
            equivalent(a, b) for a, b in zip(actual[: len(wanted)], wanted, strict=True)
        ):
            return True
        if edit["action"] in {"add", "remove", "copy"}:
            for field, counter in _COUNTERS.items():
                if (
                    actual[-1] == counter.casefold()
                    and equivalent(field.casefold(), wanted[-1])
                    and len(actual) == len(wanted)
                    and all(equivalent(a, b) for a, b in zip(actual[:-1], wanted[:-1], strict=True))
                ):
                    return True
    return False


def _accepted(got: str, want: str, info: dict | None = None) -> bool:
    """Enteros y textos exactos. Solo un float admite redondeo y un enum admite alias."""
    if got == want:
        return True
    details = info or {}
    if details.get("enum"):
        if want.isdigit():
            return details.get("native") == want
        return got.strip().casefold() == want.strip().casefold()
    if details.get("type") != "dtFloat":
        return False
    try:
        left, right = float(got), float(want)
    except ValueError:
        return False
    return (
        math.isfinite(left)
        and math.isfinite(right)
        and math.isclose(left, right, rel_tol=1e-6, abs_tol=5.1e-7)
    )


def _check_edits(record: dict, result: dict) -> list[str]:
    errors = []

    def compare(want: dict, got: dict, where: str, prefix: str = "") -> None:
        path = prefix + want["path"]
        rule = schema.constraints(result.get("sig", ""), path)
        if rule and rule["kind"] == "integer" and "value" in want:
            low, high = rule["minimum"], rule["maximum"]
            value = want["value"]
            if not re.fullmatch(r"-?[0-9]{1,20}", value) or not low <= int(value) <= high:
                errors.append(f"{where}: {path} outside integer range {low}..{high}")
        if got.get("path") != want["path"] or "after" not in got:
            errors.append(f"{where}: missing field result")
        elif "value" in want and not _accepted(got["after"], want["value"], got):
            errors.append(
                f"{where}: asked for {want['value']!r} but the engine stored {got.get('after', '')!r}"
            )

    received = result.get("edits") or []
    if len(record["edits"]) != len(received):
        return [f"record {record['key']}: missing or extra edit results"]
    resolved: set[tuple[str, ...]] = set()
    for j, (edit, got) in enumerate(zip(record["edits"], received, strict=True)):
        where = f"record {record['key']}, edit {j + 1} ({edit['path']})"
        if edit["action"] != got.get("action") or edit["path"] != got.get("path"):
            errors.append(f"{where}: mismatched edit result")
            continue
        if "expected_ref" in edit and got.get("before_ref") != edit["expected_ref"]:
            errors.append(f"{where}: original reference was not verified")
        if "template" in edit and got.get("template") != edit["template"]:
            errors.append(f"{where}: unverified list template")
        if "expected" in edit and got.get("before") != edit["expected"]:
            errors.append(f"{where}: precondition was not verified")
        if "index" in edit:
            if (
                got.get("index") != edit["index"]
                or (edit["action"] == "remove" and got.get("removed") != 1)
                or (edit["action"] == "move" and got.get("to_index") != edit["to_index"])
            ):
                errors.append(f"{where}: unverified list operation")
        if edit["action"] == "default" and (
            "after" not in got or got["after"] == got.get("before")
        ):
            errors.append(f"{where}: default did not change the field")
        if edit["action"] in ("set", "copy", "flags", "remove", "move", "default"):
            path = tuple(part.strip().casefold() for part in got.get("resolved", "").split("\\"))
            if not path[0] or any(previous[: len(path)] == path for previous in resolved):
                errors.append(
                    f"{where}: unresolved or duplicate assignment which replaces a previous edit"
                )
            elif edit["action"] not in ("remove", "move"):
                resolved.add(path)
        if edit["action"] in ("set", "add", "flags") and "fields" not in edit:
            compare(edit, got, where)
        wanted, returned = edit.get("fields") or [], got.get("fields") or []
        if len(wanted) != len(returned):
            errors.append(f"{where}: missing or extra fields")
            continue
        for want, sub in zip(wanted, returned, strict=True):
            compare(want, sub, f"{where}, field {want['path']}", edit["path"] + "\\[]\\")
        if edit["action"] == "copy":
            if not got.get("want") or not got.get("got"):
                errors.append(f"{where}: no copy result")
                continue
            pair = [got["want"], got["got"]]
            roots = [str(tree[0].get("v", "")) for tree in pair]
            if roots[0] != roots[1] or _tree(pair[0]) != _tree(pair[1]):
                errors.append(f"{where}: the copied element is not the same as its source")
    return errors


def _native_ids(profile: Profile, data: dict) -> dict[str, str]:
    """Traducir los índices de la sesión nativa (solo dependencias) a sus propietarios."""
    order = native._closure_for(profile, profile.target)
    loaded = [n.lower() for n in data.get("loaded_plugins", []) if n.lower() != "skyrimse.exe"]
    if loaded != [n.lower() for n in order]:
        return {}  # No atribuir un error previo si no se pudo determinar el orden exacto.
    full = light = 0
    indices = {}
    for name in order:
        with (profile.data_path / name).open("rb") as f:
            header = f.read(12)
        if name.lower().endswith(".esl") or int.from_bytes(header[8:], "little") & 0x200:
            indices[f"FE{light:03X}"] = name
            light += 1
        else:
            indices[f"{full:02X}"] = name
            full += 1
    return indices


def _antecedents(results: list[dict]) -> Counter:
    """Solo errores que persisten en el mismo elemento, con el mismo valor y diagnóstico."""
    allowed: Counter = Counter()
    for record in results:
        if record.get("op") != "override":
            continue

        def identity(f):
            return (f["relative"], f["description"], f["value"])

        previous = Counter(identity(f) for f in record.get("inherited_errors", ()))
        for f in record.get("remaining_errors", ()):
            key = identity(f)
            if previous[key] > 0:
                previous[key] -= 1
                allowed[
                    (record["record_key"], record["sig"], f["path"].strip(), f["description"])
                ] += 1
    return allowed


# --------------------------------------------------------------------------- ejecución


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
        allowed = None
        if not preview:
            publication.recover(cfg)
        if output is None and not preview:
            allowed = settings(cfg)
            if allowed is None:
                raise ValueError(
                    "La escritura no está habilitada. La persona debe ejecutar: "
                    "bridge.py enable-ai --output <carpeta para los parches>"
                )
            if replace and not allowed["replace"]:
                raise ValueError("Habilitá --allow-replace para reemplazar un parche")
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
        job.run(snapshot_id, None if preview else output, replace, allowed)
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
    def run(
        self, snapshot_id: str | None, output: Path | None, replace: bool, permission: dict | None
    ) -> None:
        name = self.plan["patch"]
        self.enter("inputs")
        labgate.check_product(self.cfg)
        prof = admission.snapshot_for(self.cfg, snapshot_id)
        self.report["snapshot_id"] = prof.snapshot_id
        base, rebuilt = _base(self.cfg, prof, name)
        previous = publication.published(self.cfg, output / name) if output else None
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
            if record["key"] != result.get("key") or record["op"] != result.get("op"):
                problems.append("the engine returned an unexpected record")
            if record["op"] == "override":
                if (
                    result.get("edid") != result.get("original_edid")
                    or result.get("sig") != result.get("original_sig")
                    or result.get("formid") != result.get("source_formid")
                ):
                    problems.append(f"record {record['key']}: the override changed identity")
            elif result.get("edid") != record["editor_id"] or (
                record["sig"] and record["sig"] != result.get("sig")
            ):
                problems.append(f"record {record['key']}: invalid new record identity")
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

        self.report["artifact_sha256"] = self.staging.entries[name]["sha256"]
        if publication.digest(written) != self.report["artifact_sha256"]:
            self.stop("verified bytes changed during validation")
        self.report["ok"] = True
        self._notes(results, base, rebuilt, prof)
        if output is None:
            self.report["next_steps"] = [
                "Vista previa sin publicar. Revisá todos los cambios, dependencias y avisos."
            ]
            return
        self.enter("publish")

        def revalidate():
            labgate.check_product(self.cfg)
            labgate.check_admitted(self.cfg, prof)

        self.report["patch"] = publication.commit(
            self.cfg,
            self.root,
            output / name,
            self.staging.entries[name]["sha256"],
            previous,
            permission,
            self.report,
            revalidate=revalidate,
        )
        published_steps(self.report)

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
            if result.get("source_parents"):
                item["container_formids"] = result["source_parents"]
            if record["op"] == "override":
                item["record_key"] = result["record_key"]
                item["previous_winner"] = result["previous_winner"]
            diff = changes(result.get("before") or [], result.get("after") or [])
            edited = diff
            if "source_tree" in result:
                edited = changes(result["source_tree"], result["after"])
                item["source_changes"] = edited
            item["changes"] = diff
            if record["op"] in {"override", "copy"}:
                if not diff and record["op"] == "override":
                    self.warnings.append(f"{record['key']}: el registro queda igual que antes")
                outside = [c["path"] for c in edited if not _planned(c["path"], record)]
                if outside:
                    item["outside_plan"] = outside[:20]
                    self.stop(
                        f"record {record['key']}: changes outside the plan: "
                        + ", ".join(outside[:5])
                    )
            notes = [e["note"] for e in result.get("edits") or [] if e.get("note")]
            if notes:
                item["notes"] = notes
            described.append(item)
        self.report["records"] = described
        self.report["masters"] = masters
        assert self.staging
        with (self.staging.data / name).open("rb") as f:
            flags = int.from_bytes(f.read(12)[8:], "little")
        self.report["light"] = bool(flags & 0x200)
        if self.report["light"] != self.plan["light"] or flags & (1 | 0x80):
            self.stop("unexpected TES4 flags (ESL, ESM or localization)")

    def _verify(self, results: list[dict], created: dict) -> None:
        assert self.staging
        name = self.plan["patch"]
        formids = [str(r["formid"]) for r in results]
        roots = {r["formid"] for r in results if r.get("sig") in leveled.SIGNATURES}
        audit_lists = bool(roots)
        data = self.session(
            self.bridge.run(
                authoring_pas.body_verify(name, formids, MAX_NODES, audit_lists),
                self.staging.profile(),
                timeout=self.timeout,
                gate=partial(labgate.patch_transaction, allowed_new=()),
                prelude=authoring_pas.PRELUDE + (leveled.PRELUDE if audit_lists else ""),
            )
        )
        if audit_lists:
            try:
                lists = leveled.analyze(data.get("list_graph", {}), 10, roots)
            except ValueError as exc:
                self.stop(str(exc))
            self.report["leveled_lists"] = lists
            if lists["cycle_edges"]:
                self.stop(
                    "Circular leveled list: "
                    + " -> ".join(n["record_key"] for n in lists["cycles"][0])
                )
            if not lists["coverage_complete"]:
                self.stop("Unresolved leveled list entries")
        problems = []
        if data.get("tree_truncated"):
            self.stop("incomplete record tree on verification")
        expected_order = [n.lower() for n in self.staging.order]
        for info in (created, data):
            loaded = [
                n.lower() for n in info.get("loaded_order", []) if n.lower() != "skyrimse.exe"
            ]
            if loaded != expected_order:
                self.stop("engine load order differs from the selected snapshot")
            if info.get("light") is not self.plan["light"] or info.get("esm") is not False:
                self.stop("unexpected ESL or ESM flag")
            if info.get("patch_masters") != self.report["masters"]:
                self.stop("different patch masters")
            for field in ("author", "description"):
                if data.get(field) != created.get(field) or (
                    self.plan[field] and info.get(field) != self.plan[field]
                ):
                    self.stop(f"unexpected header {field}")
        read = {str(r.get("formid")): r for r in data.get("records") or []}
        if (
            len(data.get("records") or []) != len(formids)
            or len(set(formids)) != len(formids)
            or set(formids) != set(read)
        ):
            self.stop("missing, duplicate or unexpected record identity")
        for record, result in zip(self.plan["records"], results, strict=True):
            stored = read.get(str(result["formid"])) or {}
            if stored.get("wins") is not True:
                problems.append(f"record {record['key']} is not the winning version")
                continue
            if stored.get("parents", []) != result.get("source_parents", []):
                problems.append(f"record {record['key']}: container changed on disk")
            if stored.get("edid") != result.get("edid") or stored.get("sig") != result.get("sig"):
                problems.append(f"record {record['key']}: signature or EditorID changed on disk")
            if not stored.get("tree") or _tree(result.get("after") or []) != _tree(
                stored.get("tree") or []
            ):
                diff = changes(result.get("after") or [], stored.get("tree") or [])
                problems.append(
                    f"record {record['key']} was not stored as planned: "
                    + json.dumps(diff[:5], ensure_ascii=False)
                )
            known = _bad_counters(result.get("before") or []) if record["op"] == "override" else []
            problems += [
                f"record {record['key']}: {problem}"
                for problem in _bad_counters(stored.get("tree") or [])
                if problem not in known
            ]

        def inventory(report):
            records = report.get("inventory") or []
            if any(r.get("deleted") is not False for r in records) or len(records) != report.get(
                "patch_record_count"
            ):
                self.stop("invalid patch inventory or deleted records")
            out = {r["formid"]: (r["record_key"], r["sig"]) for r in records}
            if len(out) != len(records) or len({key.casefold() for key, _ in out.values()}) != len(
                records
            ):
                self.stop("duplicate records")
            return out

        actual = inventory(data)
        expected = {
            item["formid"]: (item.get("record_key") or item.get("record"), item["signature"])
            for item in self.report["records"]
        }
        if actual != inventory(created) or any(
            actual.get(fid) != pair for fid, pair in expected.items()
        ):
            problems.append("patch records differ from the verified inventory")
        parents = {p for rec in read.values() for p in rec.get("parents", [])}
        extra = set(actual) - set(formids)
        containers = []
        for row in data["inventory"]:
            fid = row["formid"]
            if fid not in extra:
                continue
            if fid not in parents or row["sig"] not in {"WRLD", "CELL", "DIAL"}:
                problems.append("unplanned records outside the required container chain")
                continue
            if (
                not row.get("previous_winner")
                or row["previous_winner"] == name
                or row.get("was_deleted") is not False
                or not row.get("before")
                or not row.get("after")
                or _tree(row["before"]) != _tree(row["after"])
            ):
                problems.append(
                    "implicit container differs from its previous winner: " + row["record_key"]
                )
            containers.append(
                {
                    "record_key": row["record_key"],
                    "signature": row["sig"],
                    "previous_winner": row.get("previous_winner"),
                }
            )
        if problems:
            self.stop(*problems)
        if extra:
            self.report["containers"] = sorted(extra)
            self.report["container_records"] = containers
            self.warnings.append(f"El parche incluye {len(extra)} registro(s) contenedor(es).")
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
        findings = data.get("findings") or []
        if data.get("clean") is not (not findings) or data.get("truncated"):
            self.stop("inconsistent native findings")
        inherited = _antecedents(results)
        owners = _native_ids(self.staging.profile(), data) if findings else {}
        kept: list[str] = []
        caused: list[str] = []
        for finding in findings:
            fid = str(finding.get("formid", "")).upper()
            cut = 5 if fid.startswith("FE") else 2
            owner = owners.get(fid[:cut])
            record_key = f"{owner}:{fid[cut:].zfill(6)}" if len(fid) == 8 and owner else None
            path = str(finding.get("path", "")).strip()
            description = finding.get("description")
            key = (record_key, finding.get("signature"), path, description)
            detail = f"{record_key or fid} {path} -> {description}"
            if inherited[key] > 0:
                inherited[key] -= 1
                kept.append(detail)
            else:
                caused.append(detail)
        if caused:
            self.stop(*caused[:20])
        if kept:
            self.report["inherited_errors"] = kept[:20]
            self.warnings.append(
                f"{len(kept)} error(es) ya estaban en el registro original y el parche los hereda."
            )

    def _notes(self, results: list[dict], base: Profile, rebuilt: bool, prof: Profile) -> None:
        name = self.plan["patch"]
        sources = {
            str(r[k]) for r in results for k in ("source_file", "previous_winner") if r.get(k)
        }
        sources.update(r["previous_winner"] for r in self.report.get("container_records", []))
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


def published_steps(report: dict) -> None:
    name = report["name"]
    after = report["must_load_after"]
    report["next_steps"] = [
        f"Activá {name} en MO2" + (f", después de {after[-1]}." if after else "."),
        "Actualizá el snapshot (xedit_refresh o 'bridge.py refresh-snapshot') para que las "
        "próximas consultas incluyan el parche.",
    ]
    _stage(report, "publish", True, path=report["patch"]["path"])
