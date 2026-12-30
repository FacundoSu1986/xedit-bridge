"""Predicados para el índice de registros. Se aplican antes del offset y el límite."""

from __future__ import annotations

from typing import Any

from . import safety
from .config import Profile

FLAGS = (
    "wins",
    "is_master",
    "has_overrides",
    "injected",
    "deleted",
    "persistent",
    "initially_disabled",
    "visible_when_distant",
    "scripted",
    "identical_to_master",
)
OPS = ("exists", "absent", "eq", "ne", "contains", "links_to")
MAX_TESTS = 16

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "description": "All conditions must match on the selected record version. Use plugin for non-winning versions. Base filters target placed REFR and ACHR.",
    "properties": {
        **{k: {"type": "boolean"} for k in FLAGS},
        "base_key": {
            "type": "string",
            "description": "Stable plugin:localID of a placed object's base.",
        },
        "base_signature": {"type": "string", "minLength": 4, "maxLength": 4},
        "grid": {
            "type": "object",
            "description": "Exterior CELL coordinates or the grid of an exterior REFR/ACHR position. Add parent with a WRLD key to restrict the worldspace.",
            "additionalProperties": False,
            "required": ["x", "y"],
            "properties": {
                axis: {"type": "integer", "minimum": -32768, "maximum": 32767}
                for axis in ("x", "y")
            },
        },
        "fields": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_TESTS,
            "items": {
                "type": "object",
                "required": ["path", "op"],
                "additionalProperties": False,
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 512},
                    "op": {"type": "string", "enum": list(OPS)},
                    "value": {
                        "type": "string",
                        "maxLength": 512,
                        "description": "Required except exists/absent. Exact edit text for eq/ne, case-insensitive for contains, plugin:localID for links_to.",
                    },
                },
            },
        },
    },
}


def normalize(raw: object, prof: Profile) -> dict:
    from . import ops

    def key(value: str) -> str:
        owner, local = ops.stable_key(value).split(":")
        return f"{ops._in_order(prof, owner)}:{local}"

    if raw is None:
        return {}
    if not isinstance(raw, dict) or set(raw) - SCHEMA["properties"].keys():
        raise ValueError("Unknown filter in where")
    spec: dict[str, Any] = {}
    for name, item in raw.items():
        if name in FLAGS:
            if type(item) is not bool:
                raise ValueError(f"where.{name} must be a boolean")
            spec[name] = item
        elif name == "grid":
            if (
                not isinstance(item, dict)
                or set(item) != {"x", "y"}
                or any(
                    type(axis) is not int or not -32768 <= axis <= 32767 for axis in item.values()
                )
            ):
                raise ValueError("where.grid requires integer x and y in -32768..32767")
            spec[name] = {"x": item["x"], "y": item["y"]}
        elif name == "base_signature":
            spec[name] = ops._signature(item)
        elif name == "base_key":
            spec[name] = key(item)
        else:
            if not isinstance(item, list) or not 1 <= len(item) <= MAX_TESTS:
                raise ValueError(f"where.fields needs 1..{MAX_TESTS} tests")
            rows = []
            for test in item:
                if not isinstance(test, dict) or test.get("op") not in OPS:
                    raise ValueError("Unsupported field predicate")
                op = test["op"]
                required = {"path", "op"} if op in ("exists", "absent") else {"path", "op", "value"}
                if set(test) != required or not ops._path(test["path"]):
                    raise ValueError(f"Expected {sorted(required)} for {op}")
                path = ops._path(test["path"])
                row = {"path": path, "op": op}
                if "value" in required:
                    value = test["value"]
                    if (
                        not isinstance(value, str)
                        or len(value) > 512
                        or safety.clean_text(value) != value
                    ):
                        raise ValueError("Invalid text in where.fields")
                    row["value"] = key(value) if op == "links_to" else value
                rows.append(row)
            spec["fields"] = rows
    return spec


