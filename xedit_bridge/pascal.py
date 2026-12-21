"""Pascal task generation for the xEdit scripting engine.

Every task is a self-contained unit (``XBTask.pas``) that xEdit compiles with its
embedded JvInterpreter and runs head-less via ``-script:`` + ``-autoexit``.

Two hard rules learned from the interpreter:

* it has no string indexing (``s[i]``) and no ``Char`` arithmetic, so every
  character operation goes through ``Pos``/``Copy``;
* it reads the script file as ANSI (CP1252), so any non-ASCII byte written to
  the ``.pas`` is silently mangled. Every user string is therefore emitted as
  pure ASCII using ``#NNN`` char literals (see :func:`pliteral`).
"""

from __future__ import annotations

import re
from typing import Iterable

PRELUDE = r"""
const
  XB_OUT = @OUT@;

  XB_RUN_ID = @RUNID@;

  XB_UP = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
  XB_LO = 'abcdefghijklmnopqrstuvwxyz';
  XB_HEXDIGITS = '0123456789ABCDEF';

var
  XB_Root: TJsonObject;


function XB_R: TJsonObject;
begin
  if not Assigned(XB_Root) then begin
    XB_Root := TJsonObject.Create;
    XB_Root.B['ok'] := True;
    XB_Root.S['run_id'] := XB_RUN_ID;
  end;
  Result := XB_Root;
end;

procedure XB_Fail(const msg: string);
begin
  XB_R.B['ok'] := False;
  XB_R.A['errors'].Add(msg);
end;

function XB_Lower(const s: string): string;
var
  i, p: Integer;
  c, r: string;
begin
  r := '';
  for i := 1 to Length(s) do begin
    c := Copy(s, i, 1);
    p := Pos(c, XB_UP);
    if p > 0 then
      r := r + Copy(XB_LO, p, 1)
    else
      r := r + c;
  end;
  Result := r;
end;

function XB_Upper(const s: string): string;
var
  i, p: Integer;
  c, r: string;
begin
  r := '';
  for i := 1 to Length(s) do begin
    c := Copy(s, i, 1);
    p := Pos(c, XB_LO);
    if p > 0 then
      r := r + Copy(XB_UP, p, 1)
    else
      r := r + c;
  end;
  Result := r;
end;

function XB_Same(const a, b: string): Boolean;
begin
  Result := XB_Lower(a) = XB_Lower(b);
end;

function XB_Hex(const s: string): Cardinal;
var
  i, p: Integer;
  t, c: string;
begin
  Result := 0;
  t := XB_Upper(s);
  if Copy(t, 1, 1) = '$' then
    t := Copy(t, 2, Length(t) - 1);
  if Copy(t, 1, 2) = '0X' then
    t := Copy(t, 3, Length(t) - 2);
  for i := 1 to Length(t) do begin
    c := Copy(t, i, 1);
    p := Pos(c, XB_HEXDIGITS);
    if p = 0 then begin
      Result := 0;
      Exit;
    end;
    Result := Result * 16;
    Result := Result + (p - 1);
  end;
end;

function XB_File(const name: string): IInterface;
var
  i: Integer;
begin
  Result := nil;
  for i := 0 to FileCount - 1 do
    if XB_Same(GetFileName(FileByIndex(i)), name) then begin
      Result := FileByIndex(i);
      Exit;
    end;
  XB_Fail('plugin not loaded: ' + name);
end;

{ Digits of a FormID literal once '$' / '0x' are removed. }
function XB_HexBody(const s: string): string;
var
  t: string;
begin
  t := XB_Upper(s);
  if Copy(t, 1, 1) = '$' then
    t := Copy(t, 2, Length(t) - 1);
  if Copy(t, 1, 2) = '0X' then
    t := Copy(t, 3, Length(t) - 2);
  Result := t;
end;

function XB_IsHex(const s: string): Boolean;
var
  i: Integer;
  t: string;
begin
  t := XB_HexBody(s);
  Result := (Length(t) >= 1) and (Length(t) <= 8);
  for i := 1 to Length(t) do
    if Pos(Copy(t, i, 1), XB_HEXDIGITS) = 0 then
      Result := False;
end;

{ The version of a record that aFile owns: aFile's own definition or, failing
  that, its override of the record. nil when aFile has no version of it. }
function XB_OverrideIn(aFile, base: IInterface): IInterface;
var
  m, o: IInterface;
  i: Integer;
begin
  Result := nil;
  m := MasterOrSelf(base);
  if XB_Same(GetFileName(GetFile(m)), GetFileName(aFile)) then begin
    Result := m;
    Exit;
  end;
  for i := 0 to OverrideCount(m) - 1 do begin
    o := OverrideByIndex(m, i);
    if XB_Same(GetFileName(GetFile(o)), GetFileName(aFile)) then begin
      Result := o;
      Exit;
    end;
  end;
end;

{ Record DEFINED by aFile, from its file-local id (the 6 digits of
  plugin:000804).

  Inside a plugin the prefix of its own records is its master count, so the
  file-space FormID is MasterCount * 2^24 + local. FileFormIDtoLoadOrderFormID
  maps that to the load-order FormID (05xxxxxx, or FExxxxxx for light plugins),
  so nothing here depends on the load-order index or on the ESL layout.
  (Passing the bare local id would mean "master #0", i.e. Skyrim.esm: that was
  the old mistake.) The record found is re-checked against the file and against
  the file-space FormID, so an id that also exists in a lower plugin can never be
  returned for aFile. }
function XB_ResolveLocal(aFile: IInterface; lid: Cardinal): IInterface;
var
  want, lo: Cardinal;
  r: IInterface;
begin
  Result := nil;
  want := (MasterCount(aFile) * 16777216) + lid;
  lo := FileFormIDtoLoadOrderFormID(aFile, want);
  r := RecordByFormID(aFile, lo, True);
  if Assigned(r) then
    if XB_Same(GetFileName(GetFile(r)), GetFileName(aFile)) and (FormID(r) = want) then
      Result := r;
end;

{ Resolve a FormID literal to a record for aFile.

    1-6 digits  file-local id: a record DEFINED by aFile (000804, 0x804, $804)
    8 digits    absolute load-order FormID (05000804, $FE000800); when the record
                lives in another plugin, aFile's override of it is returned
    7 digits    rejected (ambiguous)

  strict = True is for anything that writes or copies: the result is always a
  record owned by aFile, otherwise it fails. strict = False (read-only) may
  return the record from the plugin that defines it; callers report that. }
function XB_ResolveIn(aFile: IInterface; const hex: string; strict: Boolean): IInterface;
var
  fid: Cardinal;
  digits: Integer;
  r, o: IInterface;
  want, got: string;
begin
  Result := nil;
  want := GetFileName(aFile);
  if not XB_IsHex(hex) then begin
    XB_Fail('invalid FormID: ' + hex);
    Exit;
  end;
  digits := Length(XB_HexBody(hex));
  if digits = 7 then begin
    XB_Fail('ambiguous FormID ' + hex + ': use 6 digits (local id) or 8 digits (load-order FormID)');
    Exit;
  end;
  fid := XB_Hex(hex);
  if digits < 7 then begin
    r := XB_ResolveLocal(aFile, fid);
    if not Assigned(r) then
      XB_Fail('record not found in ' + want + ': local id ' + hex)
    else
      Result := r;
    Exit;
  end;
  r := RecordByFormID(aFile, fid, True);
  if not Assigned(r) then begin
    XB_Fail('record not found: ' + hex);
    Exit;
  end;
  got := GetFileName(GetFile(r));
  if XB_Same(got, want) then begin
    Result := r;
    Exit;
  end;
  o := XB_OverrideIn(aFile, r);
  if Assigned(o) then begin
    Result := o;
    Exit;
  end;
  if strict then
    XB_Fail('record ' + hex + ' belongs to ' + got + ', not ' + want +
      ' (no override there) - refusing to edit it (create an override first)')
  else
    Result := r;
end;

{ Read-only lookup: may return a record owned by another plugin. }
function XB_RecAny(aFile: IInterface; const hex: string): IInterface;
begin
  Result := XB_ResolveIn(aFile, hex, False);
end;

{ Lookup for every write/copy path: the record is always owned by aFile. }
function XB_RecStrict(aFile: IInterface; const hex: string): IInterface;
begin
  Result := XB_ResolveIn(aFile, hex, True);
end;

function XB_RecByEdidAny(aFile: IInterface; const edid: string): IInterface;
begin
  Result := RecordByEditorID(aFile, edid);
  if not Assigned(Result) then
    XB_Fail('editor id not found: ' + edid);
end;

function XB_RecByEdid(aFile: IInterface; const edid: string): IInterface;
begin
  Result := RecordByEditorID(aFile, edid);
  if not Assigned(Result) then
    XB_Fail('editor id not found: ' + edid)
  else if not XB_Same(GetFileName(GetFile(Result)), GetFileName(aFile)) then begin
    XB_Fail('record ' + edid + ' belongs to ' + GetFileName(GetFile(Result)) +
      ', not ' + GetFileName(aFile));
    Result := nil;
  end;
end;

procedure XB_Dump(e: IInterface; arr: TJsonArray; var count: Integer; maxn: Integer);
var
  i: Integer;
  it: TJsonObject;
  c: IInterface;
  v: string;
begin
  if count >= maxn then Exit;
  it := arr.AddObject;
  try
    it.S['p'] := Path(e);
  except
    it.S['p'] := '';
  end;
  try
    it.S['n'] := Name(e);
  except
    it.S['n'] := '';
  end;
  try
    v := GetEditValue(e);
  except
    v := '';
  end;
  it.S['v'] := v;
  Inc(count);
  if ElementCount(e) > 0 then
    for i := 0 to ElementCount(e) - 1 do begin
      c := ElementByIndex(e, i);
      if Assigned(c) then XB_Dump(c, arr, count, maxn);
    end;
end;

{ Walks a signature group, descending into block/sub-block groups (interior
  cells live two levels down). 'fields' is a |-separated list of element paths
  that become keys of each emitted object. 'filter' is a lower-case substring
  matched against the EditorID. }
procedure XB_WalkGroup(aGroup: IInterface; const sig, filter, fields: string;
  arr: TJsonArray; var n: Integer; limit: Integer);
var
  i, p: Integer;
  r: IInterface;
  it: TJsonObject;
  s, rest, path: string;
begin
  if not Assigned(aGroup) then Exit;
  for i := 0 to ElementCount(aGroup) - 1 do begin
    if n < limit then begin
      r := ElementByIndex(aGroup, i);
      if Assigned(r) then begin
        s := '';
        try
          s := Signature(r);
        except
          s := '';
        end;
        if s = sig then begin
          if (Length(filter) = 0) or (Pos(filter, XB_Lower(EditorID(r))) > 0) then begin
            it := arr.AddObject;
            it.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
            it.S['sig'] := s;
            it.S['edid'] := EditorID(r);
            it.S['file'] := GetFileName(GetFile(r));
            rest := fields;
            while Length(rest) > 0 do begin
              p := Pos('|', rest);
              if p > 0 then begin
                path := Copy(rest, 1, p - 1);
                rest := Copy(rest, p + 1, Length(rest) - p);
              end else begin
                path := rest;
                rest := '';
              end;
              if Length(path) > 0 then
                it.S[path] := GetElementEditValues(r, path);
            end;
            Inc(n);
          end;
        end else begin
          if s = 'GRUP' then
            XB_WalkGroup(r, sig, filter, fields, arr, n, limit);
        end;
      end;
    end;
  end;
end;

{ Fill obj with the values of 'fields' (|-separated element paths) read from e.
  Missing/unreadable paths become ''. Keys are the paths themselves, so the
  Python side can diff versions field by field. }
procedure XB_FillFields(e: IInterface; const fields: string; obj: TJsonObject);
var
  p: Integer;
  rest, path: string;
begin
  rest := fields;
  while Length(rest) > 0 do begin
    p := Pos('|', rest);
    if p > 0 then begin
      path := Copy(rest, 1, p - 1);
      rest := Copy(rest, p + 1, Length(rest) - p);
    end else begin
      path := rest;
      rest := '';
    end;
    if Length(path) > 0 then begin
      try
        obj.S[path] := GetElementEditValues(e, path);
      except
        obj.S[path] := '';
      end;
    end;
  end;
end;

{ One version of a record in the override chain. isWinner marks the version
  that actually wins in the current load order (the last override, or the
  master when there are no overrides). }
procedure XB_AddVersion(e: IInterface; const fields: string; arr: TJsonArray; isWinner: Boolean);
var
  it: TJsonObject;
begin
  it := arr.AddObject;
  it.S['file'] := GetFileName(GetFile(e));
  it.S['formid'] := IntToHex(GetLoadOrderFormID(e), 8);
  it.S['sig'] := Signature(e);
  try
    it.S['edid'] := EditorID(e);
  except
    it.S['edid'] := '';
  end;
  it.I['load_order'] := GetLoadOrder(GetFile(e));
  it.B['is_winner'] := isWinner;
  it.B['is_master'] := XB_Same(GetFileName(GetFile(MasterOrSelf(e))), GetFileName(GetFile(e)));
  XB_FillFields(e, fields, it);
end;

{ Walks a signature group and emits only records that have at least one
  override (OverrideCount > 0). Used by the conflict scanner: the winner's
  field values plus the chain size are enough to decide what to inspect. }
procedure XB_WalkConflicts(aGroup: IInterface; const sig, fields: string;
  arr: TJsonArray; var n: Integer; limit: Integer);
var
  i: Integer;
  r, m: IInterface;
  s: string;
  it: TJsonObject;
begin
  if not Assigned(aGroup) then Exit;
  for i := 0 to ElementCount(aGroup) - 1 do begin
    if n >= limit then Exit;
    r := ElementByIndex(aGroup, i);
    if Assigned(r) then begin
      s := '';
      try
        s := Signature(r);
      except
        s := '';
      end;
      if s = sig then begin
        m := MasterOrSelf(r);
        if OverrideCount(m) > 0 then begin
          it := arr.AddObject;
          it.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
          it.S['sig'] := s;
          try
            it.S['edid'] := EditorID(r);
          except
            it.S['edid'] := '';
          end;
          it.S['file'] := GetFileName(GetFile(r));
          it.S['master_file'] := GetFileName(GetFile(m));
          it.I['override_count'] := OverrideCount(m);
          it.I['load_order'] := GetLoadOrder(GetFile(r));
          XB_FillFields(r, fields, it);
          Inc(n);
        end;
      end else begin
        if s = 'GRUP' then
          XB_WalkConflicts(r, sig, fields, arr, n, limit);
      end;
    end;
  end;
end;
"""

