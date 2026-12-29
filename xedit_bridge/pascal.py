"""Pascal task generation for the xEdit scripting engine.

Every task is a self-contained unit (``XBTask.pas``) that xEdit compiles with its
embedded JvInterpreter and runs head-less via ``-script:`` + ``-autoexit``.

Two hard rules learned from the interpreter:

* it has no string indexing (``s[i]``) and no ``Char`` arithmetic, so every
  character operation goes through ``Pos``/``Copy``;
* it reads the script file as ANSI (CP1252), so any non-ASCII byte written to
  the ``.pas`` is silently mangled. Every user string is therefore emitted as
  pure ASCII using ``#NNN`` char literals (see :func:`pliteral`).

Another one learned from the engine: ``GetElementEditValues`` returns ``''`` for a
path that does not exist, exactly like for an empty value. Every read therefore
reports missing paths separately (``absent``), so a typo is never shown as data.
"""

from __future__ import annotations

import re
from typing import Iterable

from . import filters

PRELUDE = (
    r"""
const
  XB_OUT = @OUT@;

  XB_RUN_ID = @RUNID@;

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
begin
  Result := LowerCase(s);
end;

function XB_Upper(const s: string): string;
begin
  Result := UpperCase(s);
end;

function XB_Same(const a, b: string): Boolean;
begin
  Result := SameText(a, b);
end;

{ Un FormID ligero (FE......) no entra en un Integer: siempre se opera en 64 bits. }
function XB_Hex(const s: string): Cardinal;
begin
  Result := StrToInt64('$' + XB_HexBody(s));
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

{ FormID en la numeracion propia de un archivo: posicion del master (o la cantidad
  de masters, para sus registros propios) seguida del numero local. RecordByFormID
  espera este valor y NO el FormID del orden de carga: con uno del orden de carga
  devuelve otro registro que tenga el mismo numero local. }
function XB_FileID(slot, lid: Cardinal): Cardinal;
begin
  Result := StrToInt64('$' + IntToHex(slot, 2) + IntToHex(lid, 6));
end;

{ Record DEFINED by aFile, from its file-local id (the 6 digits of plugin:000804).
  The record found is re-checked against the file and against its own FormID, so
  a record of another plugin can never be returned for aFile. }
function XB_ResolveLocal(aFile: IInterface; lid: Cardinal): IInterface;
var
  want: Cardinal;
  r: IInterface;
begin
  Result := nil;
  want := XB_FileID(MasterCount(aFile), lid);
  r := RecordByFormID(aFile, want, True);
  if Assigned(r) then
    if XB_Same(GetFileName(GetFile(r)), GetFileName(aFile)) and (FormID(r) = want) then
      Result := r;
end;

{ Registro inyectado: usa un numero de 'owner' pero lo define otro plugin. }
function XB_Injected(owner: IInterface; lid: Cardinal): IInterface;
var
  i, k: Integer;
  f, r: IInterface;
begin
  Result := nil;
  for i := 0 to FileCount - 1 do begin
    f := FileByIndex(i);
    for k := 0 to MasterCount(f) - 1 do
      if not Assigned(Result) then
        if XB_Same(GetFileName(MasterByIndex(f, k)), GetFileName(owner)) then begin
          r := RecordByFormID(f, XB_FileID(k, lid), True);
          if Assigned(r) then
            Result := MasterOrSelf(r);
        end;
  end;
end;

{ Record from its 8-digit load-order FormID, whichever plugin defines it. }
function XB_ByLoadID(const hex: string): IInterface;
var
  i: Integer;
  t: string;
  f: IInterface;
  fid, lid, own: Cardinal;
begin
  Result := nil;
  t := XB_HexBody(hex);
  fid := XB_Hex(t);
  if Copy(t, 1, 2) = 'FE' then
    lid := XB_Hex(Copy(t, 6, 3))
  else
    lid := XB_Hex(Copy(t, 3, 6));
  for i := 0 to FileCount - 1 do
    if not Assigned(Result) then begin
      f := FileByIndex(i);
      own := 0;
      try
        own := FileFormIDtoLoadOrderFormID(f, XB_FileID(MasterCount(f), lid));
      except
        own := 0;
      end;
      if own = fid then begin
        Result := XB_ResolveLocal(f, lid);
        if not Assigned(Result) then
          Result := XB_Injected(f, lid);
      end;
    end;
end;

function XB_Edid(e: IInterface): string;
begin
  Result := '';
  try
    Result := EditorID(e);
  except
    Result := '';
  end;
end;

{ El indice de xEdit puede devolver un solo registro cuando hay varios en
  un mismo archivo, o uno de sus masters. Comprobar las coincidencias propias.
  Para listas grandes conviene reutilizar el record_key que devuelve la consulta. }
function XB_EditorIn(f: IInterface; const edid: string; winners: Boolean): IInterface;
var
  i: Integer;
  c: IInterface;
begin
  Result := nil;
  c := RecordByEditorID(f, edid);
  if not Assigned(c) then Exit;
  if not XB_Same(GetFileName(GetFile(c)), GetFileName(f)) then Exit;
  for i := 0 to RecordCount(f) - 1 do begin
    c := RecordByIndex(f,i);
    if Assigned(c) then
      if XB_Same(XB_Edid(c), edid) then
        if (not winners) or IsWinningOverride(c) then begin
          if Assigned(Result) then begin
            XB_Fail('editor id ' + edid + ' is ambiguous in ' + GetFileName(f) +
              '. Use Plugin.esp:FormID');
            Result := nil;
            Exit;
          end;
          Result := c;
        end;
  end;
end;

function XB_ByEditorID(const edid: string): IInterface;
var
  i: Integer;
  r: IInterface;
begin
  Result := nil;
  for i := 0 to FileCount - 1 do begin
    r := XB_EditorIn(FileByIndex(i), edid, True);
    if Assigned(r) then begin
      if Assigned(Result) then begin
        XB_Fail('editor id ' + edid + ' is used by more than one record: ' +
          GetFileName(GetFile(Result)) + ' and ' + GetFileName(GetFile(r)) +
          '. Use Plugin.esp:FormID');
        Result := nil;
        Exit;
      end;
      Result := r;
    end;
  end;
  if not Assigned(Result) then
    XB_Fail('editor id not found among winning records: ' + edid);
end;

{ Winning version of a record named without a plugin. }
function XB_Winner(const kind, value: string): IInterface;
begin
  Result := nil;
  if kind = 'edid' then
    Result := XB_ByEditorID(value)
  else if Length(XB_HexBody(value)) <> 8 then
    XB_Fail('local FormID ' + value + ' needs its plugin: Plugin.esp:' + value)
  else begin
    Result := XB_ByLoadID(value);
    if not Assigned(Result) then
      XB_Fail('record not found: ' + value);
  end;
  if Assigned(Result) then
    Result := WinningOverride(Result);
end;

{ Resolve a FormID literal to a record for aFile.

    1-6 digits  file-local id: a record DEFINED by aFile (000804, 0x804, $804),
                or, read-only, one injected into aFile's range by another plugin
    8 digits    absolute load-order FormID (05000804, $FE000800); when the record
                lives in another plugin, aFile's override of it is returned
    7 digits    rejected (ambiguous)

  strict = True is for anything that writes or copies: the result is always a
  record owned by aFile, otherwise it fails. strict = False (read-only) may
  resolve a local id injected into the specified file; callers report that. }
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
    if (not Assigned(r)) and not strict then
      r := XB_Injected(aFile, fid);
    if not Assigned(r) then
      XB_Fail('record not found in ' + want + ': local id ' + hex)
    else
      Result := r;
    Exit;
  end;
  r := XB_ByLoadID(hex);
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
  XB_Fail('record ' + hex + ' belongs to ' + got + ', not ' + want +
    ' (no override there)');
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

function XB_RecByEdid(aFile: IInterface; const edid: string): IInterface;
begin
  Result := XB_EditorIn(aFile,edid,False);
  if not Assigned(Result) then
    XB_Fail('editor id not found in ' + GetFileName(aFile) + ': ' + edid);
end;

{ Una lista de entradas del mismo tipo: keywords, ingredientes, condiciones... }
function XB_IsList(e: IInterface): Boolean;
var
  t: Integer;
begin
  t := ElementType(e);
  Result := (t = etSubRecordArray) or (t = etArray) or (DefType(e) = dtArray);
end;

{ Datos de la vista de xEdit. IndexedPath(False) parte del registro.
  Para las listas se consultan las mismas plantillas que usa el menu Add. }
procedure XB_DescribeElement(el: IInterface; obj: TJsonObject);
var
  i, n: Integer;
  tpl: IInterface;
  names: TJsonArray;
begin
  obj.S['name'] := Name(el);
  obj.S['short_name'] := ShortName(el);
  obj.S['base_name'] := BaseName(el);
  obj.S['display_name'] := DisplayName(el);
  obj.S['engine_path'] := Path(el);
  obj.S['path_name'] := PathName(el);
  obj.S['full_path'] := FullPath(el);
  obj.S['indexed_path'] := IndexedPath(el, False);
  obj.S['element_type'] := ElementTypeAsText(el);
  obj.S['element_signature'] := Signature(el);
  obj.S['summary'] := GetSummary(el);
  if not XB_IsList(el) then Exit;
  n := AssignTemplateCount(el, HighInteger);
  if (n < 0) or (n > 256) then begin
    XB_Fail('unexpected list template count');
    Exit;
  end;
  names := obj.A['add_templates'];
  for i := 0 to n - 1 do begin
    tpl := AssignTemplateByIndex(el, HighInteger, i);
    if Assigned(tpl) then
      names.Add(Name(tpl))
    else
      XB_Fail('missing list template');
  end;
end;

{ Segmento de ruta que ElementByPath vuelve a resolver al mismo elemento. En una lista
  el nombre siempre daria la primera entrada, asi que se usa la posicion. }
function XB_Seg(parent, c: IInterface; i: Integer; isList: Boolean): string;
var
  s: string;
begin
  Result := '[' + IntToStr(i) + ']';
  if isList then
    Exit;
  s := '';
  try
    s := Name(c);
  except
    s := '';
  end;
  if (s <> '') and (Pos('\', s) = 0) and (Copy(s, 1, 1) <> '[') then
    if Equals(ElementByPath(parent, s), c) then
      Result := s;
end;

{ El propietario del FormID puede no coincidir con el primer archivo que
  define el registro (inyecciones). Nunca guardar la posicion FE del perfil. }
procedure XB_Identity(r: IInterface; obj: TJsonObject);
var
  root, owner: IInterface;
  hx, local: string;
  slot: Integer;
begin
  root := MasterOrSelf(r);
  owner := GetFile(root);
  slot := XB_Hex(Copy(IntToHex(FormID(root), 8), 1, 2));
  if slot < MasterCount(owner) then
    owner := MasterByIndex(owner, slot);
  hx := IntToHex(GetLoadOrderFormID(r), 8);
  if Copy(hx, 1, 2) = 'FE' then
    local := '000' + Copy(hx, 6, 3)
  else
    local := Copy(hx, 3, 6);
  obj.S['origin_file'] := GetFileName(owner);
  obj.S['local_id'] := local;
  obj.S['record_key'] := GetFileName(owner) + ':' + local;
  obj.S['winner_file'] := GetFileName(GetFile(WinningOverride(root)));
end;

{ 'p' is the path relative to the record: it can be used as is in 'fields' or edits. }
procedure XB_DumpPage(e: IInterface; const rel: string; arr: TJsonArray; var skip, count: Integer; maxn: Integer; showLinks: Boolean);
var
  i: Integer;
  it: TJsonObject;
  c, target: IInterface;
  v, seg: string;
  isList: Boolean;
begin
  if count >= maxn then begin
    XB_R.B['tree_truncated'] := True;
    Exit;
  end;
  isList := XB_IsList(e);
  if skip > 0 then
    Dec(skip)
  else begin
    it := arr.AddObject;
    it.S['p'] := rel;
    try
      it.S['n'] := Name(e);
    except
      it.S['n'] := '';
    end;
    try
      v := GetEditValue(e);
    except
      v := '';
      it.B['read_error'] := True;
      XB_Fail('could not read value at ' + rel);
    end;
    it.S['v'] := v;
    if (Pos('[', v) > 0) or (showLinks and (ElementCount(e) = 0)) then begin
      target := LinksTo(e);
      if Assigned(target) then begin
        if ElementType(target) = etMainRecord then begin
          it.B['reference'] := True;
          if showLinks then begin
            XB_Identity(target, it.O['links_to']);
            it.O['links_to'].S['sig'] := Signature(target);
          end;
        end else if showLinks then
          it.S['linked_path'] := FullPath(target);
      end;
    end;
    Inc(count);
    if isList then it.B['sorted'] := IsSorted(e);
  end;
  for i := 0 to ElementCount(e) - 1 do begin
    c := ElementByIndex(e, i);
    if Assigned(c) then begin
      seg := XB_Seg(e, c, i, isList);
      if rel <> '' then
        seg := rel + '\' + seg;
      XB_DumpPage(c, seg, arr, skip, count, maxn, showLinks);
      if count >= maxn then
        if XB_R.B['tree_truncated'] then Exit;
    end;
  end;
end;

procedure XB_Dump(e: IInterface; const rel: string; arr: TJsonArray; var count: Integer; maxn: Integer);
var
  skip: Integer;
begin
  skip := 0;
  XB_DumpPage(e, rel, arr, skip, count, maxn, False);
end;

procedure XB_DumpAll(e: IInterface; arr: TJsonArray; maxn: Integer);
var
  n: Integer;
begin
  n := 0;
  XB_Dump(e, '', arr, n, maxn);
end;

{ Conflict level of the whole record, as xEdit colours it. }
function XB_Level(e: IInterface): string;
var
  n: Integer;
begin
  Result := 'unknown';
  try
    n := ConflictAllForMainRecord(e);
    if n = caOnlyOne then Result := 'only_one';
    if n = caNoConflict then Result := 'identical';
    if n = caConflictBenign then Result := 'benign';
    if n = caOverride then Result := 'override';
    if n = caConflict then Result := 'conflict';
    if n = caConflictCritical then Result := 'critical';
  except
    Result := 'unknown';
  end;
end;

{ Fill obj with the values of 'fields' (|-separated element paths) read from e.
  Keys are the paths themselves, so the Python side can diff versions field by
  field. Paths that do not exist in this version are listed in obj.absent. }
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
        if obj.S[path] = '' then
          if not ElementExists(e, path) then
            obj.A['absent'].Add(path);
      except
        obj.S[path] := '';
        obj.A['read_errors'].Add(path);
        XB_Fail('could not read field ' + path);
      end;
    end;
  end;
end;

function XB_Matches(e: IInterface; const filter, nameFilter: string): Boolean;
begin
  Result := True;
  if filter <> '' then
    Result := Pos(filter, XB_Lower(XB_Edid(e))) > 0;
  if Result and (nameFilter <> '') then
    Result := Pos(nameFilter, XB_Lower(GetElementEditValues(e, 'FULL'))) > 0;
end;

{ A record can be nested under a CELL, WRLD or DIAL. An exterior
  block may repeat the world and subgroups may repeat the cell. }
function XB_InParent(r: IInterface; const wanted: string; dest: TJsonArray): Boolean;
var
  g, parent: IInterface;
  depth: Integer;
  hx, last: string;
  it: TJsonObject;
begin
  Result := wanted = '';
  depth := 0;
  last := '';
  g := GetContainer(r);
  while Assigned(g) do begin
    if Equals(g, GetFile(r)) then Exit;
    if depth >= 16 then begin
      XB_Fail('too many nested groups');
      Exit;
    end;
    if Signature(g) = 'GRUP' then begin
      parent := ChildrenOf(g);
      if Assigned(parent) then begin
        hx := IntToHex(GetLoadOrderFormID(parent), 8);
        if hx <> last then begin
          last := hx;
          if XB_Same(hx, wanted) then Result := True;
          if wanted = 'WRLD' then
            if Signature(parent) = 'WRLD' then Result := True;
          if Assigned(dest) then begin
            it := dest.AddObject;
            XB_Identity(parent, it);
            it.S['sig'] := Signature(parent);
            it.S['formid'] := hx;
          end;
        end;
      end;
    end;
    g := GetContainer(g);
    Inc(depth);
  end;
end;

{ Skyrim: Core/wbInterface.pas, wbPositionToGridCell. Trunc alone
  rounds toward zero for negative coordinates, except on the boundary. }
function XB_CellIndex(v: Double): Integer;
begin
  Result := Trunc(v / 4096.0);
  if v < Result * 4096.0 then Dec(Result);
end;

function XB_Coordinates(r: IInterface; obj: TJsonObject; var gx, gy: Integer): Boolean;
var
  sig, source: string;
  x, y: Double;
  position: TJsonArray;
begin
  Result := False;
  sig := Signature(r);
  if sig = 'CELL' then begin
    if not ElementExists(r,'XCLC\X') then Exit;
    if not ElementExists(r,'XCLC\Y') then Exit;
    gx := GetElementNativeValues(r,'XCLC\X');
    gy := GetElementNativeValues(r,'XCLC\Y');
    source := 'XCLC';
  end else begin
    if (sig <> 'REFR') and (sig <> 'ACHR') then Exit;
    if not ElementExists(r,'DATA\Position\X') then Exit;
    if not ElementExists(r,'DATA\Position\Y') then Exit;
    if not ElementExists(r,'DATA\Position\Z') then Exit;
    x := GetElementNativeValues(r,'DATA\Position\X');
    y := GetElementNativeValues(r,'DATA\Position\Y');
    if Assigned(obj) then begin
      position := obj.A['position'];
      position.Add(x);
      position.Add(y);
      position.Add(GetElementNativeValues(r,'DATA\Position\Z'));
    end;
    { An interior also has coordinates. Persistent references may be
      stored outside the cell that corresponds to their actual position. }
    if not XB_InParent(r, 'WRLD', nil) then Exit;
    if (x < -134217728.0) or (x >= 134217728.0) or
       (y < -134217728.0) or (y >= 134217728.0) then Exit;
    gx := XB_CellIndex(x);
    gy := XB_CellIndex(y);
    source := 'DATA\Position';
  end;
  Result := True;
  if Assigned(obj) then begin
    obj.O['grid'].I['x'] := gx;
    obj.O['grid'].I['y'] := gy;
    obj.S['grid_source'] := source;
  end;
end;

procedure XB_Row(r: IInterface; it: TJsonObject);
var
  gx, gy: Integer;
begin
  it.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
  XB_Identity(r, it);
  it.S['sig'] := Signature(r);
  it.S['edid'] := XB_Edid(r);
  it.S['file'] := GetFileName(GetFile(r));
  it.B['wins'] := IsWinningOverride(r);
  it.B['injected'] := IsInjected(r);
  if GetIsDeleted(r) then it.B['deleted'] := True;
  XB_InParent(r, '', it.A['parents']);
  XB_Coordinates(r, it, gx, gy);
end;

{ Propiedades del registro seleccionado. Consultar los maestros segun el
  motor es distinto a enumerar las dependencias de todo el archivo. }
procedure XB_RecordDetails(r: IInterface; obj: TJsonObject);
var
  base: IInterface;
  sl: TStringList;
  i: Integer;
  arr: TJsonArray;
begin
  XB_Row(r, obj);
  obj.I['form_version'] := GetFormVersion(r);
  obj.S['file_formid'] := IntToHex(FormID(r), 8);
  obj.S['fixed_formid'] := IntToHex(FixedFormID(r), 8);
  obj.S['vcs1'] := IntToHex(GetFormVCS1(r), 8);
  obj.S['vcs2'] := IntToHex(GetFormVCS2(r), 8);
  obj.B['is_master_record'] := IsMaster(r);
  obj.B['deleted'] := GetIsDeleted(r);
  obj.B['initially_disabled'] := GetIsInitiallyDisabled(r);
  obj.B['persistent'] := GetIsPersistent(r);
  obj.B['visible_when_distant'] := GetIsVisibleWhenDistant(r);
  if (Signature(r) = 'REFR') or (Signature(r) = 'ACHR') then begin
    base := BaseRecord(r);
    if Assigned(base) then XB_Row(base, obj.O['base_record']);
  end;
  sl := TStringList.Create;
  try
    ReportRequiredMasters(r, sl, False, True);
    arr := obj.A['required_masters'];
    for i := 0 to sl.Count - 1 do arr.Add(sl[i]);
  finally
    sl.Free;
  end;
end;

"""
    + filters.PRELUDE
    + r"""
{ For top-level groups use direct lookup. For nested signatures scan
  IwbFile.Records instead of assuming a group of the same name exists. }
procedure XB_WalkGroup(aGroup: IInterface; const sig, filter, nameFilter, fields, parentID: string;
  flt: TJsonObject; indexed, winners: Boolean; arr: TJsonArray; var skip, n: Integer; limit: Integer);
var
  i, total: Integer;
  r: IInterface;
  it: TJsonObject;
  s: string;
  take: Boolean;
begin
  if not Assigned(aGroup) then Exit;
  if indexed then
    total := RecordCount(aGroup)
  else
    total := ElementCount(aGroup);
  for i := 0 to total - 1 do begin
    if XB_R.B['truncated'] then Exit;
    if indexed then
      r := RecordByIndex(aGroup, i)
    else
      r := ElementByIndex(aGroup, i);
    s := '';
    if Assigned(r) then begin
      try
        s := Signature(r);
      except
        XB_Fail('could not read record signature');
        Exit;
      end;
    end;
    if (s = sig) or ((sig = '*') and (s <> '') and (s <> 'GRUP') and (s <> 'TES4')) then begin
      take := True;
      if winners then
        take := IsWinningOverride(r);
      if take and (parentID <> '') then
        take := XB_InParent(r, parentID, nil);
      if take then
        take := XB_Matches(r, filter, nameFilter);
      if take then take := XB_Filtered(r,flt);
      if take then begin
        if skip > 0 then
          Dec(skip)
        else if n >= limit then
          XB_R.B['truncated'] := True
        else begin
          it := arr.AddObject;
          XB_Row(r, it);
          XB_FillFields(r, fields, it);
          Inc(n);
        end;
      end;
    end else begin
      if s = 'GRUP' then
        XB_WalkGroup(r, sig, filter, nameFilter, fields, parentID, flt, False, winners, arr, skip, n, limit);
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
  XB_Identity(e, it);
  it.S['sig'] := Signature(e);
  it.S['edid'] := XB_Edid(e);
  it.I['load_order'] := GetLoadOrder(GetFile(e));
  it.B['is_winner'] := isWinner;
  it.B['is_master'] := XB_Same(GetFileName(GetFile(MasterOrSelf(e))), GetFileName(GetFile(e)));
  if GetIsDeleted(e) then
    it.B['deleted'] := True;
  XB_FillFields(e, fields, it);
end;

{ Walks a signature group and emits only records that have at least one
  override (OverrideCount > 0). With winners, each record is listed once, by its
  winning version. With realOnly, records whose versions do not actually clash
  (identical copies, benign changes or a single override) are left out. }
procedure XB_WalkConflicts(aGroup: IInterface; const sig, fields: string; indexed, winners, realOnly: Boolean;
  arr: TJsonArray; var skip, n: Integer; limit: Integer);
var
  i, total: Integer;
  r, m: IInterface;
  s, level: string;
  it: TJsonObject;
  take: Boolean;
begin
  if not Assigned(aGroup) then Exit;
  if indexed then
    total := RecordCount(aGroup)
  else
    total := ElementCount(aGroup);
  for i := 0 to total - 1 do begin
    if XB_R.B['truncated'] then Exit;
    if indexed then
      r := RecordByIndex(aGroup, i)
    else
      r := ElementByIndex(aGroup, i);
    s := '';
    if Assigned(r) then begin
      try
        s := Signature(r);
      except
        XB_Fail('could not read record signature');
        Exit;
      end;
    end;
    if (s = sig) or ((sig = '*') and (s <> '') and (s <> 'GRUP') and (s <> 'TES4')) then begin
      m := MasterOrSelf(r);
      take := OverrideCount(m) > 0;
      if take and winners then
        take := IsWinningOverride(r);
      if take then begin
        level := XB_Level(r);
        if realOnly then
          take := (level = 'conflict') or (level = 'critical');
      end;
      if take then begin
        if skip > 0 then
          Dec(skip)
        else if n >= limit then
          XB_R.B['truncated'] := True
        else begin
          it := arr.AddObject;
          XB_Row(r, it);
          it.S['master_file'] := GetFileName(GetFile(m));
          it.S['winner_file'] := GetFileName(GetFile(WinningOverride(m)));
          it.I['override_count'] := OverrideCount(m);
          it.I['load_order'] := GetLoadOrder(GetFile(r));
          it.S['level'] := level;
          it.B['identical_to_master'] := XB_Identical(r);
          XB_FillFields(r, fields, it);
          Inc(n);
        end;
      end;
    end else begin
      if s = 'GRUP' then
        XB_WalkConflicts(r, sig, fields, False, winners, realOnly, arr, skip, n, limit);
    end;
  end;
end;
"""
)

