unit Windows;
{$mode delphiunicode}
interface
function IsCharAlpha(c: WideChar): Boolean;
function LoadLibrary(p: PWideChar): PtrUInt;
function FreeLibrary(h: PtrUInt): Boolean;
function GetProcAddress(h: PtrUInt; p: Pointer): Pointer;
function GetLastError: Cardinal;
procedure SetLastError(c: Cardinal);
type DWORD = Cardinal; UINT = Cardinal; BOOL = LongBool; HINST = PtrUInt; TPoint = record x, y: Integer; end;
implementation
function IsCharAlpha(c: WideChar): Boolean; begin Result := (c in ['a'..'z','A'..'Z']) or (Ord(c) >= $C0); end;
function LoadLibrary(p: PWideChar): PtrUInt; begin Result := 0; end;
function FreeLibrary(h: PtrUInt): Boolean; begin Result := True; end;
function GetProcAddress(h: PtrUInt; p: Pointer): Pointer; begin Result := nil; end;
function GetLastError: Cardinal; begin Result := 0; end;
procedure SetLastError(c: Cardinal); begin end;
end.
