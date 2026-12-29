"""Programa fijo para varios lotes de solo lectura en una carga de SSEEdit.

Las únicas rutas son las de la carpeta privada del trabajo. El programa no
evalúa expresiones, nombres de funciones ni fragmentos de código del cliente.
"""

from __future__ import annotations

from . import pascal

MAX_BATCHES = 128
IDLE_SECONDS = 120
POLL_MS = 100

_FIND = "r := XS_Find(req);"
_POS = "req.I['offset']"
_END = "req.I['end']"
_NODES = "req.I['max_nodes']"
_PLUGIN = "req.S['plugin']"
_REQUESTED = "req.S['requested']"
_FIELDS = "req.S['fields']"

_SCAN = r"""
    parentID := '';
    if req.S['parent_file'] <> '' then begin
      f := XB_File(req.S['parent_file']);
      if Assigned(f) then begin
        r := XB_RecAny(f,req.S['parent_id']);
        if Assigned(r) then
          parentID := IntToHex(GetLoadOrderFormID(r),8);
      end;
      if parentID = '' then Exit;
    end;
    winners := req.S['plugin'] = '';
    indexed := req.B['indexed'];
    sig := req.S['signature'];
    j := req.I['offset'];
    n := 0;
    XB_R.B['truncated'] := False;
    if op = 'conflicts' then
      arr := XB_R.A['conflicts']
    else
      arr := XB_R.A['records'];
    for i := 0 to FileCount - 1 do begin
      f := FileByIndex(i);
      if winners or XB_Same(GetFileName(f),req.S['plugin']) then begin
        if indexed then
          g := f
        else
          g := GroupBySignature(f,sig);
        if Assigned(g) then
          if op = 'conflicts' then
            XB_WalkConflicts(g,sig,req.S['fields'],indexed,winners,req.B['real_only'],arr,j,n,req.I['limit'])
          else
            XB_WalkGroup(g,sig,req.S['edid_contains'],req.S['name_contains'],req.S['fields'],
              parentID,req.O['where'],indexed,winners,arr,j,n,req.I['limit']);
      end;
    end;
    if winners then
      XB_R.S['scope'] := 'load_order'
    else
      XB_R.S['scope'] := req.S['plugin'];
    if indexed then
      XB_R.S['traversal'] := 'record_index'
    else
      XB_R.S['traversal'] := 'top_level_group';
    XB_R.I['count'] := n;
    XB_R.B['coverage_complete'] := XB_R.B['ok'] and not XB_R.B['truncated'];
"""

_PRELUDE = r"""
function XS_Find(req: TJsonObject): IInterface;
var
  f: IInterface;
begin
  Result := nil;
  if req.S['plugin'] = '' then begin
    Result := XB_Winner(req.S['kind'],req.S['ident']);
    Exit;
  end;
  f := XB_File(req.S['plugin']);
  if not Assigned(f) then Exit;
  if req.S['kind'] = 'formid' then
    Result := XB_RecAny(f,req.S['ident'])
  else
    Result := XB_RecByEdid(f,req.S['ident']);
  if Assigned(Result) and (req.S['version'] <> '') then begin
    f := XB_File(req.S['version']);
    if Assigned(f) then begin
      Result := XB_OverrideIn(f,Result);
      if not Assigned(Result) then XB_Fail(req.S['version'] + ' does not change this record');
    end else
      Result := nil;
  end;
end;

procedure XS_Read(req: TJsonObject);
var
  f, r, g, c, t, el, w, u: IInterface;
  i, j, n: Integer;
  arr: TJsonArray;
  it, pl: TJsonObject;
  sl: TStringList;
  s, v, parentID, sig, op: string;
  winners, indexed: Boolean;
begin
  op := req.S['op'];
"""