TEMPLATE = r"""unit XBTask;

@PRELUDE@

function Initialize: Integer;
var
  f, r, g, c, t, el, w, u: IInterface;
  i, j, n: Integer;
  arr, recs, eds: TJsonArray;
  it, pl, batch, flt: TJsonObject;
  parentID: string;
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
    ``#NNN`` char literal: the interpreter turns it into ``Chr(NNN)``, a UTF-16
    unit, so characters above U+FFFF need their surrogate pair.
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
            flush()
            units = [code]
            if code > 0xFFFF:
                units = [0xD800 + (code - 0x10000 >> 10), 0xDC00 + (code - 0x10000 & 0x3FF)]
            parts += [f"#{unit}" for unit in units]
    flush()
    if not parts:
        return "''"
    return " + ".join(parts)


def _indent(text: str, spaces: int = 4) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line for line in text.splitlines())


def render(body: str, out_path: str, run_id: str, extra: str = "") -> str:
    """La plantilla de lectura solo permite emitir el informe de esta sesión.

    ``extra`` agrega funciones constantes al preludio (ver ``authoring_pas``).
    """
    # La sustitución en una sola pasada evita interpretar texto del usuario como código.
    literales = {"@RUNID@": pliteral(run_id), "@OUT@": pliteral(out_path)}
    prelude = re.sub(r"@RUNID@|@OUT@", lambda m: literales[m.group()], PRELUDE)
    partes = {
        "@BODY@": _indent(body.strip(), 4),
        "@PRELUDE@": "\n\n".join([prelude.strip(), extra.strip()]).strip(),
    }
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
      it.B['light'] := GetIsESL(f);
      it.S['file_slot'] := GetLoadOrderFileID(f);
      it.B['light_slot'] := CanBeESL(f);
      it.I['records'] := RecordCount(f);
      it.I['masters'] := MasterCount(f);
      for j := 0 to MasterCount(f) - 1 do
        it.A['master_list'].Add(GetFileName(MasterByIndex(f, j)));
    end;
    """


