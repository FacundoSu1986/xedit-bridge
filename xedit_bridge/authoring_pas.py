"""Programa Pascal que crea un parche a partir de un plan JSON.

El programa es fijo: los datos de la IA nunca se convierten en código. Python valida el
plan, lo guarda en la carpeta de la sesión y el motor lo lee con ``TJsonObject``. Así
tampoco hay problemas de comillas, acentos ni caracteres fuera de CP1252 en el script.
"""

from __future__ import annotations

from .pascal import pliteral

PRELUDE = r"""
var
  XA_U: IInterface;
  XA_Keys: TJsonObject;
  XA_Ctx: string;


procedure XA_Fail(const msg: string);
begin
  XB_Fail(XA_Ctx + msg);
end;

{ Version que el parche tiene de un registro, a partir del FormID de carga. }
function XA_Own(const hex: string): IInterface;
var
  r: IInterface;
begin
  Result := nil;
  r := XB_ByLoadID(hex);
  if Assigned(r) then
    Result := XB_OverrideIn(XA_U, r);
end;

{ Version ganadora sin contar el parche que se esta creando. }
function XA_Winner(r: IInterface): IInterface;
var
  m, o: IInterface;
  i: Integer;
begin
  m := MasterOrSelf(r);
  Result := m;
  for i := 0 to OverrideCount(m) - 1 do begin
    o := OverrideByIndex(m, i);
    if not XB_Same(GetFileName(GetFile(o)), GetFileName(XA_U)) then
      Result := o;
  end;
end;

{ Registro al que apunta el plan: uno creado en este parche o uno existente. }
function XA_Find(o: TJsonObject): IInterface;
var
  f: IInterface;
  k: string;
begin
  Result := nil;
  if o.Contains('key') then begin
    k := o.S['key'];
    if not XA_Keys.Contains(k) then
      XA_Fail('unknown record key: @' + k)
    else begin
      Result := XA_Own(XA_Keys.S[k]);
      if not Assigned(Result) then
        XA_Fail('record not available: @' + k);
    end;
    Exit;
  end;
  if o.S['file'] = '' then begin
    if o.S['kind'] = 'formid' then
      Result := XB_ByLoadID(o.S['value'])
    else
      Result := XB_ByEditorID(o.S['value']);
    if (o.S['kind'] = 'formid') and not Assigned(Result) then
      XA_Fail('record not found: ' + o.S['value']);
    Exit;
  end;
  f := FileByName(o.S['file']);
  if not Assigned(f) then begin
    XA_Fail('plugin not loaded: ' + o.S['file']);
    Exit;
  end;
  if o.S['kind'] = 'formid' then
    Result := XB_RecAny(f, o.S['value'])
  else
    Result := XB_RecByEdid(f, o.S['value']);
  { Con 8 digitos el numero es del orden de carga: si no corresponde al plugin
    nombrado, el registro encontrado es otro. }
  if Assigned(Result) and (Length(XB_HexBody(o.S['value'])) = 8) and (o.S['kind'] = 'formid') then
    if not Assigned(XB_OverrideIn(f, Result)) then begin
      XA_Fail(o.S['value'] + ' is not a record of ' + o.S['file'] + '; use the 6 digits of its local FormID');
      Result := nil;
    end;
end;

{ Nombres de los hijos de un elemento, para que un error de ruta se pueda corregir. }
function XA_Names(e: IInterface): string;
var
  i, n: Integer;
  s: string;
begin
  s := '';
  n := ElementCount(e);
  if n > 40 then
    n := 40;
  for i := 0 to n - 1 do begin
    if i > 0 then
      s := s + ' | ';
    s := s + XB_Seg(e, ElementByIndex(e, i), i, XB_IsList(e));
  end;
  if n = 0 then
    s := '(none)';
  Result := s;
end;

function XA_Child(cur: IInterface; const seg: string; mk: Boolean): IInterface;
var
  t: IInterface;
begin
  Result := ElementByPath(cur, seg);
  if (not Assigned(Result)) and mk and (Copy(seg, 1, 1) <> '[') then begin
    t := Add(cur, seg, True);
    if (not Assigned(t)) and (Copy(seg, 5, 3) = ' - ') then begin
      t := Add(cur, Copy(seg, 1, 4), True);
      if not Assigned(t) then
        t := Add(cur, Copy(seg, 8, Length(seg)), True);
    end;
    Result := ElementByPath(cur, seg);
    if not Assigned(Result) then
      Result := t;
  end;
end;

{ Recorre la ruta segmento a segmento. Con mk crea los elementos opcionales ausentes. }
function XA_Resolve(root: IInterface; segs: TJsonArray; mk: Boolean): IInterface;
var
  i: Integer;
  cur, nx: IInterface;
begin
  Result := nil;
  cur := root;
  for i := 0 to segs.Count - 1 do begin
    if Assigned(cur) then begin
      nx := XA_Child(cur, segs.S[i], mk);
      if not Assigned(nx) then
        XA_Fail('element not found: "' + segs.S[i] + '". Available here: ' + XA_Names(cur));
      cur := nx;
    end;
  end;
  Result := cur;
end;

procedure XA_NeedMaster(e: IInterface);
var
  n: string;
begin
  n := GetFileName(GetFile(MasterOrSelf(e)));
  if not XB_Same(n, GetFileName(XA_U)) then
    if not HasMaster(XA_U, n) then
      AddMasterIfMissing(XA_U, n);
end;

{ Asigna una referencia y comprueba que el campo la acepto. }
procedure XA_SetRef(el: IInterface; ref: TJsonObject; rep: TJsonObject);
var
  t, l: IInterface;
  s: string;
begin
  if ref.B['null'] then begin
    if (not CanContainFormIDs(el)) or (ElementCount(el) > 0) then begin
      XA_Fail('null is only valid for a record reference');
      Exit;
    end;
    SetEditValue(el, '00000000');
    if Assigned(LinksTo(el)) or (GetNativeValue(el) <> 0) or (Check(el) <> '') then
      XA_Fail('this field does not accept a null reference');
    rep.S['after'] := GetEditValue(el);
    Exit;
  end;
  t := XA_Find(ref);
  if Assigned(t) then begin
    XA_NeedMaster(t);
    SetEditValue(el, IntToHex(GetLoadOrderFormID(t), 8));
    rep.S['after'] := GetEditValue(el);
    l := LinksTo(el);
    if not Assigned(l) then
      XA_Fail('this field does not hold a record reference')
    else begin
      if GetLoadOrderFormID(l) <> GetLoadOrderFormID(t) then
        XA_Fail('the engine stored a different reference: ' + GetEditValue(el));
      s := Check(el);
      if s <> '' then
        XA_Fail('reference not valid for this field: ' + s);
    end;
  end;
end;

{ Posicion (desde 0) de una linea en una lista separada por CRLF, o -1. }
function XA_LineIndex(const lines, want: string): Integer;
var
  sl: TStringList;
  i: Integer;
begin
  Result := -1;
  sl := TStringList.Create;
  sl.Text := lines;
  for i := sl.Count - 1 downto 0 do
    if XB_Same(Trim(sl[i]), Trim(want)) then
      Result := i;
  sl.Free;
end;

function XA_OneLine(const lines: string): string;
var
  sl: TStringList;
  i: Integer;
  s: string;
begin
  s := '';
  sl := TStringList.Create;
  sl.Text := lines;
  for i := 0 to sl.Count - 1 do
    if Trim(sl[i]) <> '' then begin
      if s <> '' then
        s := s + ' | ';
      s := s + Trim(sl[i]);
    end;
  sl.Free;
  Result := s;
end;

function XA_IsNumber(const s: string): Boolean;
var
  i: Integer;
begin
  Result := Length(s) > 0;
  for i := 1 to Length(s) do
    if Pos(Copy(s, i, 1), '0123456789') = 0 then
      Result := False;
end;

procedure XA_SetValue(el: IInterface; const v: string; rep: TJsonObject);
var
  opts, s: string;
begin
  if FlagValues(el) <> '' then begin
    XA_Fail('this field is a set of flags, use action "flags". Names: ' + XA_OneLine(FlagValues(el)));
    Exit;
  end;
  opts := EnumValues(el);
  rep.S['type'] := DefTypeAsText(el);
  if opts <> '' then
    if (XA_LineIndex(opts, v) < 0) and not XA_IsNumber(v) then begin
      XA_Fail('invalid option "' + v + '". Options: ' + XA_OneLine(opts));
      Exit;
    end;
  if (opts = '') and (ElementCount(el) > 0) then begin
    XA_Fail('this element is a group, set one of: ' + XA_Names(el));
    Exit;
  end;
  SetEditValue(el, v);
  if opts <> '' then begin
    rep.B['enum'] := True;
    if XA_IsNumber(v) then begin
      rep.S['native'] := IntToStr(GetNativeValue(el));
      if XA_LineIndex(opts, GetEditValue(el)) < 0 then
        XA_Fail('numeric enum value is not a valid option');
    end;
  end;
  rep.S['after'] := GetEditValue(el);
  s := Check(el);
  if s <> '' then
    XA_Fail('value not valid for this field: ' + s);
end;

{ Las opciones se guardan como texto de 0 y 1: el primer caracter es el primer bit. }
procedure XA_SetFlags(el: IInterface; ed, rep: TJsonObject);
var
  names, bits, mark, want: string;
  arr: TJsonArray;
  i, k, p: Integer;
begin
  names := FlagValues(el);
  if names = '' then begin
    XA_Fail('this element has no flags');
    Exit;
  end;
  bits := GetEditValue(el);
  for k := 0 to 1 do begin
    if k = 0 then begin
      arr := ed.A['off'];
      mark := '0';
    end else begin
      arr := ed.A['on'];
      mark := '1';
    end;
    for i := 0 to arr.Count - 1 do begin
      want := arr.S[i];
      p := XA_LineIndex(names, want);
      if p < 0 then
        XA_Fail('unknown flag "' + want + '". Names: ' + XA_OneLine(names))
      else begin
        while Length(bits) < p + 1 do
          bits := bits + '0';
        bits := Copy(bits, 1, p) + mark + Copy(bits, p + 2, Length(bits));
      end;
    end;
  end;
  SetEditValue(el, bits);
  want := GetEditValue(el);
  rep.S['after'] := want;
  for i := 1 to Length(bits) do
    if (Copy(bits, i, 1) = '1') <> (Copy(want, i, 1) = '1') then
      XA_Fail('the engine did not keep the flag at position ' + IntToStr(i));
end;

{ True si el elemento o alguno de sus hijos apunta al registro. }
function XA_Points(e: IInterface; fid: Cardinal; depth: Integer): Boolean;
var
  i: Integer;
  l: IInterface;
begin
  Result := False;
  l := LinksTo(e);
  if Assigned(l) then
    if GetLoadOrderFormID(l) = fid then begin
      Result := True;
      Exit;
    end;
  if depth > 0 then
    for i := 0 to ElementCount(e) - 1 do
      if not Result then
        Result := XA_Points(ElementByIndex(e, i), fid, depth - 1);
end;

procedure XA_Set(el: IInterface; ed, rep: TJsonObject);
begin
  rep.S['path'] := ed.S['path'];
  if ed.B['text_only'] then
    if (DefTypeAsText(el) <> 'dtString') and (DefTypeAsText(el) <> 'dtLString') and
       (DefTypeAsText(el) <> 'dtLenString') then begin
      XA_Fail('translation only accepts a text field');
      Exit;
    end;
  if ed.Contains('ref') then
    XA_SetRef(el, ed.O['ref'], rep)
  else
    XA_SetValue(el, ed.S['value'], rep);
end;

{ Comparar valores ya resueltos por el motor, incluidos nivel, item y cantidad.
  Variantes del mismo item con distinto nivel no son duplicados. }
function XA_SameEntry(left, right: IInterface; depth: Integer): Boolean;
var
  i, n: Integer;
begin
  Result := False;
  if depth > 32 then Exit;
  n := ElementCount(left);
  if n <> ElementCount(right) then Exit;
  if DefTypeAsText(left) <> DefTypeAsText(right) then Exit;
  if n = 0 then begin
    Result := GetEditValue(left) = GetEditValue(right);
    Exit;
  end;
  for i := 0 to n - 1 do begin
    if XB_Seg(left, ElementByIndex(left, i), i, XB_IsList(left)) <>
        XB_Seg(right, ElementByIndex(right, i), i, XB_IsList(right)) then Exit;
    if not XA_SameEntry(ElementByIndex(left, i), ElementByIndex(right, i), depth + 1) then Exit;
  end;
  Result := True;
end;

{ Identificadores escritos de distinta forma pueden ser el mismo ingrediente. }
procedure XA_CombineCounts(arr, entry: IInterface; rep: TJsonObject);
var
  other, wanted, linked, count: IInterface;
  i, n, added, old: Integer;
begin
  wanted := LinksTo(ElementByPath(entry, 'CNTO\Item'));
  if not Assigned(wanted) then begin
    XA_Fail('recipe ingredient not found');
    Exit;
  end;
  added := GetNativeValue(ElementByPath(entry, 'CNTO\Count'));
  n := ElementCount(arr);
  for i := 0 to n - 1 do begin
    other := ElementByIndex(arr, i);
    if not Equals(other,entry) then begin
      linked := LinksTo(ElementByPath(other, 'CNTO\Item'));
      if Assigned(linked) then
        if GetLoadOrderFormID(linked) = GetLoadOrderFormID(wanted) then begin
          if ElementExists(other, 'COED') then begin
            XA_Fail('cannot combine a recipe ingredient with extra ownership data');
            Exit;
          end;
          count := ElementByPath(other, 'CNTO\Count');
          old := GetNativeValue(count);
          if (old <= 0) or (added <= 0) or (old > HighInteger - added) then begin
            XA_Fail('ingredient quantity outside positive int32 range');
            Exit;
          end;
          RemoveElement(arr, entry);
          SetEditValue(count,IntToStr(old + added));
          if (ElementCount(arr) <> n - 1) or (GetNativeValue(count) <> old + added) then
            XA_Fail('engine did not preserve the combined quantity');
          rep.S['note'] := 'combined ingredient count ' + IntToStr(old + added);
          Exit;
        end;
    end;
  end;
end;

procedure XA_AddEntry(rec: IInterface; ed, rep: TJsonObject);
var
  arr, en, t, el, tpl: IInterface;
  existed: Boolean;
  i, n, templateCount: Integer;
  fs: TJsonArray;
  sub: TJsonObject;
begin
  existed := ElementExists(rec, ed.S['path']);
  arr := XA_Resolve(rec, ed.A['segs'], True);
  if not Assigned(arr) then
    Exit;
  n := ElementCount(arr);
  if not XB_IsList(arr) then begin
    XA_Fail('add requires a list');
    Exit;
  end;
  tpl := nil;
  templateCount := AssignTemplateCount(arr, HighInteger);
  if (templateCount < 0) or (templateCount > 256) then begin
    XA_Fail('unexpected list template count');
    Exit;
  end;
  if ed.Contains('template') then begin
    if not existed then begin
      XA_Fail('template selection requires an existing list');
      Exit;
    end;
    for i := 0 to templateCount - 1 do begin
      t := AssignTemplateByIndex(arr, HighInteger, i);
      if not Assigned(t) then begin
        XA_Fail('missing list template');
        Exit;
      end;
      if Name(t) = ed.S['template'] then begin
        if Assigned(tpl) then begin
          XA_Fail('ambiguous list template');
          Exit;
        end;
        tpl := t;
      end;
    end;
    if not Assigned(tpl) then begin
      XA_Fail('unknown list template');
      Exit;
    end;
    rep.S['template'] := Name(tpl);
  end else if templateCount > 1 then begin
    XA_Fail('select a template from add_templates');
    Exit;
  end;
  if existed and ed.B['unique'] and ed.Contains('ref') then begin
    t := XA_Find(ed.O['ref']);
    if not Assigned(t) then
      Exit;
    for i := 0 to n - 1 do
      if XA_Points(ElementByIndex(arr, i), GetLoadOrderFormID(t), 0) then begin
        rep.S['note'] := 'already present';
        rep.S['after'] := GetEditValue(ElementByIndex(arr, i));
      end;
    if rep.S['note'] <> '' then
      Exit;
  end;
  { Una lista recien creada ya trae su primera entrada vacia. }
  if (not existed) and (n > 0) then
    en := ElementByIndex(arr, n - 1)
  else begin
    en := ElementAssign(arr, HighInteger, tpl, False);
    if (not Assigned(en)) or (ElementCount(arr) <> n + 1) then begin
      XA_Fail('this element is not a list that accepts new entries');
      Exit;
    end;
  end;
  if ed.Contains('fields') then begin
    fs := ed.A['fields'];
    for i := 0 to fs.Count - 1 do begin
      sub := fs.O[i];
      el := XA_Resolve(en, sub.A['segs'], True);
      if Assigned(el) then
        XA_Set(el, sub, rep.A['fields'].AddObject);
    end;
  end else
    XA_Set(en, ed, rep);
  if existed and ed.B['combine_counts'] then begin
    if XB_R.B['ok'] then XA_CombineCounts(arr, en, rep);
    Exit;
  end;
  if existed and ed.B['unique'] then
    for i := 0 to ElementCount(arr) - 1 do begin
      el := ElementByIndex(arr, i);
      if not Equals(el, en) then
        if XA_SameEntry(el, en, 0) then begin
          RemoveElement(arr,en);
          if ElementCount(arr) <> n then XA_Fail('could not discard duplicate list entry');
          rep.S['note'] := 'already present';
          Exit;
        end;
    end;
end;

{ Indices de base cero en el estado que dejan las ediciones anteriores. }
procedure XA_ByIndex(rec: IInterface; ed, rep: TJsonObject);
var
  arr, entry: IInterface;
  pos, dest, n: Integer;
begin
  arr := XA_Resolve(rec, ed.A['segs'], False);
  if not Assigned(arr) then Exit;
  if not XB_IsList(arr) then begin
    XA_Fail('an indexed edit requires a list');
    Exit;
  end;
  pos := ed.I['index'];
  n := ElementCount(arr);
  if (pos < 0) or (pos >= n) then begin
    XA_Fail('entry index out of range');
    Exit;
  end;
  entry := ElementByIndex(arr, pos);
  rep.S['resolved'] := Path(arr);
  rep.I['index'] := pos;
  rep.S['before'] := GetEditValue(entry);
  if ed.Contains('expected') then
    if ed.S['expected'] <> rep.S['before'] then begin
      XA_Fail('the current entry differs from the reviewed text');
      Exit;
    end;
  if ed.S['action'] = 'remove' then begin
    RemoveElement(arr, entry);
    if ElementCount(arr) <> n - 1 then begin
      XA_Fail('the engine did not remove exactly one entry');
      Exit;
    end;
    rep.I['removed'] := 1;
    if n = 1 then Remove(arr);
    Exit;
  end;
  if IsSorted(arr) then begin
    XA_Fail('the engine sorts this list');
    Exit;
  end;
  dest := ed.I['to_index'];
  if (dest < 0) or (dest >= n) then begin
    XA_Fail('destination index out of range');
    Exit;
  end;
  while pos <> dest do begin
    if dest < pos then begin
      if not CanMoveUp(entry) then begin
        XA_Fail('entry cannot move up');
        Exit;
      end;
      MoveUp(entry);
      Dec(pos);
    end else begin
      if not CanMoveDown(entry) then begin
        XA_Fail('entry cannot move down');
        Exit;
      end;
      MoveDown(entry);
      Inc(pos);
    end;
    if (ElementCount(arr) <> n) or (not Equals(entry, ElementByIndex(arr,pos))) then begin
      XA_Fail('engine did not move the selected entry');
      Exit;
    end;
  end;
  rep.I['to_index'] := pos;
end;

procedure XA_RemoveEntry(rec: IInterface; ed, rep: TJsonObject);
var
  el, t, c: IInterface;
  i, n, gone: Integer;
begin
  el := XA_Resolve(rec, ed.A['segs'], False);
  if not Assigned(el) then
    Exit;
  rep.S['resolved'] := Path(el);
  if not ed.Contains('ref') then begin
    rep.S['before'] := GetEditValue(el);
    c := GetContainer(el);
    n := ElementCount(c);
    Remove(el);
    if ElementCount(c) >= n then
      XA_Fail('the engine did not remove this element (it may be required)');
    Exit;
  end;
  t := XA_Find(ed.O['ref']);
  if not Assigned(t) then
    Exit;
  n := ElementCount(el);
  gone := 0;
  for i := 0 to n - 1 do
    if XA_Points(ElementByIndex(el,i), GetLoadOrderFormID(t), 3) then Inc(gone);
  if (gone > 1) and (not ed.B['all_matches']) then begin
    XA_Fail('several entries point to this record. Specify index or all_matches=true');
    Exit;
  end;
  gone := 0;
  for i := ElementCount(el) - 1 downto 0 do begin
    c := ElementByIndex(el, i);
    if XA_Points(c, GetLoadOrderFormID(t), 3) then begin
      rep.S['before'] := GetEditValue(c);
      RemoveElement(el, c);
      gone := gone + 1;
    end;
  end;
  rep.I['removed'] := gone;
  if ElementCount(el) <> n - gone then XA_Fail('unexpected list length after removal');
  if gone = 0 then
    XA_Fail('no entry of this list points to that record')
  else if ElementCount(el) = 0 then
    Remove(el);
end;

{ Trae un elemento completo desde la version de otro plugin o desde otro registro. }
procedure XA_CopyFrom(rec: IInterface; ed, rep: TJsonObject);
var
  f, src, se, el: IInterface;
begin
  src := rec;
  if ed.Contains('ident') then begin
    src := XA_Find(ed.O['ident']);
    if not Assigned(src) then
      Exit;
  end;
  if ed.S['from'] <> '' then begin
    f := FileByName(ed.S['from']);
    if not Assigned(f) then begin
      XA_Fail('plugin not loaded: ' + ed.S['from']);
      Exit;
    end;
    src := XB_OverrideIn(f, src);
    if not Assigned(src) then begin
      XA_Fail(ed.S['from'] + ' has no version of this record');
      Exit;
    end;
  end else
    src := XA_Winner(src);
  se := ElementByPath(src, ed.S['path']);
  if not Assigned(se) then begin
    XA_Fail(ed.S['path'] + ' is absent in ' + GetFileName(GetFile(src)) + '. Use remove explicitly if intended');
    Exit;
  end;
  AddRequiredElementMasters(se, XA_U, False, True);
  el := XA_Resolve(rec, ed.A['segs'], True);
  if Assigned(el) then begin
    rep.S['resolved'] := Path(el);
    ElementAssign(el, LowInteger, se, False);
    rep.S['after'] := GetEditValue(el);
    { El arbol completo se compara contra el original en Python. }
    XB_DumpAll(se, rep.A['want'], 2000);
    XB_DumpAll(el, rep.A['got'], 2000);
  end;
end;

{ Control independiente en las dos sesiones. No basta con contar registros. }
procedure XA_Inventory;
var
  n: Integer;
  entry: TJsonObject;
  el, recordItem, prior: IInterface;
begin
  for n := 0 to FileCount - 1 do
    XB_R.A['loaded_order'].Add(GetFileName(FileByIndex(n)));
  for n := 0 to MasterCount(XA_U) - 1 do
    XB_R.A['patch_masters'].Add(GetFileName(MasterByIndex(XA_U, n)));
  XB_R.B['light'] := GetIsESL(XA_U);
  XB_R.B['esm'] := GetIsESM(XA_U);
  el := ElementByIndex(XA_U, 0);
  XB_R.S['author'] := GetElementEditValues(el, 'CNAM - Author');
  XB_R.S['description'] := GetElementEditValues(el, 'SNAM - Description');
  XB_R.I['patch_record_count'] := RecordCount(XA_U);
  if RecordCount(XA_U) > 2000 then begin
    XA_Fail('unexpected number of records');
    Exit;
  end;
  for n := 0 to RecordCount(XA_U) - 1 do begin
    recordItem := RecordByIndex(XA_U, n);
    entry := XB_R.A['inventory'].AddObject;
    XB_Identity(recordItem, entry);
    entry.S['sig'] := Signature(recordItem);
    entry.S['formid'] := IntToHex(GetLoadOrderFormID(recordItem), 8);
    entry.B['deleted'] := GetIsDeleted(recordItem);
    if (Signature(recordItem) = 'CELL') or (Signature(recordItem) = 'WRLD') or
       (Signature(recordItem) = 'DIAL') then begin
      prior := XA_Winner(recordItem);
      if Assigned(prior) then begin
        entry.S['previous_winner'] := GetFileName(GetFile(prior));
        entry.B['was_deleted'] := GetIsDeleted(prior);
        XB_DumpAll(prior, entry.A['before'], 20000);
        XB_DumpAll(recordItem, entry.A['after'], 20000);
      end;
    end;
  end;
end;

procedure XA_Parents(r: IInterface; arr: TJsonArray);
var
  g, parent: IInterface;
  depth: Integer;
  last, hx: string;
begin
  last := '';
  g := GetContainer(r);
  depth := 0;
  while Assigned(g) and (depth < 16) do begin
    if Equals(g, GetFile(r)) then Exit;
    if Signature(g) = 'GRUP' then begin
      parent := ChildrenOf(g);
      if Assigned(parent) then begin
        hx := IntToHex(GetLoadOrderFormID(parent), 8);
        if hx <> last then arr.Add(hx);
        last := hx;
      end;
    end;
    g := GetContainer(g);
    Inc(depth);
  end;
  if Assigned(g) then XA_Fail('too many nested groups');
end;

procedure XA_Edit(rec: IInterface; ed, rep: TJsonObject);
var
  el: IInterface;
  a: string;
begin
  a := ed.S['action'];
  rep.S['action'] := a;
  rep.S['path'] := ed.S['path'];
  if ed.Contains('index') then begin
    XA_ByIndex(rec, ed, rep);
    Exit;
  end;
  if ed.Contains('expected') then begin
    el := ElementByPath(rec, ed.S['path']);
    if not Assigned(el) then begin
      XA_Fail('expected an existing field');
      Exit;
    end;
    rep.S['before'] := GetEditValue(el);
    if rep.S['before'] <> ed.S['expected'] then begin
      XA_Fail('the current value differs from the reviewed text');
      Exit;
    end;
  end;
  if a = 'default' then begin
    if not ed.Contains('expected') then begin
      XA_Fail('default requires the previous edit value');
      Exit;
    end;
    el := XA_Resolve(rec, ed.A['segs'], False);
    if not Assigned(el) then Exit;
    if (ElementCount(el) > 0) or XB_IsList(el) or CanContainFormIDs(el) or
        (FlagValues(el) <> '') or (Signature(el) = 'EDID') then begin
      XA_Fail('default requires a scalar field without flags or references');
      Exit;
    end;
    rep.S['resolved'] := Path(el);
    SetToDefault(el);
    rep.S['after'] := GetEditValue(el);
    if Check(el) <> '' then XA_Fail('default value is not valid for this field');
    Exit;
  end;
  if ed.Contains('expected_ref') then begin
    el := ElementByPath(rec, ed.S['path']);
    if not Assigned(el) then begin
      XA_Fail('expected an existing reference');
      Exit;
    end;
    if not XB_KeyEquals(LinksTo(el),ed.S['expected_ref']) then begin
      XA_Fail('the current link differs from the reviewed record key');
      Exit;
    end;
    rep.S['before_ref'] := ed.S['expected_ref'];
  end;
  if (a = 'set') or (a = 'flags') then begin
    rep.S['before'] := GetElementEditValues(rec, ed.S['path']);
    el := XA_Resolve(rec, ed.A['segs'], True);
    if Assigned(el) then begin
      rep.S['resolved'] := Path(el);
      if a = 'set' then
        XA_Set(el, ed, rep)
      else
        XA_SetFlags(el, ed, rep);
    end;
  end;
  if a = 'add' then
    XA_AddEntry(rec, ed, rep);
  if a = 'remove' then
    XA_RemoveEntry(rec, ed, rep);
  if a = 'copy' then
    XA_CopyFrom(rec, ed, rep);
end;

{ Errores que el registro ya tenia: el parche los hereda, no los causa. }
procedure XA_Errors(e: IInterface; const rel: string; arr: TJsonArray);
var
  i: Integer;
  msg, sub: string;
  finding: TJsonObject;
  child: IInterface;
begin
  msg := Check(e);
  if msg <> '' then begin
    if arr.Count >= 500 then begin
      XA_Fail('too many diagnostics to compare');
      Exit;
    end;
    finding := arr.AddObject;
    finding.S['path'] := Path(e);
    finding.S['relative'] := rel;
    finding.S['description'] := msg;
    finding.S['value'] := GetEditValue(e);
  end;
  for i := 0 to ElementCount(e) - 1 do begin
    child := ElementByIndex(e, i);
    sub := XB_Seg(e, child, i, XB_IsList(e));
    if rel <> '' then sub := rel + '\' + sub;
    XA_Errors(child, sub, arr);
  end;
end;

{ Crea el registro en el parche y anota su version de partida. }
procedure XA_Create(o, rep: TJsonObject; maxn: Integer);
var
  src, c, g, previous: IInterface;
  op, k, hx: string;
  i: Integer;
begin
  op := o.S['op'];
  k := o.S['key'];
  rep.S['key'] := k;
  rep.S['op'] := op;
  c := nil;
  if o.S['editor_id'] <> '' then
    for i := 0 to FileCount - 1 do begin
      g := RecordByEditorID(FileByIndex(i), o.S['editor_id']);
      if Assigned(g) then
        rep.S['taken'] := GetFileName(GetFile(g));
    end;
  if rep.S['taken'] <> '' then begin
    XA_Fail('EditorID already in use in ' + rep.S['taken'] + ': ' + o.S['editor_id']);
    Exit;
  end;
  if op = 'new' then begin
    g := Add(XA_U, o.S['sig'], True);
    if Assigned(g) then
      c := Add(g, o.S['sig'], True);
    if not Assigned(c) then begin
      XA_Fail('the engine cannot create ' + o.S['sig'] + ' records here');
      Exit;
    end;
  end else begin
    src := XA_Find(o.O['ident']);
    if not Assigned(src) then
      Exit;
    previous := XA_Winner(src);
    if (op = 'override') and GetIsDeleted(previous) then begin
      XA_Fail('the winning version is deleted in ' + GetFileName(GetFile(previous)));
      Exit;
    end;
    if o.S['from'] <> '' then begin
      g := FileByName(o.S['from']);
      if Assigned(g) then
        src := XB_OverrideIn(g, src)
      else
        src := nil;
      if not Assigned(src) then begin
        XA_Fail(o.S['from'] + ' has no version of this record');
        Exit;
      end;
    end else
      src := previous;
    XA_Parents(src, rep.A['source_parents']);
    rep.S['source_file'] := GetFileName(GetFile(src));
    rep.S['source_formid'] := IntToHex(GetLoadOrderFormID(src), 8);
    if GetIsDeleted(src) then begin
      XA_Fail('the record is marked as deleted in ' + rep.S['source_file']);
      Exit;
    end;
    if op = 'override' then
      if Assigned(XB_OverrideIn(XA_U, src)) then begin
        XA_Fail('this record appears twice in the plan');
        Exit;
      end;
    if op = 'override' then begin
      XB_Identity(previous, rep);
      rep.S['previous_winner'] := GetFileName(GetFile(previous));
      rep.S['original_edid'] := EditorID(previous);
      rep.S['original_sig'] := Signature(previous);
      XB_DumpAll(previous, rep.A['before'], maxn);
      if rep.S['source_file'] <> rep.S['previous_winner'] then
        XB_DumpAll(src, rep.A['source_tree'], maxn);
      XA_Errors(previous, '', rep.A['inherited_errors']);
    end else
      XB_DumpAll(src, rep.A['before'], maxn);
    AddRequiredElementMasters(src, XA_U, op = 'copy', True);
    c := wbCopyElementToFile(src, XA_U, op = 'copy', True);
    if not Assigned(c) then begin
      XA_Fail('the engine could not copy the record');
      Exit;
    end;
  end;
  if o.S['editor_id'] <> '' then begin
    SetEditorID(c, o.S['editor_id']);
    if EditorID(c) <> o.S['editor_id'] then
      XA_Fail('this record type does not accept an EditorID');
  end;
  hx := IntToHex(GetLoadOrderFormID(c), 8);
  XA_Keys.S[k] := hx;
  rep.S['formid'] := hx;
  rep.S['sig'] := Signature(c);
end;
"""


