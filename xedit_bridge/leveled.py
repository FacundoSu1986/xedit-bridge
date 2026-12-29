"""Listas de nivel de Skyrim. Comprobación sobre las versiones ganadoras.

Se sigue LVLO\\Reference como en wbLeveledListCheckCircular de Core/wbHelpers.pas.
El control del parche usa únicamente el subgrafo de los registros que se publicarán.
"""

from __future__ import annotations

import re
from typing import Any

SIGNATURES = frozenset({"LVLI", "LVLN", "LVSP", "LVLC"})
MAX_LISTS = 50_000
MAX_ENTRIES = 1_000_000
MAX_DEPTH = 64

PRELUDE = (
    r"""
function XL_IsList(const sig: string): Boolean;
begin
  Result := (sig = 'LVLI') or (sig = 'LVLN') or (sig = 'LVSP') or (sig = 'LVLC');
end;

procedure XL_Node(r: IInterface; graph: TJsonObject; seen: TStringList; follow: Boolean; depth: Integer);
var
  entries, ref, target: IInterface;
  i: Integer;
  node: TJsonObject;
  links: TJsonArray;
  hx: string;
begin
  if not XB_R.B['ok'] then Exit;
  hx := IntToHex(GetLoadOrderFormID(r), 8);
  if follow then begin
    if seen.IndexOf(hx) >= 0 then Exit;
    seen.Add(hx);
  end;
  if (depth > @DEPTH@) or (graph.A['nodes'].Count >= @NODES@) then begin
    XB_Fail('leveled list graph exceeds the verification limit');
    Exit;
  end;
  node := graph.A['nodes'].AddObject;
  XB_Identity(r,node);
  node.S['formid'] := hx;
  node.S['sig'] := Signature(r);
  links := node.A['links'];
  entries := ElementByPath(r,'Leveled List Entries');
  if not Assigned(entries) then Exit;
  graph.I['entries'] := graph.I['entries'] + ElementCount(entries);
  if graph.I['entries'] > @ENTRIES@ then begin
    XB_Fail('too many leveled entries to inspect');
    Exit;
  end;
  for i := 0 to ElementCount(entries) - 1 do begin
    if not XB_R.B['ok'] then Exit;
    ref := ElementByPath(ElementByIndex(entries,i),'LVLO\Reference');
    target := nil;
    if Assigned(ref) then target := LinksTo(ref);
    if Assigned(target) then target := WinningOverride(MasterOrSelf(target));
    if Assigned(target) then
      if GetIsDeleted(target) then target := nil;
    if not Assigned(target) then
      graph.I['unresolved'] := graph.I['unresolved'] + 1
    else if Signature(target) = Signature(r) then begin
      links.Add(IntToHex(GetLoadOrderFormID(target), 8));
      if follow then XL_Node(target,graph,seen,True,depth+1);
    end;
  end;
end;

procedure XL_Group(f: IInterface; const sig: string; graph: TJsonObject; seen: TStringList; follow: Boolean);
var
  g,r: IInterface;
  i: Integer;
begin
  if not XB_R.B['ok'] then Exit;
  g := GroupBySignature(f,sig);
  if not Assigned(g) then Exit;
  for i := 0 to ElementCount(g)-1 do begin
    if not XB_R.B['ok'] then Exit;
    r := ElementByIndex(g,i);
    if IsWinningOverride(r) and not GetIsDeleted(r) then begin
      if follow then graph.A['roots'].Add(IntToHex(GetLoadOrderFormID(r),8));
      XL_Node(r,graph,seen,follow,0);
    end;
  end;
end;

procedure XL_Graph(patchFile: IInterface);
var
  seen: TStringList;
  graph: TJsonObject;
  f: IInterface;
  i: Integer;
  follow: Boolean;
begin
  follow := Assigned(patchFile);
  graph := XB_R.O['list_graph'];
  graph.I['entries'] := 0;
  graph.I['unresolved'] := 0;
  seen := TStringList.Create;
  try
    for i := 0 to FileCount-1 do begin
      f := FileByIndex(i);
      if not follow then XB_R.A['loaded_order'].Add(GetFileName(f));
      if (not follow) or Equals(f,patchFile) then begin
        XL_Group(f,'LVLI',graph,seen,follow);
        XL_Group(f,'LVLN',graph,seen,follow);
        XL_Group(f,'LVSP',graph,seen,follow);
        XL_Group(f,'LVLC',graph,seen,follow);
      end;
    end;
    graph.I['count'] := graph.A['nodes'].Count;
    graph.B['finished'] := XB_R.B['ok'];
  finally
    seen.Free;
  end;
end;
""".replace("@NODES@", str(MAX_LISTS))
    .replace("@ENTRIES@", str(MAX_ENTRIES))
    .replace("@DEPTH@", str(MAX_DEPTH))
)