def body_contents(plugin: str) -> str:
    """What a plugin has: header, masters and how many records of each type."""
    return _contents(pliteral(plugin))


def _contents(plugin: str) -> str:
    return f"""
    f := XB_File({plugin});
    if Assigned(f) then begin
      XB_R.S['name'] := GetFileName(f);
      XB_R.I['load_order'] := GetLoadOrder(f);
      XB_R.B['esm'] := GetIsESM(f);
      XB_R.B['light'] := GetIsESL(f);
      XB_R.S['file_slot'] := GetLoadOrderFileID(f);
      XB_R.B['light_slot'] := CanBeESL(f);
      XB_R.I['records'] := RecordCount(f);
      c := ElementByIndex(f, 0);
      XB_R.S['author'] := GetElementEditValues(c, 'CNAM - Author');
      XB_R.S['description'] := GetElementEditValues(c, 'SNAM - Description');
      arr := XB_R.A['master_list'];
      for i := 0 to MasterCount(f) - 1 do
        arr.Add(GetFileName(MasterByIndex(f, i)));
      pl := XB_R.O['type_counts'];
      for i := 0 to RecordCount(f) - 1 do begin
        s := Signature(RecordByIndex(f, i));
        if s <> '' then pl.I[s] := pl.I[s] + 1;
      end;
      arr := XB_R.A['groups'];
      for i := 1 to ElementCount(f) - 1 do begin
        g := ElementByIndex(f, i);
        n := GroupLabel(g);
        s := '';
        for j := 1 to 4 do begin
          s := s + Chr(n mod 256);
          n := n div 256;
        end;
        it := arr.AddObject;
        it.S['signature'] := s;
        it.I['records'] := pl.I[s];
      end;
    end;
    """