def initialize(spec: dict) -> str:
    """Serializar solo claves validadas y constantes. Nunca aceptar código Pascal."""
    from .pascal import pliteral

    result = []
    for key, value in spec.items():
        if key == "fields":
            for item in value:
                result.append("it := flt.A['fields'].AddObject;")
                for name, text in item.items():
                    result.append(f"it.S[{pliteral(name)}] := {pliteral(text)};")
        elif key == "grid":
            for axis in ("x", "y"):
                result.append(f"flt.O['grid'].I['{axis}'] := {value[axis]};")
        elif key in FLAGS:
            result.append(f"flt.B[{pliteral(key)}] := {bool(value)};")
        else:
            result.append(f"flt.S[{pliteral(key)}] := {pliteral(value)};")
    return "\n    ".join(result)


PRELUDE = r"""
function XB_KeyEquals(r: IInterface; const wanted: string): Boolean;
var
  meta: TJsonObject;
begin
  Result := False;
  if not Assigned(r) then Exit;
  if ElementType(r) <> etMainRecord then Exit;
  meta := TJsonObject.Create;
  try
    XB_Identity(r,meta);
    Result := XB_Same(meta.S['record_key'],wanted);
  finally
    meta.Free;
  end;
end;

function XB_Identical(r: IInterface): Boolean;
var
  state: Integer;
begin
  state := ConflictThisForMainRecord(r);
  Result := (state = ctIdenticalToMaster) or (state = ctIdenticalToMasterWinsConflict);
end;

function XB_Filtered(r: IInterface; flt: TJsonObject): Boolean;
var
  t: IInterface;
  test: TJsonObject;
  op, value, actual: string;
  i, gx, gy: Integer;
begin
  Result := True;
  if not Assigned(flt) then Exit;
  Result := False;
  if flt.Contains('wins') then
    if flt.B['wins'] <> IsWinningOverride(r) then Exit;
  if flt.Contains('is_master') then
    if flt.B['is_master'] <> IsMaster(r) then Exit;
  if flt.Contains('has_overrides') then
    if flt.B['has_overrides'] <> (OverrideCount(MasterOrSelf(r)) > 0) then Exit;
  if flt.Contains('injected') then
    if flt.B['injected'] <> IsInjected(r) then Exit;
  if flt.Contains('deleted') then
    if flt.B['deleted'] <> GetIsDeleted(r) then Exit;
  if flt.Contains('persistent') then
    if flt.B['persistent'] <> GetIsPersistent(r) then Exit;
  if flt.Contains('initially_disabled') then
    if flt.B['initially_disabled'] <> GetIsInitiallyDisabled(r) then Exit;
  if flt.Contains('visible_when_distant') then
    if flt.B['visible_when_distant'] <> GetIsVisibleWhenDistant(r) then Exit;
  if flt.Contains('scripted') then
    if flt.B['scripted'] <> ElementExists(r,'VMAD') then Exit;
  if flt.Contains('identical_to_master') then
    if flt.B['identical_to_master'] <> XB_Identical(r) then Exit;
  if flt.Contains('grid') then begin
    if not XB_Coordinates(r,nil,gx,gy) then Exit;
    if (gx <> flt.O['grid'].I['x']) or (gy <> flt.O['grid'].I['y']) then Exit;
  end;
  if flt.Contains('base_key') or flt.Contains('base_signature') then begin
    if (Signature(r) <> 'REFR') and (Signature(r) <> 'ACHR') then Exit;
    t := BaseRecord(r);
    if not Assigned(t) then Exit;
    if flt.Contains('base_signature') then
      if Signature(t) <> flt.S['base_signature'] then Exit;
    if flt.Contains('base_key') then
      if not XB_KeyEquals(t,flt.S['base_key']) then Exit;
  end;
  if flt.Contains('fields') then
    for i := 0 to flt.A['fields'].Count - 1 do begin
      test := flt.A['fields'].O[i];
      op := test.S['op'];
      t := ElementByPath(r,test.S['path']);
      if op = 'absent' then begin
        if Assigned(t) then Exit;
      end else begin
        if not Assigned(t) then Exit;
        if op = 'links_to' then begin
          if not XB_KeyEquals(LinksTo(t),test.S['value']) then Exit;
        end else if op <> 'exists' then begin
          actual := GetEditValue(t);
          value := test.S['value'];
          if (op = 'eq') and (actual <> value) then Exit;
          if (op = 'ne') and (actual = value) then Exit;
          if (op = 'contains') and (Pos(XB_Lower(value),XB_Lower(actual)) = 0) then Exit;
        end;
      end;
    end;
  Result := True;
end;
"""
