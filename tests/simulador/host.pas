program host;
{$mode delphiunicode}{$H+}
{ Ejecuta un script de xEdit con el JvInterpreter real. Las funciones de xEdit
  se delegan por stdin/stdout (JSON por línea) a un modelo externo. }
uses
  {$IFDEF UNIX}cwstring,{$ENDIF}
  SysUtils, Classes, Variants, fpjson, jsonparser,
  JvInterpreter, JvInterpreter_System, JvInterpreter_Classes;

type
  IHandle = interface(IUnknown) ['{9A7C1C36-6D3B-4E5C-9F43-0B8A6B1F6A01}'] function Id: Integer; end;
  THandle_ = class(TInterfacedObject, IHandle)
    FId: Integer;
    constructor Create(aId: Integer);
    function Id: Integer;
  end;
  { mismos nombres que JsonDataObjects }
  XBase = class public D: TJSONData; end;
  XObj = class(XBase) end;
  XArr = class(XBase) end;

constructor THandle_.Create(aId: Integer); begin FId := aId; end;
function THandle_.Id: Integer; begin Result := FId; end;

function U(const s: string): AnsiString; begin Result := UTF8Encode(s); end;
function N(const s: AnsiString): string; begin Result := UTF8Decode(s); end;

function V2J(const v: Variant): TJSONData;
var h: IHandle; o: TObject; ja: TJSONArray; jo: TJSONObject; i: Integer; sl: TStringList;
begin
  if TVarData(v).VType = varObject then begin
    o := V2O(v); jo := fpjson.TJSONObject.Create;
    if o = nil then begin jo.Free; Exit(fpjson.TJSONNull.Create); end;
    if o is TStringList then begin
        sl := TStringList(o); ja := fpjson.TJSONArray.Create;
        for i := 0 to sl.Count - 1 do ja.Add(U(sl[i]));
        jo.Add('sl', ja);
    end else jo.Add('obj', AnsiString(o.ClassName));
    Exit(jo);
  end;
  if TVarData(v).VType = varPointer then
    if TVarData(v).VPointer = nil then Exit(fpjson.TJSONNull.Create) else Exit(fpjson.TJSONString.Create('ptr'));
  case TVarData(v).VType of
    varEmpty, varNull: Result := fpjson.TJSONNull.Create;
    varUnknown:
      if TVarData(v).VUnknown = nil then Result := fpjson.TJSONNull.Create
      else begin
        h := IUnknown(TVarData(v).VUnknown) as IHandle;
        jo := fpjson.TJSONObject.Create; jo.Add('h', h.Id); Result := jo;
      end;
    varBoolean: Result := fpjson.TJSONBoolean.Create(Boolean(v));
    varSingle, varDouble, varCurrency: Result := fpjson.TJSONFloatNumber.Create(Double(v));
    varString, varUString, varOleStr: Result := fpjson.TJSONString.Create(U(string(v)));
  else
    Result := fpjson.TJSONInt64Number.Create(Int64(v));
  end;
end;

function J2V(j: TJSONData): Variant;
var un: IUnknown; b: Boolean;
begin
  case j.JSONType of
    jtNull: begin un := nil; Result := un; end;
    jtBoolean: begin b := j.AsBoolean; Result := b; end;
    jtString: Result := N(j.AsString);
    jtNumber: if TJSONNumber(j).NumberType = ntFloat then Result := Double(j.AsFloat)
      else if (j.AsInt64 > MaxInt) or (j.AsInt64 < Low(Integer)) then begin
        if (j.AsInt64 >= 0) and (j.AsInt64 <= High(Cardinal)) then Result := Cardinal(j.AsInt64)
        else Result := j.AsInt64 end
      else Result := Integer(j.AsInt64);
    jtObject: begin un := THandle_.Create(TJSONObject(j).Integers['h']) as IUnknown; Result := un; end;
  else Result := Null;
  end;
end;