# Estas firmas tienen un grupo superior propio en TES5. Para las demás
# se usa el índice del archivo, incluidos REFR, INFO, CELL y NAVM.
_TOP = frozenset(
    "WEAP ARMO ARMA NPC_ CONT KYWD MISC LVLI LVLN LVSP COBJ GLOB BOOK SPEL AMMO ALCH INGR QUST PERK ENCH ACTI STAT FLST DIAL WRLD".split()
)


def _each_file(plugin: str | None, call: str, signature: str, indexed: bool) -> str:
    """Recorrer un plugin pedido o todo el orden de carga."""
    group = "f" if indexed else f"GroupBySignature(f, {pliteral(signature)})"
    naming = "record_index" if indexed else "top_level_group"
    visit = f"""
        g := {group};
        if Assigned(g) then
          {call};
    """
    if plugin is None:
        body = f"""
    for i := 0 to FileCount - 1 do
      if not XB_R.B['truncated'] then begin
        f := FileByIndex(i);
        {visit}
      end;
    XB_R.S['scope'] := 'load_order';
    """
    else:
        body = f"""
    f := XB_File({pliteral(plugin)});
    if Assigned(f) then begin
      XB_R.S['scope'] := {pliteral(plugin)};
      {visit}
    end;
    """
    return (
        body
        + f"""
    XB_R.S['traversal'] := '{naming}';
    XB_R.I['count'] := n;
    XB_R.B['coverage_complete'] := XB_R.B['ok'] and not XB_R.B['truncated'];
    """
    )