TEMPLATE = r"""unit XBTask;

@PRELUDE@

function Initialize: Integer;
var
  f, r, g, c, t, el, w, u: IInterface;
  i, j, n: Integer;
  arr: TJsonArray;
  it: TJsonObject;
  sl: TStringList;
  fs: TFileStream;
  s, v: string;
begin
  Result := 1;
  try
@BODY@
  except
    on E: Exception do XB_Fail('unhandled exception: ' + E.Message);
  end;
  { Completion sentinel: the bridge only trusts a result that carries this run's
    run_id AND done = true, so a half-written or foreign file is never a verdict. }
  XB_R.B['done'] := True;
  try
    XB_R.SaveToFile(XB_OUT, False);
  except
    on E: Exception do begin
      try
        sl := TStringList.Create;
        sl.Text := XB_R.ToJSON(False);
        sl.SaveToFile(XB_OUT);
        sl.Free;
      except
        on E2: Exception do ;
      end;
    end;
  end;
end;

function Process(e: IInterface): Integer;
begin
  Result := 0;
end;

function Finalize: Integer;
begin
  Result := 0;
end;

end.
"""


def pliteral(value: str) -> str:
    """Render *value* as a pure-ASCII Pascal string expression.

    The interpreter reads the script as CP1252, so raw UTF-8 bytes are mangled
    (``ñ`` became ``Ã±``). Anything outside printable ASCII is emitted as a
    ``#NNN`` char literal, which the interpreter handles correctly. Characters
    above U+00FF cannot be stored in the plugin encoding, so they are rejected
    instead of silently corrupted.
    """
    text = "" if value is None else str(value)
    parts: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            parts.append("'" + "".join(buf) + "'")
            buf.clear()

    for ch in text:
        code = ord(ch)
        if 32 <= code <= 126:
            buf.append("''" if ch == "'" else ch)
        else:
            if code > 255:
                raise ValueError(
                    f"character U+{code:04X} ({ch!r}) cannot be stored in the "
                    "plugin encoding (CP1252)"
                )
            flush()
            parts.append(f"#{code}")
    flush()
    if not parts:
        return "''"
    return " + ".join(parts)