procedure Rpc(var Value: Variant; Args: TJvInterpreterArgs);
var rq: fpjson.TJSONObject; a: fpjson.TJSONArray; rs: TJSONData; i: Integer; line: AnsiString;
  o: TObject; hx: AnsiString; st: TStream; b: Byte; j: Integer;
begin
  rq := fpjson.TJSONObject.Create; a := fpjson.TJSONArray.Create;
  for i := 0 to Args.Count - 1 do a.Add(V2J(Args.Values[i]));
  rq.Add('f', U(Args.Identifier)); rq.Add('a', a);
  WriteLn(StdOut, rq.AsJSON); Flush(StdOut); rq.Free;
  ReadLn(Input, line);
  rs := GetJSON(line);
  if TJSONObject(rs).IndexOfName('error') >= 0 then
    raise Exception.Create(N(TJSONObject(rs).Strings['error']));
  if TJSONObject(rs).IndexOfName('sl') >= 0 then
    for i := 0 to Args.Count - 1 do
      if TVarData(Args.Values[i]).VType = varObject then begin
        o := V2O(Args.Values[i]);
        if o is TStringList then begin
          TStringList(o).Clear;
          a := TJSONObject(rs).Arrays['sl'];
          for j := 0 to a.Count - 1 do TStringList(o).Add(N(a.Strings[j]));
        end;
      end;
  if TJSONObject(rs).IndexOfName('stream') >= 0 then begin
    hx := TJSONObject(rs).Strings['stream'];
    st := V2O(Args.Values[1]) as TStream;
    for i := 1 to Length(hx) div 2 do begin
      b := StrToInt('$' + string(Copy(hx, i*2-1, 2))); st.WriteBuffer(b, 1);
    end;
  end;
  Value := J2V(TJSONObject(rs).Elements['r']);
end;

{ ---- JsonDataObjects (subconjunto) ---- }
function Wrap(d: TJSONData): XBase;
begin
  if d is fpjson.TJSONArray then Result := XArr.Create else Result := XObj.Create;
  Result.D := d;
end;
function OD(Args: TJvInterpreterArgs): fpjson.TJSONObject; begin Result := XBase(Args.Obj).D as fpjson.TJSONObject; end;
function AD(Args: TJvInterpreterArgs): fpjson.TJSONArray; begin Result := XBase(Args.Obj).D as fpjson.TJSONArray; end;
function Item(Args: TJvInterpreterArgs): TJSONData;
var i: Integer;
begin
  if XBase(Args.Obj).D is fpjson.TJSONArray then begin
    if VarIsStr(Args.Values[0]) then raise Exception.Create('indice de texto en TJsonArray');
    if (Args.Values[0] < 0) or (Args.Values[0] >= AD(Args).Count) then raise Exception.Create('List index out of bounds');
    Result := AD(Args).Items[Args.Values[0]];
  end else begin
    i := OD(Args).IndexOfName(U(string(Args.Values[0])));
    if i < 0 then Result := nil else Result := OD(Args).Items[i];
  end;
end;
procedure Put(Args: TJvInterpreterArgs; d: TJSONData);
var i: Integer; k: AnsiString;
begin
  if XBase(Args.Obj).D is fpjson.TJSONArray then AD(Args).Items[Args.Values[0]] := d
  else begin
    k := U(string(Args.Values[0])); i := OD(Args).IndexOfName(k);
    if i >= 0 then OD(Args).Delete(i);
    OD(Args).Add(k, d);
  end;