def body_query(
    signature: str,
    plugin: str | None,
    edid_contains: str | None = None,
    limit: int = 100,
    fields: Iterable[tuple[str, str]] | None = None,
    name_contains: str | None = None,
    offset: int = 0,
    indexed: bool = False,
    parent: tuple[str, str, str] | None = None,
    where: dict | None = None,
) -> str:
    indexed = indexed or signature not in _TOP
    find_parent = ""
    if parent:
        owner, kind, value = parent
        find_parent = (
            _find(kind, value, owner)
            + "\n    if Assigned(r) then parentID := IntToHex(GetLoadOrderFormID(r), 8) else parentID := 'missing';"
        )
    field_spec = "|".join(path for _key, path in (fields or []))
    call = (
        f"XB_WalkGroup(g, {pliteral(signature)}, {pliteral((edid_contains or '').lower())}, "
        f"{pliteral((name_contains or '').lower())}, {pliteral(field_spec)}, "
        f"parentID, flt, {indexed}, {plugin is None}, arr, j, n, {int(limit)})"
    )
    scan = f"""
    parentID := '';
    {find_parent}
    arr := XB_R.A['records'];
    j := {int(offset)};
    n := 0;
    XB_R.B['truncated'] := False;
    {_each_file(plugin, call, signature, indexed).strip()}
    """

    if not where:
        return "    flt := nil;\n" + scan
    return f"""
    flt := TJsonObject.Create;
    try
      {filters.initialize(where)}
      {scan}
    finally
      flt.Free;
    end;
    """