def _indent(text: str, spaces: int = 4) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line for line in text.splitlines())


def render(body: str, out_path: str, run_id: str) -> str:
    """La plantilla de lectura solo permite emitir el informe de esta sesión."""
    # La sustitución en una sola pasada evita interpretar texto del usuario como código.
    literales = {"@RUNID@": pliteral(run_id), "@OUT@": pliteral(out_path)}
    prelude = re.sub(r"@RUNID@|@OUT@", lambda m: literales[m.group()], PRELUDE)
    partes = {"@BODY@": _indent(body.strip(), 4), "@PRELUDE@": prelude.strip()}
    return re.sub(r"@BODY@|@PRELUDE@", lambda m: partes[m.group()], TEMPLATE)


# --------------------------------------------------------------------------
# task bodies
# --------------------------------------------------------------------------


def body_selftest() -> str:
    return r"""
    XB_R.S['engine'] := wbAppName + ' ' + IntToStr(wbVersionNumber);
    XB_R.S['game'] := wbGameName;
    XB_R.S['master'] := wbGameMasterEsm;
    XB_R.S['data_path'] := DataPath;
    XB_R.S['scripts_path'] := ScriptsPath;
    XB_R.I['file_count'] := FileCount;
    arr := XB_R.A['files'];
    for i := 0 to FileCount - 1 do begin
      f := FileByIndex(i);
      it := arr.AddObject;
      it.S['name'] := GetFileName(f);
      it.I['records'] := RecordCount(f);
    end;
    XB_R.S['hex_roundtrip'] := IntToHex(XB_Hex('0A000801'), 8);
    XB_R.S['lower_roundtrip'] := XB_Lower('AbC');
    XB_R.B['json_ok'] := True;
    """