end;
procedure OCreate(var Value: Variant; Args: TJvInterpreterArgs); begin Value := O2V(Wrap(fpjson.TJSONObject.Create)); end;
procedure ACreate(var Value: Variant; Args: TJvInterpreterArgs); begin Value := O2V(Wrap(fpjson.TJSONArray.Create)); end;
procedure RdS(var Value: Variant; Args: TJvInterpreterArgs); var d: TJSONData;
begin d := Item(Args); if (d = nil) or (d.JSONType = jtNull) then Value := '' else if d.JSONType in [jtObject, jtArray] then raise Exception.Create('Cannot cast to string') else Value := N(d.AsString); end;
procedure WrS(const Value: Variant; Args: TJvInterpreterArgs); begin Put(Args, fpjson.TJSONString.Create(U(string(Value)))); end;
procedure RdI(var Value: Variant; Args: TJvInterpreterArgs); var d: TJSONData;
begin d := Item(Args); if d = nil then Value := 0 else Value := Integer(d.AsInt64); end;
procedure WrI(const Value: Variant; Args: TJvInterpreterArgs); var i: Integer; begin i := Value; Put(Args, fpjson.TJSONIntegerNumber.Create(i)); end;
procedure WrL(const Value: Variant; Args: TJvInterpreterArgs); var i: Int64; begin i := Value; Put(Args, fpjson.TJSONInt64Number.Create(i)); end;
procedure RdB(var Value: Variant; Args: TJvInterpreterArgs); var d: TJSONData; b: Boolean;
begin d := Item(Args); b := (d <> nil) and d.AsBoolean; Value := b; end;
procedure WrB(const Value: Variant; Args: TJvInterpreterArgs); var b: Boolean; begin b := Value; Put(Args, fpjson.TJSONBoolean.Create(b)); end;
procedure RdA(var Value: Variant; Args: TJvInterpreterArgs); var d: TJSONData;
begin d := Item(Args); if d = nil then begin d := fpjson.TJSONArray.Create; Put(Args, d); end;
  if not (d is fpjson.TJSONArray) then raise Exception.Create('Cannot cast to array'); Value := O2V(Wrap(d)); end;
procedure RdO(var Value: Variant; Args: TJvInterpreterArgs); var d: TJSONData;
begin d := Item(Args); if d = nil then begin d := fpjson.TJSONObject.Create; Put(Args, d); end;
  if not (d is fpjson.TJSONObject) then raise Exception.Create('Cannot cast to object'); Value := O2V(Wrap(d)); end;
procedure DCount(var Value: Variant; Args: TJvInterpreterArgs); begin Value := XBase(Args.Obj).D.Count; end;
procedure ONames(var Value: Variant; Args: TJvInterpreterArgs); begin Value := N(OD(Args).Names[Args.Values[0]]); end;
procedure OContains(var Value: Variant; Args: TJvInterpreterArgs); begin Value := OD(Args).IndexOfName(U(string(Args.Values[0]))) >= 0; end;
procedure AAddObject(var Value: Variant; Args: TJvInterpreterArgs); var d: TJSONData; begin d := fpjson.TJSONObject.Create; AD(Args).Add(d); Value := O2V(Wrap(d)); end;
procedure AAdd(var Value: Variant; Args: TJvInterpreterArgs); begin AD(Args).Add(V2J(Args.Values[0])); end;
procedure ToJ(var Value: Variant; Args: TJvInterpreterArgs); begin Value := N(XBase(Args.Obj).D.AsJSON); end;
procedure SaveF(var Value: Variant; Args: TJvInterpreterArgs);
var fs: TFileStream; s: AnsiString;
begin
  s := XBase(Args.Obj).D.AsJSON;
  fs := TFileStream.Create(string(Args.Values[0]), fmCreate);
  fs.WriteBuffer(s[1], Length(s)); fs.Free;
end;
procedure LoadF(var Value: Variant; Args: TJvInterpreterArgs);
var ms: TMemoryStream; s: AnsiString;
begin
  ms := TMemoryStream.Create; ms.LoadFromFile(string(Args.Values[0]));
  SetString(s, PAnsiChar(ms.Memory), ms.Size); ms.Free;
  if Copy(s, 1, 3) = #$EF#$BB#$BF then System.Delete(s, 1, 3);
  XBase(Args.Obj).D := GetJSON(s);
end;
procedure ObjFree(var Value: Variant; Args: TJvInterpreterArgs); begin end;