def body_record(
    ident: str,
    kind: str,
    plugin: str | None,
    max_nodes: int = 400,
    version: str | None = None,
    offset: int = 0,
) -> str:
    return _record(
        _find(kind, ident, plugin, version),
        pliteral(version or plugin or ""),
        str(int(offset)),
        str(int(max_nodes)),
    )


def _record(find: str, requested: str, offset: str, nodes: str) -> str:
    return f"""
    {find}
    if Assigned(r) then begin
      it := XB_R.A['record'].AddObject;
      XB_RecordDetails(r, it);
      s := {requested};
      it.S['requested_file'] := s;
      if (s <> '') and not XB_Same(GetFileName(GetFile(r)), s) then
        it.S['warning'] := 'record resolved in ' + GetFileName(GetFile(r)) + ', not in ' + s;
      it.S['winner_file'] := GetFileName(GetFile(WinningOverride(MasterOrSelf(r))));
      n := 0;
      j := {offset};
      XB_DumpPage(r, '', it.A['tree'], j, n, {nodes}, True);
      it.I['nodes'] := n;
      XB_R.I['count'] := n;
      XB_R.B['truncated'] := XB_R.B['tree_truncated'];
    end;
    """


def body_conflict(
    ident: str,
    kind: str,
    plugin: str | None,
    fields: Iterable[tuple[str, str]] | None = None,
    max_nodes: int = 400,
    version: str | None = None,
    offset: int = 0,
) -> str:
    """Full override chain for one record: master + overrides, winner marked.

    The Python side diffs the per-version field values (identical / modified /
    missing) so the console and MCP return the same report for the same
    snapshot. ``max_nodes`` bounds the winner tree dump for context.
    """
    paths = [path for _key, path in (fields or [])]
    field_spec = "|".join(paths)
    return _conflict(
        _find(kind, ident, plugin, version),
        pliteral(version or plugin or ""),
        pliteral(field_spec),
        str(int(offset)),
        str(int(max_nodes)),
    )


def _conflict(find: str, requested: str, fields: str, offset: str, nodes: str) -> str:
    return f"""
    {find}
    if Assigned(r) then begin
      XB_R.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
      XB_Identity(r, XB_R);
      XB_R.S['sig'] := Signature(r);
      try
        XB_R.S['edid'] := EditorID(r);
      except
        XB_R.S['edid'] := '';
      end;
      w := WinningOverride(MasterOrSelf(r));
      XB_R.S['winner_file'] := GetFileName(GetFile(w));
      XB_R.S['requested_file'] := {requested};
      XB_R.S['master_file'] := GetFileName(GetFile(MasterOrSelf(r)));
      XB_R.I['override_count'] := OverrideCount(MasterOrSelf(r));
      arr := XB_R.A['versions'];
      if OverrideCount(MasterOrSelf(r)) = 0 then begin
        XB_AddVersion(MasterOrSelf(r), {fields}, arr, True);
      end else begin
        XB_AddVersion(MasterOrSelf(r), {fields}, arr, False);
        for i := 0 to OverrideCount(MasterOrSelf(r)) - 1 do begin
          XB_AddVersion(OverrideByIndex(MasterOrSelf(r), i), {fields}, arr, i = OverrideCount(MasterOrSelf(r)) - 1);
        end;
      end;
      XB_R.I['version_count'] := OverrideCount(MasterOrSelf(r)) + 1;
      XB_R.B['has_conflict'] := OverrideCount(MasterOrSelf(r)) > 0;
      XB_R.S['level'] := XB_Level(w);
      n := 0;
      j := {offset};
      if j = 0 then
        XB_Dump(w, '', XB_R.A['winner_tree'], n, {nodes})
      else
        XB_DumpPage(w, '', XB_R.A['winner_tree'], j, n, {nodes}, False);
      XB_R.I['winner_nodes'] := n;
      XB_R.I['count'] := n;
      XB_R.B['truncated'] := XB_R.B['tree_truncated'];
    end;
    """


