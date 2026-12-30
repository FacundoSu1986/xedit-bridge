"""Operaciones de modding compuestas. Todas terminan en el mismo ensayo verificable."""

from __future__ import annotations

from typing import Any

from . import authoring, ops

TEXT = {"type": "string", "maxLength": authoring.MAX_VALUE}
IDENT = {"type": "string", "minLength": 1, "maxLength": ops.MAX_IDENT}
PATH = {"type": "string", "minLength": 1, "maxLength": ops.MAX_PATH}
COUNT = {"type": "integer", "minimum": 1, "maximum": 65535}


def _rows(columns: dict, required: list[str], limit: int = authoring.MAX_EDITS) -> dict:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": limit,
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": columns,
            "required": required,
        },
    }


WORKFLOWS = {
    "xedit_merge": (
        "Merge individual fields from named versions onto each winner. Missing source fields fail. "
        "One row per field. Returns a verified preview only.",
        "changes",
        _rows(
            {"record": IDENT, "path": PATH, "from": IDENT, "expected": TEXT},
            ["record", "path", "from"],
        ),
    ),
    "xedit_redirect": (
        "Replace specific links on current winners. Get path and links_to.record_key from the xedit_record tree. "
        "Use stable Plugin.esp:localID for record, expected_ref (old) and ref (new). Rejects mismatches. Preview only.",
        "changes",
        _rows(
            {"record": IDENT, "path": PATH, "expected_ref": IDENT, "ref": IDENT},
            ["record", "path", "expected_ref", "ref"],
        ),
    ),
    "xedit_translate": (
        "Prepare a translation preview. Each expected value must still equal the current text. "
        "Only existing text fields are accepted. Text beginning with @ stays literal.",
        "translations",
        _rows(
            {"record": IDENT, "path": PATH, "expected": TEXT, "text": TEXT},
            ["record", "path", "expected", "text"],
        ),
    ),
    "xedit_leveled_list": (
        "Preview new LVLI entries, removing exact duplicates by resolved item, level and count. "
        "Use record for the list, item for the linked record.",
        "entries",
        _rows(
            {"record": IDENT, "item": IDENT, "level": COUNT, "count": COUNT},
            ["record", "item", "level", "count"],
        ),
    ),
    "xedit_recipe": (
        "Preview crafting recipes (COBJ). Combine repeated ingredients, preserving their total count.",
        "recipes",
        _rows(
            {
                "editor_id": IDENT,
                "key": IDENT,
                "product": IDENT,
                "workbench": IDENT,
                "count": COUNT,
                "ingredients": _rows({"item": IDENT, "count": COUNT}, ["item", "count"], 255),
            },
            ["editor_id", "product", "workbench", "count", "ingredients"],
            authoring.MAX_RECORDS,
        ),
    ),
}


def _check(value: Any, schema: dict, where: str) -> None:
    kind = schema["type"]
    if kind == "array":
        if (
            not isinstance(value, list)
            or not schema["minItems"] <= len(value) <= schema["maxItems"]
        ):
            raise ValueError(f"{where}: expected 1..{schema['maxItems']} entries")
        for index, item in enumerate(value):
            _check(item, schema["items"], f"{where}[{index}]")
    elif kind == "object":
        if (
            not isinstance(value, dict)
            or set(value) - schema["properties"].keys()
            or set(schema["required"]) - value.keys()
        ):
            raise ValueError(
                f"{where}: required {schema['required']}, accepted {list(schema['properties'])}"
            )
        for key, child in value.items():
            _check(child, schema["properties"][key], f"{where}.{key}")
    elif kind == "integer":
        if type(value) is not int or not schema["minimum"] <= value <= schema["maximum"]:
            raise ValueError(f"{where}: expected integer 1..{schema['maximum']}")
    elif kind == "string":
        authoring._string(value, where, schema["maxLength"])
        if schema.get("minLength") and not value.strip():
            raise ValueError(f"{where}: nonempty text required")


def _recipe(row: dict, index: int) -> dict:
    totals: dict[str, int] = {}
    original: dict[str, str] = {}
    for pair in row["ingredients"]:
        ref = pair["item"]
        plugin, kind, value = ops.parse_ident(ref)
        if kind == "formid" and plugin:
            digits = value.lower().removeprefix("$").removeprefix("0x")
            key = f"{plugin.casefold()}:{digits.zfill(6)}"
        else:
            key = ref.strip().casefold()
        original.setdefault(key, ref)
        totals[key] = totals.get(key, 0) + pair["count"]
    fields = [
        {"path": "CNAM", "ref": row["product"]},
        {"path": "BNAM", "ref": row["workbench"]},
        {"path": "NAM1", "value": row["count"]},
        *[
            {
                "action": "add",
                "path": "Items",
                "combine_counts": True,
                "fields": {r"CNTO\Item": {"ref": original[item]}, r"CNTO\Count": quantity},
            }
            for item, quantity in totals.items()
        ],
    ]
    return {
        "op": "new",
        "signature": "COBJ",
        "editor_id": row["editor_id"],
        "key": row.get(
            "key", row["editor_id"] if len(row["editor_id"]) <= 64 else f"recipe_{index}"
        ),
        "edits": fields,
    }


def plan(name: str, args: dict) -> dict:
    _, column, definition = WORKFLOWS[name]
    rows = args[column]
    _check(rows, definition, column)
    out = {k: args[k] for k in ("name", "author", "description", "light") if k in args}
    if name == "xedit_recipe":
        out["records"] = [_recipe(row, i) for i, row in enumerate(rows, 1)]
    else:
        grouped: dict[str, dict] = {}
        for row in rows:
            if name == "xedit_redirect":
                row = {
                    **row,
                    **{k: ops.stable_key(row[k]) for k in ("record", "expected_ref", "ref")},
                }
                if row["expected_ref"].casefold() == row["ref"].casefold():
                    raise ValueError("The new reference must differ from the existing one")
            ident = row["record"]
            group = grouped.setdefault(ident.strip().casefold(), {"record": ident, "edits": []})
            if name == "xedit_leveled_list":
                edit = {
                    "action": "add",
                    "path": "Leveled List Entries",
                    "unique": True,
                    "fields": {
                        r"LVLO\Level": row["level"],
                        r"LVLO\Reference": {"ref": row["item"]},
                        r"LVLO\Count": row["count"],
                    },
                }
            else:
                edit = {k: v for k, v in row.items() if k != "record"}
                if name == "xedit_merge":
                    edit["action"] = "copy"
            group["edits"].append(edit)
        out["records"] = list(grouped.values())
    authoring.compile_plan(out)
    return out