def body_create(plan_path: str, out_path: str) -> str:
    """Sesión de creación: todos los registros primero, después las ediciones."""
    return f"""
    XA_Keys := TJsonObject.Create;
    pl := TJsonObject.Create;
    pl.LoadFromFile({pliteral(plan_path)});
    XA_Ctx := '';
    XA_U := AddNewFileName(pl.S['patch'], pl.B['light']);
    if not Assigned(XA_U) then
      XB_Fail('the engine could not create ' + pl.S['patch'])
    else begin
      recs := pl.A['records'];
      arr := XB_R.A['records'];
      for i := 0 to recs.Count - 1 do begin
        XA_Ctx := 'record ' + recs.O[i].S['key'] + ': ';
        it := arr.AddObject;
        try
          XA_Create(recs.O[i], it, pl.I['max_nodes']);
        except
          on E: Exception do XA_Fail(E.Message);
        end;
      end;
      for i := 0 to recs.Count - 1 do begin
        eds := recs.O[i].A['edits'];
        if XA_Keys.Contains(recs.O[i].S['key']) then begin
          c := XA_Own(XA_Keys.S[recs.O[i].S['key']]);
          for j := 0 to eds.Count - 1 do begin
            XA_Ctx := 'record ' + recs.O[i].S['key'] + ', edit ' + IntToStr(j + 1) + ' (' + eds.O[j].S['path'] + '): ';
            it := arr.O[i].A['edits'].AddObject;
            try
              XA_Edit(c, eds.O[j], it);
            except
              on E: Exception do XA_Fail(E.Message);
            end;
          end;
        end;
      end;
      XA_Ctx := '';
      el := ElementByIndex(XA_U, 0);
      if pl.S['author'] <> '' then
        SetEditValue(XA_Child(el, 'CNAM - Author', True), pl.S['author']);
      if pl.S['description'] <> '' then
        SetEditValue(XA_Child(el, 'SNAM - Description', True), pl.S['description']);
      CleanMasters(XA_U);
      {{ CleanMasters tambien quita Skyrim.esm si nada lo usa; el juego lo espera. }}
      if not HasMaster(XA_U, wbGameMasterEsm) then
        AddMasterIfMissing(XA_U, wbGameMasterEsm);
      SortMasters(XA_U);
      for i := 0 to recs.Count - 1 do
        if XA_Keys.Contains(recs.O[i].S['key']) then begin
          c := XA_Own(XA_Keys.S[recs.O[i].S['key']]);
          it := arr.O[i];
          it.S['edid'] := EditorID(c);
          XB_DumpAll(c, it.A['after'], pl.I['max_nodes']);
          if it.A['inherited_errors'].Count > 0 then
            XA_Errors(c, '', it.A['remaining_errors']);
        end;
      XA_Inventory;
      if XB_R.B['ok'] then begin
        fs := TFileStream.Create({pliteral(out_path)}, fmCreate);
        try
          {{0 = rmNo: escribe los bytes sin tocar el indicador de modificado.}}
          FileWriteToStream(XA_U, fs, 0);
        finally
          fs.Free;
        end;
      end;
    end;
    """


def body_verify(
    patch_name: str, formids: list[str], max_nodes: int, audit_lists: bool = False
) -> str:
    """Sesión nueva sobre el archivo escrito: qué guardó realmente el parche."""
    reads = "\n".join(
        f"""      it := arr.AddObject;
      it.S['formid'] := {pliteral(formid)};
      r := XB_RecStrict(XA_U, {pliteral(formid)});
      if Assigned(r) then begin
        it.S['sig'] := Signature(r);
        it.S['edid'] := EditorID(r);
        it.B['wins'] := IsWinningOverride(r);
        it.S['formid'] := IntToHex(GetLoadOrderFormID(r), 8);
        XA_Parents(r, it.A['parents']);
        XB_DumpAll(r, it.A['tree'], {int(max_nodes)});
      end;"""
        for formid in formids
    )
    return f"""
    XA_U := XB_File({pliteral(patch_name)});
    if Assigned(XA_U) then begin
      XA_Inventory;
      arr := XB_R.A['records'];
{reads}
      {"XL_Graph(XA_U);" if audit_lists else ""}
    end;
    """