def body_plugins() -> str:
    return r"""
    arr := XB_R.A['plugins'];
    for i := 0 to FileCount - 1 do begin
      f := FileByIndex(i);
      it := arr.AddObject;
      it.S['name'] := GetFileName(f);
      it.I['load_order'] := GetLoadOrder(f);
      it.B['esm'] := GetIsESM(f);
      it.I['records'] := RecordCount(f);
      it.I['masters'] := MasterCount(f);
      for j := 0 to MasterCount(f) - 1 do
        it.A['master_list'].Add(GetFileName(MasterByIndex(f, j)));
    end;
    """


def body_query(
    signature: str,
    plugin: str,
    edid_contains: str | None = None,
    limit: int = 100,
    fields: Iterable[tuple[str, str]] | None = None,
) -> str:
    paths = [path for _key, path in (fields or [])]
    field_spec = "|".join(paths)
    filter_spec = (edid_contains or "").lower()
    return f"""
    f := XB_File({pliteral(plugin)});
    if Assigned(f) then begin
      arr := XB_R.A['records'];
      n := 0;
      g := GroupBySignature(f, {pliteral(signature)});
      if Assigned(g) then begin
        XB_WalkGroup(g, {pliteral(signature)}, {pliteral(filter_spec)}, {pliteral(field_spec)}, arr, n, {int(limit)});
        XB_R.I['count'] := n;
      end else
        XB_Fail('no group ' + {pliteral(signature)} + ' in ' + {pliteral(plugin)});
    end;
    """