BODY = "    XL_Graph(nil);"


def analyze(graph: dict, limit: int, roots: set[str] | None = None) -> dict[str, Any]:
    """DFS iterativo. Una arista hacia un ancestro da una ruta testigo del ciclo."""
    if not isinstance(graph, dict) or graph.get("finished") is not True:
        raise ValueError("Incomplete leveled list graph")
    entries = graph.get("entries")
    missing = graph.get("unresolved")
    if (
        type(entries) is not int
        or type(missing) is not int
        or not 0 <= missing <= entries <= MAX_ENTRIES
    ):
        raise ValueError("Invalid leveled list counts")
    nodes = graph.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) > MAX_LISTS or len(nodes) != graph.get("count"):
        raise ValueError("Invalid leveled list nodes")
    adj: dict[str, list[str]] = {}
    labels: dict[str, dict] = {}
    for row in nodes:
        if not isinstance(row, dict):
            raise ValueError("Missing leveled list node")
        key = row.get("formid")
        links = row.get("links", [])
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[A-F0-9]{8}", key)
            or key in adj
            or row.get("sig") not in SIGNATURES
            or not row.get("record_key")
            or not row.get("winner_file")
            or not isinstance(links, list)
            or not all(isinstance(k, str) for k in links)
        ):
            raise ValueError("Invalid leveled list identity or links")
        adj[key] = links
        labels[key] = {name: row[name] for name in ("record_key", "sig", "winner_file")}
    if roots is not None:
        received = graph.get("roots", [])
        if (
            not isinstance(received, list)
            or len(received) != len(roots)
            or set(received) != roots
            or not roots <= adj.keys()
        ):
            raise ValueError("Missing patched leveled lists")
    if sum(map(len, adj.values())) + missing > entries:
        raise ValueError("Incomplete leveled list counts")
    if any(
        dst not in adj or labels[src]["sig"] != labels[dst]["sig"]
        for src, links in adj.items()
        for dst in links
    ):
        raise ValueError("Incomplete leveled list links")
    done: set[str] = set()
    cycles: list[list[dict]] = []
    budget = 4096
    count = 0
    for start in sorted(roots if roots is not None else adj):
        if start in done:
            continue
        path = [start]
        active = {start: 0}
        stack = [iter(adj[start])]
        while stack:
            dest = next(stack[-1], None)
            if dest is None:
                done.add(path[-1])
                del active[path.pop()]
                stack.pop()
            elif dest in active:
                count += 1
                span = len(path) - active[dest] + 1
                # Entregar al menos una ruta completa. Un grafo denso puede repetir
                # miles de veces la misma cadena. El resto sigue contando.
                if len(cycles) < limit and (not cycles or span <= budget):
                    budget -= span
                    cycles.append([labels[k] for k in path[active[dest] :]] + [labels[dest]])
            elif dest not in done:
                active[dest] = len(path)
                path.append(dest)
                stack.append(iter(adj[dest]))
    if len(done) != len(adj):
        raise ValueError("Unexpected leveled lists outside the requested graph")
    return {
        "scope": "patch_and_descendants" if roots is not None else "snapshot_winners",
        "checked_lists": len(done),
        "checked_entries": entries,
        "unresolved": missing,
        "coverage_complete": missing == 0,
        "clean": count == 0 and missing == 0,
        "cycles": cycles,
        "cycle_edges": count,
        "truncated": count > len(cycles),
    }
