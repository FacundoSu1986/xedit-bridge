unit JvJCLUtils;
{$mode delphiunicode}
interface
uses SysUtils, TypInfo, Classes;
type PBool = PLongBool;
const LOCALE_USER_DEFAULT = 0; NORM_IGNORECASE = 1; varUInt32 = 19; varUInt64 = 21;
function GetLineByPos(const S: string; const Pos: Integer): Integer;
function SubStrBySeparator(const S: string; const Index: Integer; const Separator: string; StartIndex: Integer = 1): string;
function CompareString(a, b: Integer; p: PWideChar; l1: Integer; q: PWideChar; l2: Integer): Integer;
function GetPropMethod(Instance: TObject; const PropName: string): TMethod;
function AnsiStrIComp(a, b: PWideChar): Integer;
function AnsiStrLIComp(a, b: PWideChar; n: Integer): Integer;
function TextToFloat(p: PWideChar; var v: Extended; k: Integer; const fs: TFormatSettings): Boolean;
const fvExtended = 0;
implementation
function CompareString(a, b: Integer; p: PWideChar; l1: Integer; q: PWideChar; l2: Integer): Integer;
var s, t: string;
begin
  { -1 significa "hasta el terminador", como en la API de Windows }
  if l1 < 0 then s := string(p) else SetString(s, p, l1);
  if l2 < 0 then t := string(q) else SetString(t, q, l2);
  Result := CompareText(s, t);
  if Result < 0 then Result := 1 else if Result > 0 then Result := 3 else Result := 2;
end;
function GetPropMethod(Instance: TObject; const PropName: string): TMethod;
begin Result.Code := nil; Result.Data := nil; end;
function AnsiStrIComp(a, b: PWideChar): Integer;
begin Result := CompareText(string(a), string(b)); end;
function AnsiStrLIComp(a, b: PWideChar; n: Integer): Integer;
begin Result := CompareText(Copy(string(a),1,n), Copy(string(b),1,n)); end;
function TextToFloat(p: PWideChar; var v: Extended; k: Integer; const fs: TFormatSettings): Boolean;
var d: Double; f: TFormatSettings;
begin f := fs; f.DecimalSeparator := '.'; Result := TryStrToFloat(string(p), d, f); v := d; end;
function GetLineByPos(const S: string; const Pos: Integer): Integer;
var i: Integer;
begin
  if Length(S) < Pos then Exit(-1);
  Result := 0;
  for i := 1 to Pos do if S[i] = #13 then Inc(Result) else if (S[i] = #10) and ((i = 1) or (S[i-1] <> #13)) then Inc(Result);
end;
function SubStrBySeparator(const S: string; const Index: Integer; const Separator: string; StartIndex: Integer = 1): string;
var l: TStringList; r: string; p, n: Integer;
begin
  r := S; n := Index;
  repeat
    p := Pos(Separator, r);
    if p = 0 then begin if n = 0 then Exit(r) else Exit(''); end;
    if n = 0 then Exit(Copy(r, 1, p-1));
    r := Copy(r, p + Length(Separator), MaxInt); Dec(n);
  until False;
end;
end.