def body_record(
    ident: str,
    kind: str,
    plugin: str,
    max_nodes: int = 400,
) -> str:
    lookup = (
        f"XB_RecAny(f, {pliteral(ident)})"
        if kind == "formid"
        else f"XB_RecByEdidAny(f, {pliteral(ident)})"
    )
    return f"""
    f := XB_File({pliteral(plugin)});
    if Assigned(f) then begin
      r := {lookup};
      if Assigned(r) then begin
        it := XB_R.A['record'].AddObject;
        it.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
        it.S['sig'] := Signature(r);
        it.S['edid'] := EditorID(r);
        it.S['file'] := GetFileName(GetFile(r));
        it.S['requested_file'] := {pliteral(plugin)};
        if not XB_Same(GetFileName(GetFile(r)), {pliteral(plugin)}) then
          it.S['warning'] := 'record resolved in ' + GetFileName(GetFile(r)) +
            ', not in ' + {pliteral(plugin)};
        n := 0;
        XB_Dump(r, it.A['tree'], n, {int(max_nodes)});
        it.I['nodes'] := n;
      end;
    end;
    """


def body_conflict(
    ident: str,
    kind: str,
    plugin: str,
    fields: Iterable[tuple[str, str]] | None = None,
    max_nodes: int = 400,
) -> str:
    """Full override chain for one record: master + overrides, winner marked.

    The Python side diffs the per-version field values (identical / modified /
    missing) so the console and MCP return the same report for the same
    snapshot. ``max_nodes`` bounds the winner tree dump for context.
    """
    paths = [path for _key, path in (fields or [])]
    field_spec = "|".join(paths)
    lookup = (
        f"XB_RecAny(f, {pliteral(ident)})"
        if kind == "formid"
        else f"XB_RecByEdidAny(f, {pliteral(ident)})"
    )
    return f"""
    f := XB_File({pliteral(plugin)});
    if Assigned(f) then begin
      r := {lookup};
      if Assigned(r) then begin
        XB_R.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
        XB_R.S['sig'] := Signature(r);
        try
          XB_R.S['edid'] := EditorID(r);
        except
          XB_R.S['edid'] := '';
        end;
        w := WinningOverride(MasterOrSelf(r));
        XB_R.S['winner_file'] := GetFileName(GetFile(w));
        XB_R.S['requested_file'] := {pliteral(plugin)};
        XB_R.S['master_file'] := GetFileName(GetFile(MasterOrSelf(r)));
        XB_R.I['override_count'] := OverrideCount(MasterOrSelf(r));
        arr := XB_R.A['versions'];
        if OverrideCount(MasterOrSelf(r)) = 0 then begin
          XB_AddVersion(MasterOrSelf(r), {pliteral(field_spec)}, arr, True);
        end else begin
          XB_AddVersion(MasterOrSelf(r), {pliteral(field_spec)}, arr, False);
          for i := 0 to OverrideCount(MasterOrSelf(r)) - 1 do begin
            XB_AddVersion(OverrideByIndex(MasterOrSelf(r), i), {pliteral(field_spec)}, arr, i = OverrideCount(MasterOrSelf(r)) - 1);
          end;
        end;
        XB_R.I['version_count'] := OverrideCount(MasterOrSelf(r)) + 1;
        XB_R.B['has_conflict'] := OverrideCount(MasterOrSelf(r)) > 0;
        n := 0;
        XB_Dump(w, XB_R.A['winner_tree'], n, {int(max_nodes)});
        XB_R.I['winner_nodes'] := n;
      end;
    end;
    """