def body_conflicts_scan(
    signature: str,
    plugin: str | None,
    limit: int = 100,
    fields: Iterable[tuple[str, str]] | None = None,
    real_only: bool = False,
    offset: int = 0,
) -> str:
    """Records of ``signature`` that have at least one override.

    Without a plugin the whole load order is scanned and each record is listed
    once, by its winning version.
    """
    indexed = signature not in _TOP
    field_spec = "|".join(path for _key, path in (fields or []))
    call = (
        f"XB_WalkConflicts(g, {pliteral(signature)}, {pliteral(field_spec)}, "
        f"{indexed}, {plugin is None}, {bool(real_only)}, arr, j, n, {int(limit)})"
    )
    return f"""
    arr := XB_R.A['conflicts'];
    j := {int(offset)};
    n := 0;
    XB_R.B['truncated'] := False;
    {_each_file(plugin, call, signature, indexed).strip()}
    """


def _lookup(kind: str, ident: str) -> str:
    call = "XB_RecAny" if kind == "formid" else "XB_RecByEdid"
    return f"{call}(f, {pliteral(ident)})"


def _find(kind: str, ident: str, plugin: str | None, version: str | None = None) -> str:
    """Dejar en ``r`` el registro pedido: el del plugin indicado o la versión ganadora.

    ``version`` elige la copia de otro plugin: ``Skyrim.esm:012EB7`` tal como lo deja
    ``Armas.esp``.
    """
    if plugin is None:
        return f"r := XB_Winner({pliteral(kind)}, {pliteral(ident)});"
    code = f"""r := nil;
    f := XB_File({pliteral(plugin)});
    if Assigned(f) then
      r := {_lookup(kind, ident)};"""
    if version is None:
        return code
    return f"""{code}
    if Assigned(r) then begin
      f := XB_File({pliteral(version)});
      if Assigned(f) then begin
        r := XB_OverrideIn(f, r);
        if not Assigned(r) then
          XB_Fail({pliteral(version)} + ' does not change this record');
      end else
        r := nil;
    end;"""


def body_element(
    ident: str,
    kind: str,
    plugin: str | None,
    path: str,
    max_children: int = 200,
    version: str | None = None,
    offset: int = 0,
) -> str:
    """Describe one element: value, options it accepts, children and link target."""
    return _element(
        _find(kind, ident, plugin, version),
        pliteral(path),
        str(int(offset)),
        str(int(offset + max_children)),
    )


def _element(find: str, path: str, offset: str, end: str) -> str:
    return f"""
    {find}
    if Assigned(r) then begin
      XB_R.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
      XB_Identity(r, XB_R);
      XB_R.S['sig'] := Signature(r);
      XB_R.S['edid'] := XB_Edid(r);
      XB_R.S['file'] := GetFileName(GetFile(r));
      XB_R.S['winner_file'] := GetFileName(GetFile(WinningOverride(MasterOrSelf(r))));
      s := {path};
      XB_R.S['path'] := s;
      if s = '' then
        el := r
      else
        el := ElementByPath(r, s);
      XB_R.B['exists'] := Assigned(el);
      if Assigned(el) then begin
        XB_DescribeElement(el, XB_R);
        XB_R.S['value'] := GetEditValue(el);
        XB_R.S['type'] := DefTypeAsText(el);
        XB_R.B['is_list'] := XB_IsList(el);
        XB_R.B['sorted'] := IsSorted(el);
        XB_R.B['can_contain_formids'] := CanContainFormIDs(el);
        XB_R.B['editable_in_snapshot'] := IsEditable(el);
        sl := TStringList.Create;
        try
          sl.Text := EnumValues(el);
          for i := 0 to sl.Count - 1 do
            if sl[i] <> '' then XB_R.A['options'].Add(sl[i]);
          sl.Text := FlagValues(el);
          v := GetEditValue(el);
          for i := 0 to sl.Count - 1 do begin
            XB_R.A['flags'].Add(sl[i]);
            if Copy(v, i + 1, 1) = '1' then XB_R.A['flags_on'].Add(sl[i]);
          end;
        finally
          sl.Free;
        end;
        t := LinksTo(el);
        if Assigned(t) then begin
          if ElementType(t) = etMainRecord then begin
            it := XB_R.O['links_to'];
            it.S['formid'] := IntToHex(GetLoadOrderFormID(t), 8);
            XB_Identity(t, it);
            it.S['sig'] := Signature(t);
            it.S['edid'] := XB_Edid(t);
            it.S['file'] := GetFileName(GetFile(MasterOrSelf(t)));
          end else
            XB_R.S['linked_path'] := FullPath(t);
        end;
        XB_R.I['child_count'] := ElementCount(el);
        arr := XB_R.A['children'];
        XB_R.B['truncated'] := ElementCount(el) > {end};
        for i := {offset} to ElementCount(el) - 1 do
          if i < {end} then begin
            c := ElementByIndex(el, i);
            it := arr.AddObject;
            it.S['p'] := XB_Seg(el, c, i, XB_IsList(el));
            if s <> '' then it.S['p'] := s + '\\' + it.S['p'];
            it.S['v'] := GetEditValue(c);
            it.I['children'] := ElementCount(c);
            it.S['type'] := DefTypeAsText(c);
            it.B['is_list'] := XB_IsList(c);
          end;
        XB_R.I['count'] := arr.Count;
      end;
    end;
    """


def body_references(
    ident: str,
    kind: str,
    plugin: str | None,
    limit: int = 100,
    version: str | None = None,
    offset: int = 0,
    direction: str = "incoming",
) -> str:
    """ReferencedBy applies to the whole identity. References uses the chosen version."""
    if direction not in ("incoming", "outgoing"):
        raise ValueError("direction must be incoming or outgoing")
    return _references(
        _find(kind, ident, plugin, version), direction, str(int(offset)), str(int(offset + limit))
    )