procedure ExMessage(var Value: Variant; Args: TJvInterpreterArgs); begin Value := Exception(Args.Obj).Message; end;
procedure ExCreate(var Value: Variant; Args: TJvInterpreterArgs); begin Value := O2V(Exception.Create(string(Args.Values[0]))); end;
procedure FIntToHex(var Value: Variant; Args: TJvInterpreterArgs); var i: Int64; begin i := Args.Values[0]; if i < 0 then i := i and $FFFFFFFF; Value := IntToHex(i, Integer(Args.Values[1])); end;
procedure FIntToStr(var Value: Variant; Args: TJvInterpreterArgs); begin Value := IntToStr(Int64(Args.Values[0])); end;
procedure FStrToInt(var Value: Variant; Args: TJvInterpreterArgs); begin Value := StrToInt(string(Args.Values[0])); end;
procedure FStrToInt64(var Value: Variant; Args: TJvInterpreterArgs); begin Value := StrToInt64(string(Args.Values[0])); end;
procedure FSameText(var Value: Variant; Args: TJvInterpreterArgs); begin Value := UnicodeSameText(string(Args.Values[0]), string(Args.Values[1])); end;
procedure FTrim(var Value: Variant; Args: TJvInterpreterArgs); begin Value := Trim(string(Args.Values[0])); end;
procedure FLower(var Value: Variant; Args: TJvInterpreterArgs); begin Value := LowerCase(string(Args.Values[0])); end;
procedure FUpper(var Value: Variant; Args: TJvInterpreterArgs); begin Value := UpperCase(string(Args.Values[0])); end;
procedure FFileExists(var Value: Variant; Args: TJvInterpreterArgs); begin Value := FileExists(string(Args.Values[0])); end;
procedure FInc(var Value: Variant; Args: TJvInterpreterArgs); begin Args.Values[0] := Args.Values[0] + 1; end;
procedure FDec(var Value: Variant; Args: TJvInterpreterArgs); begin Args.Values[0] := Args.Values[0] - 1; end;
procedure FAssigned(var Value: Variant; Args: TJvInterpreterArgs); begin Value := Assigned(V2O(Args.Values[0])); end;

procedure Both(C: TClass);
begin
  with GlobalJvInterpreterAdapter do begin
    AddIGet(C, 'S', RdS, 1, [varEmpty], varEmpty); AddISet(C, 'S', WrS, 1, [varEmpty]);
    AddIGet(C, 'I', RdI, 1, [varEmpty], varEmpty); AddISet(C, 'I', WrI, 1, [varEmpty]);
    AddIGet(C, 'L', RdI, 1, [varEmpty], varEmpty); AddISet(C, 'L', WrL, 1, [varEmpty]);
    AddIGet(C, 'B', RdB, 1, [varEmpty], varEmpty); AddISet(C, 'B', WrB, 1, [varEmpty]);
    AddIGet(C, 'A', RdA, 1, [varEmpty], varEmpty); AddIGet(C, 'O', RdO, 1, [varEmpty], varEmpty);
    AddGet(C, 'Count', DCount, 0, [varEmpty], varEmpty);
  end;
end;

var
  P: TJvInterpreterProgram; sl, fl: TStringList; i, k: Integer; nm, ar: string; r: Variant; types: array of Word;