def body_conflicts_scan(
    signature: str,
    plugin: str,
    limit: int = 100,
    fields: Iterable[tuple[str, str]] | None = None,
) -> str:
    """All records of ``signature`` that have at least one override."""
    paths = [path for _key, path in (fields or [])]
    field_spec = "|".join(paths)
    return f"""
    f := XB_File({pliteral(plugin)});
    if Assigned(f) then begin
      arr := XB_R.A['conflicts'];
      n := 0;
      g := GroupBySignature(f, {pliteral(signature)});
      if Assigned(g) then begin
        XB_WalkConflicts(g, {pliteral(signature)}, {pliteral(field_spec)}, arr, n, {int(limit)});
        XB_R.I['count'] := n;
      end else
        XB_Fail('no group ' + {pliteral(signature)} + ' in ' + {pliteral(plugin)});
    end;
    """


def body_load_order() -> str:
    """Effective load order as seen by the engine (FileCount order)."""
    return r"""
    arr := XB_R.A['load_order'];
    for i := 0 to FileCount - 1 do begin
      f := FileByIndex(i);
      it := arr.AddObject;
      it.S['name'] := GetFileName(f);
      it.I['load_order'] := GetLoadOrder(f);
      it.B['esm'] := GetIsESM(f);
      it.I['records'] := RecordCount(f);
      it.I['masters'] := MasterCount(f);
      for j := 0 to MasterCount(f) - 1 do
        it.A['master_list'].Add(GetFileName(MasterByIndex(f, j)));
    end;
    XB_R.I['file_count'] := FileCount;
    XB_R.S['data_path'] := DataPath;
    """