def prelude() -> str:
    selection = "(req.S['plugin'] = '') or XB_Same(GetFileName(f),req.S['plugin'])"
    candidates = pascal._candidates("req.S['ident']", selection, "(req.S['plugin'] <> '')")
    return (
        _PRELUDE
        + f"""
  if op = 'plugins' then begin
    {pascal.body_plugins()}
  end else if op = 'plugin_contents' then begin
    {pascal._contents(_PLUGIN)}
  end else if (op = 'resolve') and (req.S['kind'] = 'edid') then begin
    {candidates}
  end else if op = 'resolve' then begin
    r := XS_Find(req);
    if Assigned(r) then begin
      XB_Row(r,XB_R.O['resolved']);
      XB_R.B['ambiguous'] := False;
      XB_R.I['candidate_count'] := 1;
    end;
  end else if op = 'record' then begin
    {pascal._record(_FIND, _REQUESTED, _POS, _NODES)}
  end else if (op = 'schema') and (req.S['ident'] = '') then begin
    {pascal._definitions("req.S['signature']")}
  end else if (op = 'element') or (op = 'schema') then begin
    {pascal._element(_FIND, "req.S['path']", _POS, _END)}
  end else if op = 'conflict' then begin
    {pascal._conflict(_FIND, _REQUESTED, _FIELDS, _POS, _NODES)}
  end else if (op = 'query') or (op = 'scan') or (op = 'conflicts') then begin
    {_SCAN}
  end else if (op = 'references') and (req.S['direction'] = 'outgoing') then begin
    {pascal._references(_FIND, "outgoing", _POS, _END)}
  end else if op = 'references' then begin
    {pascal._references(_FIND, "incoming", _POS, _END)}
  end else
    XB_Fail('unsupported operation');
end;

procedure XS_Reply(const folder: string; seq: Integer; input: TJsonObject);
var
  root, packet, request: TJsonObject;
  i: Integer;
begin
  root := XB_R;
  packet := TJsonObject.Create;
  try
    packet.S['run_id'] := XB_RUN_ID;
    packet.I['sequence'] := seq;
    packet.S['nonce'] := input.S['nonce'];
    for i := 0 to FileCount - 1 do
      packet.A['loaded_order'].Add(GetFileName(FileByIndex(i)));
    if seq > 0 then begin
      if (input.I['sequence'] <> seq) or (input.A['requests'].Count > 32) then begin
        XB_Fail('invalid read batch');
        Exit;
      end;
      for i := 0 to input.A['requests'].Count - 1 do begin
        request := input.A['requests'].O[i];
        XB_Root := packet.A['results'].AddObject;
        XB_R.B['ok'] := True;
        XB_R.I['index'] := i;
        XB_R.S['op'] := request.S['op'];
        try
          XS_Read(request);
        except
          on E: Exception do XB_Fail('read error: ' + E.Message);
        end;
        XB_Root := root;
      end;
    end;
    packet.B['ok'] := True;
    packet.B['done'] := True;
    packet.SaveToFile(folder + 'out' + IntToStr(seq) + '.json', False);
  finally
    XB_Root := root;
    packet.Free;
  end;
end;

procedure XS_Loop(const folder: string);
var
  seq, idle: Integer;
  path: string;
  input: TJsonObject;
begin
  seq := 0;
  idle := 0;
  input := TJsonObject.Create;
  try
    XS_Reply(folder, seq, input);
  finally
    input.Free;
  end;
  while (seq < {MAX_BATCHES}) and (idle < {IDLE_SECONDS * 1000 // POLL_MS}) do begin
    if FileExists(folder + 'stop') then Exit;
    path := folder + 'in' + IntToStr(seq + 1) + '.json';
    if FileExists(path) then begin
      input := TJsonObject.Create;
      try
        input.LoadFromFile(path);
        Inc(seq);
        XS_Reply(folder,seq,input);
      finally
        input.Free;
      end;
      if not XB_R.B['ok'] then Exit;
      idle := 0;
    end else begin
      Sleep({POLL_MS});
      Inc(idle);
    end;
  end;
  XB_R.B['expired'] := True;
end;
"""
    )


def body(folder: str) -> str:
    return f"XS_Loop({pascal.pliteral(folder)});"