begin
  { Los mensajes JSON son UTF-8, aun en Windows con el sistema configurado en 1252. }
  SetMultiByteConversionCodePage(CP_UTF8);
  SetTextCodePage(Input, CP_UTF8);
  SetTextCodePage(StdOut, CP_UTF8);
  { host <script.pas> <funciones.txt> }
  RegisterClass(TStringList);
  JvInterpreter_System.RegisterJvInterpreterAdapter(GlobalJvInterpreterAdapter);
  JvInterpreter_Classes.RegisterJvInterpreterAdapter(GlobalJvInterpreterAdapter);
  with GlobalJvInterpreterAdapter do begin
    AddClass('SysUtils', Exception, 'Exception');
    AddGet(Exception, 'Message', ExMessage, 0, [varEmpty], varEmpty);
    AddGet(Exception, 'Create', ExCreate, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'IntToHex', FIntToHex, 2, [varEmpty, varEmpty], varEmpty);
    AddFunction('SysUtils', 'IntToStr', FIntToStr, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'StrToInt', FStrToInt, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'StrToInt64', FStrToInt64, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'SameText', FSameText, 2, [varEmpty, varEmpty], varEmpty);
    AddFunction('SysUtils', 'Trim', FTrim, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'LowerCase', FLower, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'UpperCase', FUpper, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'FileExists', FFileExists, 1, [varEmpty], varEmpty);
    AddFunction('SysUtils', 'Inc', FInc, 1, [varByRef], varEmpty);
    AddFunction('SysUtils', 'Dec', FDec, 1, [varByRef], varEmpty);
    AddFunction('xEdit', 'Assigned', FAssigned, 1, [varEmpty], varEmpty);
    AddConst('SysUtils', 'fmCreate', Ord(fmCreate));
    AddConst('xEdit', 'HighInteger', MaxInt); AddConst('xEdit', 'LowInteger', Low(Integer));
    AddClass('J', XBase, 'TJsonBaseObject');
    AddGet(XBase, 'SaveToFile', SaveF, -1, [varEmpty], varEmpty);
    AddGet(XBase, 'LoadFromFile', LoadF, -1, [varEmpty], varEmpty);
    AddGet(XBase, 'ToJSON', ToJ, -1, [varEmpty], varEmpty);
    AddGet(XBase, 'Free', ObjFree, 0, [varEmpty], varEmpty);
    AddClass('J', XObj, 'TJsonObject'); AddClass('J', XArr, 'TJsonArray');
    AddGet(XObj, 'Create', OCreate, 0, [varEmpty], varEmpty);
    AddGet(XArr, 'Create', ACreate, 0, [varEmpty], varEmpty);
    AddIGet(XObj, 'Names', ONames, 1, [varEmpty], varEmpty);
    AddGet(XObj, 'Contains', OContains, 1, [varEmpty], varEmpty);
    AddGet(XArr, 'AddObject', AAddObject, 0, [varEmpty], varEmpty);
    AddGet(XArr, 'Add', AAdd, 1, [varEmpty], varEmpty);
    Both(XObj); Both(XArr);
    fl := TStringList.Create; fl.LoadFromFile(ParamStr(2));
    for i := 0 to fl.Count - 1 do begin
      nm := Trim(fl[i]); if nm = '' then Continue;
      k := Pos(' ', nm); ar := Copy(nm, k + 1, 99); nm := Copy(nm, 1, k - 1);
      if ar[1] = '=' then AddConst('xEdit', nm, StrToInt(Copy(ar, 2, 99)))
      else AddFunction('xEdit', nm, Rpc, StrToInt(ar), [varEmpty, varEmpty, varEmpty, varEmpty, varEmpty, varEmpty, varEmpty, varEmpty], varEmpty);
    end;
  end;
  sl := TStringList.Create; sl.LoadFromFile(ParamStr(1));
  P := TJvInterpreterProgram.Create(nil);
  try
    P.Pas.Text := sl.Text;
    P.Compile;
    P.CallFunction('Initialize', nil, []);
    r := P.VResult;
    WriteLn(StdOut, '{"exit":', Integer(r), '}');
  except
    on E: Exception do begin
      nm := E.ClassName + ': ' + E.Message;
      if P.LastError <> nil then nm := nm + ' | unit ' + P.LastError.ErrUnitName + ' line ' + IntToStr(P.LastError.ErrLine) + ' ' + P.LastError.Message;
      WriteLn(StdOut, '{"fatal":', AnsiString(TJSONString.Create(U(nm)).AsJSON), '}');
    end;
  end;
  Flush(StdOut);
end.