def body_patch_create(
    patch_name: str,
    out_path: str,
    lookup_file: str,
    lookup_kind: str,
    lookup_value: str,
    master_file: str,
    decisions: list[tuple[str, str]],
) -> str:
    """Create the patch plugin in an isolated session (Fase 4, step 2).

    Looks the record up exactly like the conflict script did (same helper, so
    the lookup that produced the proposal is the lookup that feeds the patch),
    copies the winning version as an override into a brand-new plugin, resolves
    the plugin's masters with xEdit itself, applies only the recorded
    decisions, and writes the result to ``out_path`` with ``FileWriteToStream``
    (the SaveAs.pas pattern; wbScriptAdapter registers it with three
    arguments -- ``0`` is ``rmNo``, writing the bytes without touching the
    modified flag, exactly SaveAs.pas with ``aReset=False``). The engine's own save prompt is never needed, so
    the caller can terminate the session without a modal dialog.
    """
    lookup = (
        f"XB_RecAny(f, {pliteral(lookup_value)})"
        if lookup_kind == "formid"
        else f"XB_RecByEdidAny(f, {pliteral(lookup_value)})"
    )
    sets = "\n".join(
        f"""      try
        SetElementEditValues(c, {pliteral(path)}, {pliteral(value)});
      except
        on E: Exception do
          XB_Fail('cannot set ' + {pliteral(path)} + ': ' + E.Message);
      end;"""
        for path, value in decisions
    )
    written = "\n".join(
        f"""      it := arr.AddObject;
      it.S['path'] := {pliteral(path)};
      try
        it.S['value'] := GetElementEditValues(c, {pliteral(path)});
      except
        it.S['value'] := '';
      end;"""
        for path, _value in decisions
    )
    return f"""
    f := XB_File({pliteral(lookup_file)});
    if Assigned(f) then begin
      r := {lookup};
      if Assigned(r) then begin
        t := MasterOrSelf(r);
        w := WinningOverride(t);
        u := AddNewFileName({pliteral(patch_name)});
        if Assigned(u) then begin
          AddMasterIfMissing(u, {pliteral(master_file)});
          sl := TStringList.Create;
          ReportRequiredMasters(w, sl, True, False);
          AddMasters(u, sl);
          sl.Free;
          SortMasters(u);
          c := wbCopyElementToFile(w, u, False, True);
          if Assigned(c) then begin
{sets}
            arr := XB_R.A['written'];
{written}
            SortMasters(u);
            arr := XB_R.A['patch_masters'];
            for i := 0 to MasterCount(u) - 1 do
              arr.Add(GetFileName(MasterByIndex(u, i)));
            XB_R.I['patch_record_count'] := RecordCount(u);
            XB_R.S['patch_name'] := {pliteral(patch_name)};
            XB_R.S['copy_source'] := GetFileName(GetFile(w));
            fs := TFileStream.Create({pliteral(out_path)}, fmCreate);
            try
              {{0 = rmNo: escribe los bytes sin tocar el flag modified.}}
              FileWriteToStream(u, fs, 0);
            finally
              fs.Free;
            end;
          end else
            XB_Fail('wbCopyElementToFile failed for ' + {pliteral(patch_name)});
        end else
          XB_Fail('AddNewFileName failed: ' + {pliteral(patch_name)});
      end;
    end;
    """