def _references(find: str, direction: str, offset: str, end: str) -> str:
    incoming = direction == "incoming"
    fetch = "ReferencedByIndex" if incoming else "ReferencesByIndex"
    build = (
        """
      r := MasterOrSelf(r);
      for i := 0 to FileCount - 1 do begin
        g := FileByIndex(i);
        if XB_Same(GetFileName(g), s) then
          BuildRef(g)
        else if HasMaster(g, s) then
          BuildRef(g);
      end;
      n := ReferencedByCount(r);
    """
        if incoming
        else """
      BuildRef(GetFile(r));
      n := ReferencesCount(r);
    """
    )
    return f"""
    {find}
    if Assigned(r) then begin
      XB_Row(r,XB_R);
      s := GetFileName(GetFile(MasterOrSelf(r)));
      XB_R.S['master_file'] := s;
      XB_R.S['direction'] := {pliteral(direction)};
      {build}
      XB_R.I['count'] := n;
      XB_R.I['total'] := n;
      XB_R.B['truncated'] := n > {end};
      arr := XB_R.A['references'];
      if n > {end} then n := {end};
      for i := {offset} to n - 1 do begin
        c := {fetch}(r, i);
        it := arr.AddObject;
        it.I['index'] := i;
        if Assigned(c) then
          XB_Row(c,it)
        else
          it.B['unresolved'] := True;
      end;
      XB_R.I['page_count'] := arr.Count;
    end;
    """


def body_resolve(ident: str, kind: str, plugin: str | None, version: str | None = None) -> str:
    """Enumerate distinct matching winners, even within one file, for an EditorID."""
    if kind != "edid":
        return f"""
        {_find(kind, ident, plugin, version)}
        if Assigned(r) then begin
          XB_Row(r,XB_R.O['resolved']);
          XB_R.B['ambiguous'] := False;
          XB_R.I['candidate_count'] := 1;
        end;
        """
    selection = f"XB_Same(GetFileName(f),{pliteral(plugin)})" if plugin else "True"
    return _candidates(pliteral(ident), selection, str(plugin is not None))


def _candidates(ident: str, selection: str, pinned: str) -> str:
    return f"""
    arr := XB_R.A['candidates'];
    n := 0;
    r := nil;
    for i := 0 to FileCount - 1 do begin
      f := FileByIndex(i);
      if {selection} then
        for j := 0 to RecordCount(f) - 1 do begin
          c := RecordByIndex(f, j);
          if Assigned(c) then
            if XB_Same(XB_Edid(c), {ident}) then
              if {pinned} or IsWinningOverride(c) then begin
                Inc(n);
                r := c;
                if n <= 100 then XB_Row(c,arr.AddObject);
              end;
        end;
    end;
    XB_R.B['ambiguous'] := n > 1;
    XB_R.B['candidates_truncated'] := n > 100;
    XB_R.I['candidate_count'] := n;
    if n = 1 then
      XB_Row(r,XB_R.O['resolved'])
    else if n = 0 then
      XB_Fail('EditorID not found in requested scope');
    """


def body_definitions(signature: str = "") -> str:
    return _definitions(pliteral(signature))


def _definitions(signature: str) -> str:
    return f"""
    sl := TStringList.Create;
    try
      GetRecordDefNames(sl);
      arr := XB_R.A['definitions'];
      for i := 0 to sl.Count - 1 do begin
        s := Copy(sl[i], 1, 4);
        if ({signature} = '') or XB_Same(s,{signature}) then begin
          it := arr.AddObject;
          it.S['signature'] := s;
          it.S['name'] := Copy(sl[i], 8, Length(sl[i]));
        end;
      end;
      if arr.Count = 0 then XB_Fail('no record definition found');
    finally
      sl.Free;
    end;
    """


ORDER_PROBE = """
    for i := 0 to FileCount - 1 do
      XB_R.A['observed_order'].Add(GetFileName(FileByIndex(i)));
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
      it.B['light'] := GetIsESL(f);
      it.S['file_slot'] := GetLoadOrderFileID(f);
      it.B['light_slot'] := CanBeESL(f);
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
    lookup = _lookup(lookup_kind, lookup_value)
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
          AddMasterIfMissing(u, wbGameMasterEsm);
          AddMasterIfMissing(u, {pliteral(master_file)});
          {{ Recorre todos los campos: un registro puede usar keywords, efectos o
            texturas de plugins distintos de su master. }}
          AddRequiredElementMasters(w, u, False, True);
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
    lookup = _lookup(lookup_kind, lookup_value)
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
            XB_Dump(w, '', XB_R.A['patch_tree'], n, {int(max_nodes)});
            XB_R.I['patch_nodes'] := n;
            n := 0;
            XB_Dump(el, '', XB_R.A['orig_tree'], n, {int(max_nodes)});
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


def body_batch(tasks: list[tuple[str, str]]) -> str:
    """Cada subconsulta usa un objeto propio. Solo se insertan plantillas ya compiladas."""
    parts = [
        """
    batch := XB_R;
    for i := 0 to FileCount - 1 do
      batch.A['loaded_order'].Add(GetFileName(FileByIndex(i)));
    """
    ]
    for index, (op, body) in enumerate(tasks):
        parts.append(f"""
    XB_Root := batch.A['results'].AddObject;
    XB_R.B['ok'] := True;
    XB_R.I['index'] := {index};
    XB_R.S['op'] := {pliteral(op)};
    try
      {body}
    except
      on E: Exception do XB_Fail('read error: ' + E.Message);
    end;
    XB_Root := batch;
    """)
    return "\n".join(parts)


def body_active(name: str) -> str:
    """Enumerar las identidades efectivas de una publicación ya activada."""
    return f"""
    f := XB_File({pliteral(name)});
    if Assigned(f) then begin
      for i := 0 to FileCount - 1 do
        XB_R.A['loaded_order'].Add(GetFileName(FileByIndex(i)));
      XB_R.B['light'] := GetIsESL(f);
      arr := XB_R.A['records'];
      if RecordCount(f) > 2000 then XB_Fail('unexpected patch size')
      else
        for i := 0 to RecordCount(f) - 1 do
          XB_Row(RecordByIndex(f, i), arr.AddObject);
    end;
    """
