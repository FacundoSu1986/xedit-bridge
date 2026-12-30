"""Restricciones documentadas en wbDefinitionsTES5.pas, no inferidas de un valor.

Las definiciones cambian con la versión. Si un dato no está documentado acá
se deja desconocido. Los campos y opciones presentes se leen siempre en xEdit.
"""

from __future__ import annotations

import re

SOURCE = "https://github.com/TES5Edit/TES5Edit/blob/f5c00f3fa3ee39511185515802647246c807f759/Core/wbDefinitionsTES5.pas"
ITEM_TARGETS = "ARMO AMMO APPA MISC WEAP BOOK LVLI KEYM ALCH LIGH INGR SLGM SCRL"
_FIELDS: dict[str, dict[str, dict]] = {}


def _add(signatures: str, path: str, line: int, *, source: str = SOURCE, **constraints) -> None:
    for sig in signatures.split():
        _FIELDS.setdefault(sig, {})[path] = {
            "source": f"{source}#L{line}",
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
for _label, _line in (
    ("Speed", 13057),
    ("Reach", 13058),
    ("Sight FOV", 13070),
    ("Range Min", 13076),
    ("Range Max", 13077),
    ("Animation Attack Mult", 13100),
    ("Rumble - Left Motor Strength", 13102),
    ("Rumble - Right Motor Strength", 13103),
    ("Rumble - Duration", 13104),
    ("Stagger", 13110),
):
    _add("WEAP", rf"DNAM\{_label}", _line, kind="float")
_add("WEAP", r"DNAM\Flags", 13059, kind="flags", storage="uint16")
_add("WEAP", r"DNAM\Flags2", 13084, kind="flags", storage="uint32")
_integer("WEAP", r"DNAM\# Projectiles", 13074, 8)
_integer("WEAP", r"CRDT\Damage", 13114, 16)
_add("WEAP", r"CRDT\% Mult", 13116, kind="float")
_ref("WEAP", r"CRDT\Effect", 13121, "SPEL")
_ref("WEAP", "CNAM", 13136, "WEAP")
_ref("WEAP", "WNAM", 13041, "STAT")
for _i, _code in enumerate(("SNAM", "XNAM", "NAM7", "TNAM", "UNAM", "NAM9", "NAM8")):
    _ref("WEAP", _code, 13042 + _i, "SNDR")

_ref("ARMO", "RNAM", 6247, "RACE")
_ref("ARMO", "TNAM", 6257, "ARMO")
_integer("ARMO", r"DATA\Value", 6253, 32, True)
_add("ARMO", r"DATA\Weight", 6254, kind="float")
_add("ARMO", "DNAM", 6256, kind="scaled_integer", storage="int32", divisor=100, optional=False)
_add("ARMO", "Armature", 6251, kind="list", sorted=False)
_ref("ARMO", r"Armature\[]", 6251, "ARMA")
_integer("MISC", r"DATA\Value", 10818, 32, True)
_add("MISC", r"DATA\Weight", 10819, kind="float")
_add("GLOB", "FNAM", 7495, kind="enum", storage="uint8")
_add("GLOB", "FLTV", 7500, kind="float", optional=False)
_add("FLST", "FormIDs", 8471, kind="list", order="context_dependent")

_ref("NPC_", "RNAM", 10940, "RACE", False)
_ref("NPC_", "VTCK", 10938, "VTYP")
_ref("NPC_", "INAM", 10937, "LVLI")
_ref("NPC_", "TPLT", 10939, "LVLN NPC_")
_ref("NPC_", "WNAM", 10944, "ARMO")
_ref("NPC_", "ANAM", 10945, "ARMO")
_add("NPC_", r"ACBS\Template Flags", 10918, kind="flags", storage="uint16")
for _field, _line in (
    ("Health Offset", 10933),
    ("Magicka Offset", 10908),
    ("Stamina Offset", 10909),
):
    _integer("NPC_", rf"ACBS\{_field}", _line, 16, True)
for _field, _line in (
    ("Calc min level", 10914),
    ("Calc max level", 10915),
    ("Speed Multiplier", 10916),
):
    _integer("NPC_", rf"ACBS\{_field}", _line, 16)

_ref("COBJ", "BNAM", 10853, "KYWD")
_add("COBJ", "CNAM", 10852, kind="reference", optional=True)
_integer("COBJ", "NAM1", 10854, 16)
for _types, _line in (("COBJ", 4128), ("CONT NPC_", 4117)):
    _integer(_types, "COCT", 4122, 32)
    _add(
        _types,
        "Items",
        _line + 5 if _types == "COBJ" else 4123,
        kind="list",
        sorted=True,
        optional=True,
    )
    _ref(_types, r"Items\[]\CNTO\Item", _line, ITEM_TARGETS, False)
    _integer(_types, r"Items\[]\CNTO\Count", _line + 1, 32, True)

_integer("LVLI LVLN LVSP", "LVLD", 4089, 8, optional=False)
_integer("LVLI LVLN LVSP", "LLCT", 4086, 8)
for _sig, _line, _list, _targets in (
    ("LVLI", 10547, 10629, ITEM_TARGETS),
    ("LVLN", 10567, 10613, "NPC_ LVLN"),
    ("LVSP", 10587, 10642, "SPEL LVSP"),
):
    _add(_sig, "Leveled List Entries", _list, kind="list", sorted=True, optional=True)
    _integer(_sig, r"Leveled List Entries\[]\LVLO\Level", _line, 16, _sig == "LVLN")
    _integer(_sig, r"Leveled List Entries\[]\LVLO\Count", _line + 3, 16, _sig == "LVLN")
    _ref(_sig, r"Leveled List Entries\[]\LVLO\Reference", _line + 2, _targets, False)
_add("WEAP ARMO BOOK", "KWDA", 4096, kind="list", sorted=True, optional=True)
_ref("WEAP ARMO BOOK", r"KWDA\[]", 4096, "KYWD")

_COMMON = SOURCE.replace("wbDefinitionsTES5", "wbDefinitionsCommon")
_add("CELL", "DATA", 6440, kind="flags", storage="uint16", optional=False)
for _i, _axis in enumerate("XY"):
    _integer("CELL", rf"XCLC\{_axis}", 510 + _i, 32, True, source=_COMMON)
    _integer("WRLD", rf"WCTR\{_axis}", 13164 + _i, 16, True)
_add("CELL", r"XCLC\Land Flags", 512, source=_COMMON, kind="flags", storage="uint8")
_add("CELL", "XCLW", 6489, kind="float")
for _code, _line, _target in (
    ("XLCN", 6493, "LCTN"),
    ("XCWT", 6503, "WATR"),
    ("XCAS", 6508, "ASPC"),
    ("XEZN", 6509, "ECZN"),
    ("XCMO", 6510, "MUSC"),
    ("XCIM", 6511, "IMGS"),
):
    _ref("CELL", _code, _line, _target)
for _code, _line, _target in (
    ("LTMP", 13167, "LGTM"),
    ("XEZN", 13168, "ECZN"),
    ("XLCN", 13169, "LCTN"),
    ("CNAM", 13185, "CLMT"),
    ("NAM2", 13186, "WATR"),
    ("NAM3", 13187, "WATR"),
):
    _ref("WRLD", _code, _line, _target)
_add("WRLD", "NAM4", 13188, kind="float")
_add("WRLD", r"DNAM\Default Land Height", 13190, kind="float")
_add("WRLD", r"DNAM\Default Water Height", 13191, kind="float")
_ref("ACHR", "NAME", 5237, "NPC_", False)
_ref(
    "REFR",
    "NAME",
    12237,
    "TREE SNDR ACTI DOOR STAT FURN CONT ARMO AMMO LVLN LVLC MISC WEAP BOOK KEYM ALCH LIGH GRAS ASPC IDLM ARMA INGR MSTT TACT TXST FLOR SLGM SCRL SOUN APPA SPEL ARTO ADDN",
    False,
)
_add("REFR ACHR", "XSCL", 4661, kind="float", optional=True)
for _i, _axis in enumerate("XYZ"):
    _add("REFR ACHR", rf"DATA\Position\{_axis}", 2941 + _i, kind="float", source=_COMMON)
    _add("REFR ACHR", rf"DATA\Rotation\{_axis}", 2972 + _i, kind="angle", source=_COMMON)

_add("DIAL", "PNAM", 6922, kind="float", optional=False)
_ref("DIAL", "BNAM", 6923, "DLBR")
_ref("DIAL", "QNAM", 6924, "QUST")
_add("DIAL", r"DATA\Topic Flags", 6928, kind="flags", storage="uint8")
_add("DIAL", r"DATA\Category", 6931, kind="enum", storage="uint8")
_add("INFO", "Responses", 10296, kind="list", sorted=False)
_add("INFO", r"Responses\[]\NAM1", 10309, kind="localized_string")
_add("INFO", r"Responses\[]\NAM2", 10310, kind="string")
_integer("INFO", r"Responses\[]\TRDT\Response number", 10301, 8)
_ref("INFO", r"Responses\[]\TRDT\Sound", 10303, "SNDR")


def canonical(path: str) -> str:
    # Una descripción legible acompaña a las firmas de cuatro caracteres.
    # Los guiones en etiquetas como «Rumble - Duration» sí forman parte del nombre.
    return "\\".join(
        re.sub(r"\[\d+\]", "[]", re.sub(r"^([A-Z0-9_]{4}) - .+", r"\1", part))
        for part in path.split("\\")
    ).casefold()


def signatures() -> list[str]:
    return sorted(_FIELDS)


_RULES = {
    (sig, canonical(path)): info for sig, fields in _FIELDS.items() for path, info in fields.items()
}


def constraints(signature: str, path: str) -> dict | None:
    return _RULES.get((signature, canonical(path)))


def describe(data: dict) -> None:
    """Separar los datos devueltos por el adaptador de los declarados en la fuente."""
    data["constraints_complete"] = False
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