def body_patch_verify(
    patch_name: str,
    lookup_file: str,
    lookup_kind: str,
    lookup_value: str,
    master_file: str,
    prev_winner_file: str,
    decisions: list[tuple[str, str]],
    max_nodes: int = 5000,
) -> str:
    """Read the patch back in a second session (Fase 4, step 3).

    The session loads the same order with the patch last, confirms the patch's
    copy is the winning version, reads the decision fields back from it, and
    dumps the patch's record next to the original winner's version so Python
    can prove every untouched element kept its value. ``XB_Dump`` stops at
    ``max_nodes``; Python treats reaching the cap as "not verified".
    """
    lookup = (
        f"XB_RecAny(f, {pliteral(lookup_value)})"
        if lookup_kind == "formid"
        else f"XB_RecByEdidAny(f, {pliteral(lookup_value)})"
    )
    paths_spec = "|".join(path for path, _value in decisions)
    return f"""
    f := XB_File({pliteral(lookup_file)});
    if Assigned(f) then begin
      r := {lookup};
      if Assigned(r) then begin
        t := MasterOrSelf(r);
        u := XB_File({pliteral(patch_name)});
        if Assigned(u) then begin
          XB_R.I['patch_record_count'] := RecordCount(u);
          XB_R.B['has_base_master'] := HasMaster(u, {pliteral(master_file)});
          arr := XB_R.A['patch_masters'];
          for i := 0 to MasterCount(u) - 1 do begin
            it := arr.AddObject;
            it.S['name'] := GetFileName(MasterByIndex(u, i));
          end;
          w := WinningOverride(t);
          XB_R.S['winner_file'] := GetFileName(GetFile(w));
          XB_R.B['patch_wins'] := XB_Same(
            GetFileName(GetFile(w)), {pliteral(patch_name)});
          arr := XB_R.A['value_check'];
          it := arr.AddObject;
          XB_FillFields(w, {pliteral(paths_spec)}, it);
          el := XB_OverrideIn(XB_File({pliteral(prev_winner_file)}), t);
          if Assigned(el) then begin
            n := 0;
            XB_Dump(w, XB_R.A['patch_tree'], n, {int(max_nodes)});
            XB_R.I['patch_nodes'] := n;
            n := 0;
            XB_Dump(el, XB_R.A['orig_tree'], n, {int(max_nodes)});
            XB_R.I['orig_nodes'] := n;
            XB_R.S['orig_file'] := {pliteral(prev_winner_file)};
          end else
            XB_Fail('original winner version missing in ' +
              {pliteral(prev_winner_file)});
        end else
          XB_Fail('patch not loaded: ' + {pliteral(patch_name)});
      end;
    end;
    """
