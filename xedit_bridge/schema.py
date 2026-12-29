"""Restricciones documentadas en wbDefinitionsTES5.pas, no inferidas de un valor.

Las definiciones cambian con la versión. Si un dato no está documentado acá
se deja desconocido. Los campos y opciones presentes se leen siempre en xEdit.
"""

from __future__ import annotations

import re

SOURCE = "https://github.com/TES5Edit/TES5Edit/blob/f5c00f3fa3ee39511185515802647246c807f759/Core/wbDefinitionsTES5.pas"
ITEM_TARGETS = "ARMO AMMO APPA MISC WEAP BOOK LVLI KEYM ALCH LIGH INGR SLGM SCRL"
_FIELDS: dict[str, dict[str, dict]] = {}


def _add(signatures: str, path: str, line: int, **constraints) -> None:
    for sig in signatures.split():
        _FIELDS.setdefault(sig, {})[path] = {
            "source": f"{SOURCE}#L{line}",
            "engine_observed": False,
            **constraints,
        }


def _integer(sig: str, path: str, line: int, width: int, signed: bool = False, **extra) -> None:
    _add(
        sig,
        path,
        line,
        kind="integer",
        minimum=-(1 << (width - 1)) if signed else 0,
        maximum=(1 << (width - int(signed))) - 1,
        **extra,
    )


def _ref(sig: str, path: str, line: int, targets: str, optional: bool = True) -> None:
    _add(sig, path, line, kind="reference", targets=targets.split(), optional=optional)


_integer("WEAP", r"DATA\Damage", 13052, 16)
_integer("WEAP", r"DATA\Value", 13050, 32)
_add("WEAP", r"DATA\Weight", 13051, kind="float")
_add("WEAP", r"DNAM\Animation Type", 13055, kind="enum", storage="uint8")
_add("WEAP", r"DNAM\Speed", 13056, kind="float")
_add("WEAP", r"DNAM\Reach", 13057, kind="float")
_add("WEAP", r"DNAM\Flags", 13058, kind="flags", storage="uint16")
_ref("WEAP", "CNAM", 13136, "WEAP")
_ref("WEAP", "TNAM", 13045, "SNDR")
_ref("ARMO", "RNAM", 6222, "RACE")
_ref("ARMO", "TNAM", 6222, "ARMO")
_integer("ARMO", r"DATA\Value", 6222, 32, True)
_add("ARMO", r"DATA\Weight", 6222, kind="float")
_add("ARMO", "DNAM", 6222, kind="scaled_integer", storage="int32", divisor=100, optional=False)
_ref("ARMO", r"Armature\[]", 6222, "ARMA")
_ref("NPC_", "RNAM", 10863, "RACE", False)
_ref("NPC_", "VTCK", 10863, "VTYP")
_ref("NPC_", "INAM", 10863, "LVLI")
_ref("NPC_", "TPLT", 10863, "LVLN NPC_")
for _field in ("Health Offset", "Magicka Offset", "Stamina Offset"):
    _integer("NPC_", f"ACBS\\{_field}", 10863, 16, True)
_ref("COBJ", "BNAM", 10847, "KYWD")
_add("COBJ", "CNAM", 10847, kind="reference", optional=True)
_integer("COBJ", "NAM1", 10847, 16)
_integer("LVLI LVLN LVSP", "LVLD", 4089, 8)
_add("LVLI", "Leveled List Entries", 10617, kind="list", sorted=True, optional=True)
_integer("LVLI", r"Leveled List Entries\[]\LVLO\Level", 10547, 16)
_integer("LVLI", r"Leveled List Entries\[]\LVLO\Count", 10550, 16)
_ref("LVLI", r"Leveled List Entries\[]\LVLO\Reference", 10549, ITEM_TARGETS, False)
_add("WEAP ARMO BOOK", "KWDA", 4096, kind="list", sorted=True, optional=True)
_ref("WEAP ARMO BOOK", r"KWDA\[]", 4096, "KYWD")


def canonical(path: str) -> str:
    return "\\".join(
        re.sub(r"\[\d+\]", "[]", part.split(" - ", 1)[0]) for part in path.split("\\")
    ).casefold()


def constraints(signature: str, path: str) -> dict | None:
    key = canonical(path)
    return next(
        (info for name, info in _FIELDS.get(signature, {}).items() if canonical(name) == key), None
    )


def describe(data: dict) -> None:
    """Separar los datos devueltos por el adaptador de los declarados en la fuente."""
    if "definitions" in data:
        for item in data["definitions"]:
            item["engine_observed"] = True
        if len(data["definitions"]) == 1:
            data["known_fields"] = _FIELDS.get(data["definitions"][0]["signature"], {})
        data["scope"] = "record_definitions"
        return
    signature = data.get("sig", "")
    data["scope"] = "observed_record"
    data["engine_observed"] = bool(data.get("exists"))
    data["constraints"] = constraints(signature, data.get("path", ""))
    if not data.get("path"):
        data["known_fields"] = _FIELDS.get(signature, {})
    data["constraints_complete"] = False
