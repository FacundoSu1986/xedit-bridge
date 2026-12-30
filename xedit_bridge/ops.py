"""Operaciones compartidas por la consola y el servidor MCP."""

from __future__ import annotations

import re
import time
from typing import NamedTuple

from . import config as cfgmod
from . import filters, fsx, pascal, safety
from . import proposal as proposal_mod
from .runner import Bridge, RunResult

#: 8 hex digits = an absolute (load-order) FormID, e.g. 05000804
HEX8_RE = re.compile(r"^(?:0[xX]|\$)?[0-9a-fA-F]{8}$")
#: a local FormID typed without its plugin, e.g. 012EB7
LOCAL_RE = re.compile(r"^[0-9][0-9a-fA-F]{3,5}$")
#: plugin:localid, e.g. Example.esp:000804
PREFIX_RE = re.compile(r"^(?P<plugin>[^:\\/]+):(?P<id>(?:0[xX]|\$)?[0-9a-fA-F]+)$")
SIGNATURE_RE = re.compile(r"^[A-Za-z0-9_]{4}$")
PLUGIN_NAME_RE = re.compile(r'^[^\\/:*?"<>|\x00-\x1f]{1,255}$')

LIMIT_RANGE = (1, 1000)
OFFSET_RANGE = (0, 1_000_000)
NODES_RANGE = (1, 2000)
ERRORS_RANGE = (1, 500)
MAX_IDENT = 512
MAX_PATH = 512

MAX_FIELDS = 32


def _bounded(name: str, value: int, bounds: tuple[int, int]) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    lo, hi = bounds
    if not lo <= value <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return value


def _text(name: str, value: str | None, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if safety.clean_text(value) != value or any(c in value for c in "\r\n\t"):
        raise ValueError(f"{name} must not contain control or invisible characters")
    if len(value) > limit:
        raise ValueError(f"{name} is too long ({len(value)} > {limit} characters)")
    return value


def _plugin_name(name: str | None) -> str | None:
    if name is None:
        return None
    name = _text("plugin", name, 255).strip()
    if not PLUGIN_NAME_RE.match(name) or name in (".", ".."):
        raise ValueError(f"invalid plugin name: {name!r}")
    return name


def _formid(value: str) -> str:
    if not re.fullmatch(r"(?:0[xX]|\$)?(?:[0-9a-fA-F]{1,6}|[0-9a-fA-F]{8})", value):
        raise ValueError("FormID inválido. Usá de 1 a 6 dígitos locales u 8 de orden de carga.")
    return value


def parse_ident(ident: str, plugin: str | None = None) -> tuple[str | None, str, str]:
    """Split an identifier into (plugin, kind, value).

    ``plugin:formid`` is the safe form and pins the record to a file. A bare
    8-digit hex value is treated as a load-order FormID, which the Pascal side
    validates against the requested plugin. Everything else is an EditorID.
    """
    ident = _text("ident", ident, MAX_IDENT).strip()
    if not ident:
        raise ValueError("Falta el identificador del registro")
    match = PREFIX_RE.match(ident)
    if match:
        prefixed = match.group("plugin").strip()
        if plugin and plugin.strip().lower() != prefixed.lower():
            raise ValueError(f"identifier says {prefixed!r} but --plugin says {plugin!r}")
        return _plugin_name(prefixed), "formid", _formid(match.group("id"))
    if re.match(r"(?i)^[^:]+\.(?:esp|esm|esl):", ident):
        raise ValueError("FormID inválido para el plugin indicado")
    if ident.startswith(("0x", "0X", "$")) or HEX8_RE.match(ident):
        return plugin, "formid", _formid(ident)
    if LOCAL_RE.match(ident):
        # Un número local sin su plugin: buscarlo como EditorID daría un error engañoso.
        return plugin, "formid", _formid(ident)
    return plugin, "edid", ident


def stable_key(value: str) -> str:
    """Identidad independiente de la posición del plugin en el orden de carga."""
    owner, kind, local = parse_ident(value)
    digits = local.lower().removeprefix("$").removeprefix("0x")
    if (
        not owner
        or not owner.lower().endswith((".esp", ".esm", ".esl"))
        or kind != "formid"
        or len(digits) > 6
    ):
        raise ValueError("Expected a stable Plugin.esp:localID")
    return f"{owner}:{digits.upper().zfill(6)}"


def _in_order(prof, requested: str | None) -> str | None:
    """Nombre del plugin tal como está en la copia, o error si no forma parte de ella."""
    if requested is None:
        return None
    for name in prof.load_order or prof.plugins:
        if name.lower() == requested.lower():
            return name
    raise ValueError(f"plugin not in this load order: {requested}")


def _signature(value: str) -> str:
    if not isinstance(value, str) or not SIGNATURE_RE.fullmatch(value):
        raise ValueError("signature must be 4 letters/digits, e.g. WEAP")
    return value.upper()


#: Claves propias del informe: un campo con ese nombre las pisaría.
RESERVED_FIELDS = frozenset(
    "absent read_errors count deleted edid file formid identical_to_master is_master is_winner level "
    "load_order master_file override_count sig winner_file record_key origin_file local_id "
    "wins parents injected grid grid_source position".split()
)


def _validate_fields(fields: list[tuple[str, str]] | None) -> list[tuple[str, str]]:
    fields = list(fields or [])
    if len(fields) > MAX_FIELDS:
        raise ValueError(f"at most {MAX_FIELDS} fields per query")
    for _key, path in fields:
        text = _text("field", path, MAX_PATH)
        if not text.strip():
            raise ValueError("field path must not be empty")
        if "|" in text:
            raise ValueError(f"field path cannot contain '|': {text!r}")
        if text.strip().lower() in RESERVED_FIELDS:
            raise ValueError(f"{text!r} is part of every answer; it is not a field path")
    return fields


def _path(value: str | None) -> str:
    text = _text("path", value, MAX_PATH).strip().strip("\\")
    if any(set(part) == {"."} for part in text.split("\\")):
        raise ValueError("path must be relative to the record, without '.' or '..'")
    return text


def diff_versions(versions: list[dict], fields: list[str]) -> list[dict]:
    """Field-by-field diff across an override chain (Fase 2).

    ``versions`` is the Pascal ``versions`` array (master first, winner last).
    For each requested field path, values are compared across versions:
    ``identical`` when every version agrees, ``modified`` when at least two
    differ, ``missing`` when the winner lost a value that another version has,
    and ``not_found`` when no version has that path (usually a misspelled path:
    the engine returns the same empty text for both cases).
    """
    diff: list[dict] = []
    winner = next((v for v in versions if v.get("is_winner")), versions[-1] if versions else {})

    def absent(version: dict, path: str) -> bool:
        return path in (version.get("absent") or [])

    for path in fields:
        values = [str(v.get(path, "")) for v in versions]
        gone = [absent(v, path) for v in versions]
        if versions and all(gone):
            status = "not_found"
        elif len(set(values)) <= 1 and len(set(gone)) <= 1:
            status = "identical"
        elif winner.get(path, "") == "" and any(v != "" for v in values):
            status = "missing"
        else:
            status = "modified"
        rows = []
        for version, is_absent in zip(versions, gone, strict=True):
            row = {"file": version.get("file", ""), "value": version.get(path, "")}
            if is_absent:
                row["absent"] = True
            rows.append(row)
        diff.append(
            {
                "path": path,
                "status": status,
                "winner_value": winner.get(path, ""),
                "values": rows,
            }
        )
    return diff


def _captured(prof) -> int:
    return (prof.data_path.parent / "manifest.json").stat().st_mtime_ns


class _Located(NamedTuple):
    """Un registro por buscar: copia, plugin que lo nombra y, si se pidió, otra versión."""

    prof: cfgmod.Profile
    plugin: str | None
    kind: str
    value: str
    version: str | None


class Ops:
    def __init__(self, cfg: cfgmod.Config):
        self.cfg = cfg
        self.bridge = Bridge(cfg)

    def _profile(self, name=None, plugin=None, snapshot_id: str | None = None):
        """Elegir la copia sobre la que se trabaja.

        Un pedido explícito (``snapshot_id`` o ``profile``) se cumple o falla: nunca se
        reemplaza por otra copia. Sin pedido se usa el último snapshot, que tiene el orden
        de carga completo; si no hay, la última admisión. Cuando el plugin pedido está en
        las dos con distinto contenido, gana la copia más reciente.
        """
        from . import admission

        if snapshot_id is not None:
            return admission.snapshot_for(self.cfg, snapshot_id)
        if name not in (None, "admitted"):
            if re.fullmatch(r"[0-9a-f]{16}", str(name)):
                return admission.snapshot_for(self.cfg, str(name))
            if plugin and name.lower() != plugin.lower():
                raise ValueError("Profile must name the requested admission")
            return admission.profile_for(self.cfg, name)
        try:
            snapshot = admission.snapshot_for(self.cfg)
        except ValueError:
            return admission.profile_for(self.cfg, plugin)
        if plugin is None:
            return snapshot
        listed = {n.lower(): n for n in snapshot.load_order or []}.get(plugin.lower())
        try:
            admitted = admission.profile_for(self.cfg, plugin)
        except ValueError:
            admitted = None
        if admitted is None:
            return snapshot  # El plugin se valida después contra este orden.
        if listed is None:
            return admitted
        same = snapshot.entries[listed]["sha256"] == admitted.entries[admitted.target]["sha256"]
        return snapshot if same or _captured(snapshot) >= _captured(admitted) else admitted

    def _run(
        self, body: str, prof, timeout: int | None, *, own_order_report: bool = False, **options
    ) -> RunResult:
        """Verificar cada lectura. Lotes y diagnósticos comprueban su propio orden."""
        probe = prof.snapshot_id is not None and not own_order_report
        result = self.bridge.run(
            pascal.ORDER_PROBE + body if probe else body, prof, timeout, **options
        )
        if probe:
            loaded = result.data.pop("observed_order", None)
            if result.ok and not cfgmod.order_matches(loaded, prof.load_order or prof.plugins):
                result.ok = False
                result.error = "The engine load order differs from the selected snapshot"
                result.data = {"snapshot_id": prof.snapshot_id, "order_matches": False, "ok": False}
                return result
            if result.ok:
                result.data["order_matches"] = True
        if result.ok:
            result.data["snapshot_id"] = prof.snapshot_id
            result.data["copy"] = prof.data_path.parent.name
        return result

    def selftest(self, profile: str | None = None, timeout: int | None = None) -> RunResult:
        return self.bridge.run(pascal.body_selftest(), self._profile(profile), timeout)

    def plugins(self, profile: str | None = None, timeout: int | None = None) -> RunResult:
        return self._run(pascal.body_plugins(), self._profile(profile), timeout)

    def query(
        self,
        signature: str,
        plugin: str | None = None,
        edid_contains: str | None = None,
        limit: int = 100,
        fields: list[tuple[str, str]] | None = None,
        profile: str | None = None,
        timeout: int | None = None,
        name_contains: str | None = None,
        offset: int = 0,
        indexed: bool = False,
        parent: str | None = None,
        where: dict | None = None,
    ) -> RunResult:
        """Records of one type. Without a plugin, the winning ones of the whole load order."""
        try:
            sig = "*" if indexed and signature == "*" else _signature(signature)
            ancestor = None
            if parent is not None:
                own, kind, value = parse_ident(parent, None)
                if not own or kind != "formid":
                    raise ValueError("parent requires Plugin.esp:localID")
                ancestor = (own, kind, value)
            limit = _bounded("limit", limit, LIMIT_RANGE)
            offset = _bounded("offset", offset, OFFSET_RANGE)
            edid_contains = _text("edid_contains", edid_contains, MAX_IDENT)
            name_contains = _text("name_contains", name_contains, MAX_IDENT)
            fields = _validate_fields(fields)
            plugin = _plugin_name(plugin)
            prof = self._profile(profile, plugin)
            if where is not None and not indexed:
                raise ValueError("where requires scan")
            where = filters.normalize(where, prof)
            target = _in_order(prof, plugin)
            if target is None and prof.snapshot_id is None:
                target = prof.target  # Una admisión existe para auditar su objetivo.
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_query(
            sig,
            target,
            edid_contains,
            limit,
            fields,
            name_contains,
            offset,
            indexed,
            ancestor,
            where,
        )
        return self._paged(self._run(body, prof, timeout), offset)

    @staticmethod
    def _paged(result: RunResult, offset: int) -> RunResult:
        if result.ok and result.data.get("truncated"):
            count = int(result.data.get("page_count", result.data.get("count")) or 0)
            if count:
                result.data["next_offset"] = offset + count
        return result

    def contents(
        self, plugin: str, profile: str | None = None, timeout: int | None = None
    ) -> RunResult:
        """Header, masters and record types of one plugin."""
        try:
            name = _plugin_name(plugin)
            if name is None:
                raise ValueError("plugin is required")
            prof = self._profile(profile, name)
            target = _in_order(prof, name)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        return self._run(pascal.body_contents(target or name), prof, timeout)

    def record(
        self,
        ident: str,
        plugin: str | None = None,
        max_nodes: int = 400,
        profile: str | None = None,
        timeout: int | None = None,
        offset: int = 0,
    ) -> RunResult:
        """Full element tree of one record: the plugin's version or the winning one."""
        try:
            offset = _bounded("offset", offset, OFFSET_RANGE)
            max_nodes = _bounded("max_nodes", max_nodes, NODES_RANGE)
            at = self._locate(ident, plugin, profile)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_record(at.value, at.kind, at.plugin, max_nodes, at.version, offset)
        result = self._run(body, at.prof, timeout)
        for item in result.data.get("record") or []:
            self._note_version(item)
        return self._paged(result, offset)

    @staticmethod
    def _note_version(item: dict) -> None:
        """Avisar cuando la versión leída no es la que se ve en el juego."""
        winner = item.get("winner_file")
        if winner and item.get("file") and winner != item["file"]:
            item["note"] = (
                f"{winner} overrides this version in the game; ask again with plugin={winner!r} "
                "to read the winning one"
            )

    def _locate(self, ident, plugin, profile, snapshot_id=None):
        """Resolver dónde y cómo buscar un registro.

        Con ``Skyrim.esm:012EB7`` y ``plugin=Armas.esp`` se pide la versión que Armas.esp
        tiene de ese registro.
        """
        plugin = _plugin_name(plugin)
        version = None
        match = PREFIX_RE.match(_text("ident", ident, MAX_IDENT).strip())
        if match and plugin and match["plugin"].strip().lower() != plugin.lower():
            version, plugin = plugin, None
        pinned, kind, value = parse_ident(ident, plugin)
        prof = self._profile(profile, version or pinned, snapshot_id=snapshot_id)
        if kind == "formid" and pinned is None and not HEX8_RE.match(value):
            raise ValueError(f"local FormID {value} needs its plugin, e.g. Skyrim.esm:{value}")
        return _Located(prof, _in_order(prof, pinned), kind, value, _in_order(prof, version))

    def element(
        self,
        ident: str,
        path: str | None = None,
        plugin: str | None = None,
        max_children: int = 200,
        profile: str | None = None,
        timeout: int | None = None,
        offset: int = 0,
    ) -> RunResult:
        """One element of a record: value, accepted options, flags, link and children."""
        try:
            offset = _bounded("offset", offset, OFFSET_RANGE)
            max_children = _bounded("max_children", max_children, LIMIT_RANGE)
            path = _path(path)
            at = self._locate(ident, plugin, profile)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_element(
            at.value, at.kind, at.plugin, path, max_children, at.version, offset
        )
        result = self._run(body, at.prof, timeout)
        self._note_version(result.data)
        return self._paged(result, offset)

    def resolve(
        self,
        ident: str,
        plugin: str | None = None,
        profile: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:
        at = self._locate(ident, plugin, profile)
        return self._run(
            pascal.body_resolve(at.value, at.kind, at.plugin, at.version), at.prof, timeout
        )

    def schema(
        self,
        ident: str | None = None,
        path: str | None = None,
        signature: str | None = None,
        plugin: str | None = None,
        profile: str | None = None,
        timeout: int | None = None,
        max_children: int = 200,
        offset: int = 0,
    ) -> RunResult:
        from . import schema

        if ident is not None:
            if signature is not None:
                raise ValueError("Pass ident or signature, not both")
            result = self.element(ident, path, plugin, max_children, profile, timeout, offset)
        else:
            if path is not None or plugin or offset:
                raise ValueError("path, plugin and offset require ident")
            sig = _signature(signature) if signature is not None else ""
            result = self._run(pascal.body_definitions(sig), self._profile(profile), timeout)
        if result.ok:
            schema.describe(result.data)
        return result

    def references(
        self,
        ident: str,
        plugin: str | None = None,
        limit: int = 100,
        profile: str | None = None,
        timeout: int | None = None,
        offset: int = 0,
        direction: str = "incoming",
    ) -> RunResult:
        """Records that use this one."""
        try:
            offset = _bounded("offset", offset, OFFSET_RANGE)
            if direction not in ("incoming", "outgoing"):
                raise ValueError("direction must be incoming or outgoing")
            limit = _bounded("limit", limit, LIMIT_RANGE)
            at = self._locate(ident, plugin, profile)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        # Calcular las referencias de Skyrim.esm tarda minutos. SSEEdit guarda el resultado
        # con el CRC de cada plugin en el nombre, así que compartirlo entre sesiones es seguro.
        # El motor antepone la ruta tal cual al nombre del archivo: 'r' es un prefijo.
        folder = self.cfg.work_dir / "refcache"
        self._tidy_cache(folder, 30 * 86400)
        body = pascal.body_references(
            at.value, at.kind, at.plugin, limit, at.version, offset, direction
        )
        result = self._run(body, at.prof, timeout, cache=folder / "r")
        if not result.ok:
            # Una sesión interrumpida puede dejar un archivo a medias.
            self._tidy_cache(folder, 0)
        return self._paged(result, offset)

    @staticmethod
    def _tidy_cache(folder, older_than: float) -> None:
        fsx.physical(folder)
        folder.mkdir(parents=True, exist_ok=True)
        limit = time.time() - older_than
        for item in folder.glob("*.refcache"):
            try:
                if item.stat().st_mtime <= limit:
                    item.unlink()
            except OSError:
                pass

    def check(
        self,
        plugin: str | None = None,
        max_errors: int = 50,
        profile: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:

        from . import native

        try:
            max_errors = _bounded("max_errors", max_errors, ERRORS_RANGE)
            plugin = _plugin_name(plugin)
            prof = self._profile(profile, plugin)
            target = _in_order(prof, plugin)
            if target is None:
                if prof.snapshot_id is not None:
                    raise ValueError("Indicá qué plugin del orden de carga querés revisar")
                target = prof.target
            return native.check(self.bridge, prof, target, max_errors, timeout)
        except (ValueError, OSError, RuntimeError, KeyError) as exc:
            return RunResult(
                ok=False, error=str(exc), data={"clean": False, "check_complete": False}
            )

    # -- Fase 2: inspector de conflictos (solo lectura) ---------------------

    def conflict(
        self,
        ident: str,
        plugin: str | None = None,
        fields: list[tuple[str, str]] | None = None,
        max_nodes: int = 400,
        profile: str | None = None,
        snapshot_id: str | None = None,
        timeout: int | None = None,
        offset: int = 0,
    ) -> RunResult:
        """Override chain + winner + per-field diff for one record."""
        try:
            offset = _bounded("offset", offset, OFFSET_RANGE)
            max_nodes = _bounded("max_nodes", max_nodes, NODES_RANGE)
            fields = _validate_fields(fields)
            at = self._locate(ident, plugin, profile, snapshot_id)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_conflict(
            at.value, at.kind, at.plugin, fields, max_nodes, at.version, offset
        )
        result = self._run(body, at.prof, timeout)
        if result.ok and isinstance(result.data.get("versions"), list):
            paths = [path for _key, path in fields]
            result.data["diff"] = diff_versions(result.data["versions"], paths)
            result.data["fields"] = paths
        return self._paged(result, offset)

    def conflicts(
        self,
        signature: str,
        plugin: str | None = None,
        limit: int = 100,
        fields: list[tuple[str, str]] | None = None,
        profile: str | None = None,
        snapshot_id: str | None = None,
        timeout: int | None = None,
        real_only: bool = False,
        offset: int = 0,
    ) -> RunResult:
        """Records of ``signature`` with at least one override, in a plugin or everywhere."""
        try:
            sig = _signature(signature)
            limit = _bounded("limit", limit, LIMIT_RANGE)
            offset = _bounded("offset", offset, OFFSET_RANGE)
            fields = _validate_fields(fields)
            if not isinstance(real_only, bool):
                raise ValueError("real_only must be true or false")
            plugin = _plugin_name(plugin)
            prof = self._profile(profile, plugin, snapshot_id=snapshot_id)
            target = _in_order(prof, plugin)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_conflicts_scan(sig, target, limit, fields, real_only, offset)
        return self._paged(self._run(body, prof, timeout), offset)

    def compare(
        self, left: dict, right: dict, snapshot_id: str | None = None, timeout: int | None = None
    ) -> RunResult:
        from . import inspection

        return inspection.compare(self, left, right, snapshot_id, timeout)

    def verify_patch(
        self, name: str, snapshot_id: str | None = None, timeout: int | None = None
    ) -> RunResult:
        """Comprobar el efecto tras activar y recapturar, sin asumir que la carpeta está activa."""
        from . import admission, publication

        prof = admission.snapshot_for(self.cfg, snapshot_id)
        target = _in_order(prof, _plugin_name(name))
        if not target:
            raise ValueError("Expected a published plugin name")
        entry = publication.ledger(self.cfg).get(target.lower())
        if not entry or not entry.get("records"):
            raise ValueError("No verified record inventory for this patch")
        if prof.entries[target]["sha256"] != entry["sha256"]:
            return RunResult(
                False,
                data={"artifact_matches": False, "snapshot_id": prof.snapshot_id},
                error="The active file differs from the verified patch",
            )
        result = self._run(pascal.body_active(target), prof, timeout, own_order_report=True)
        if not result.ok:
            return result
        data = result.data
        loaded = data.pop("loaded_order", [])
        order = [n.lower() for n in loaded if isinstance(n, str) and n.lower() != "skyrimse.exe"]
        after = entry["must_load_after"]
        records = data["records"]
        actual = {r["record_key"].casefold(): r["sig"] for r in records}
        lost = [r for r in records if r.get("wins") is not True or r.get("deleted")]
        planned = entry["records"]
        valid = actual == {k.casefold(): sig for k, sig in planned.items()} and len(actual) == len(
            records
        )
        matches = cfgmod.order_matches(loaded, prof.plugins)
        late = [
            n
            for n in after
            if n.lower() not in order
            or target.lower() not in order
            or order.index(n.lower()) >= order.index(target.lower())
        ]
        header = (
            data.get("light") is entry["light"]
            and (prof.masters or {}).get(target) == entry["masters"]
        )
        result.ok = valid and matches and not lost and not late and header
        data.update(
            ok=result.ok,
            artifact_matches=True,
            artifact_sha256=entry["sha256"],
            all_win=not lost and valid,
            lost=lost,
            inventory_matches=valid,
            order_matches=matches,
            missing_or_late=late,
            header_matches=header,
        )
        if not result.ok:
            result.error = "Check patch inventory, header, load order and winning overrides"
        return result

    def list_cycles(
        self, limit: int = 50, snapshot_id: str | None = None, timeout: int | None = None
    ) -> RunResult:
        """Analizar todas las listas ganadoras en la misma sesión."""
        from . import admission, leveled

        limit = _bounded("limit", limit, (1, 200))
        prof = admission.snapshot_for(self.cfg, snapshot_id)
        result = self._run(
            leveled.BODY, prof, timeout, own_order_report=True, prelude=leveled.PRELUDE
        )
        graph = result.data.pop("list_graph", {})
        if not result.ok:
            result.data.update(clean=False, coverage_complete=False)
            return result
        loaded = result.data.pop("loaded_order", [])
        try:
            if not cfgmod.order_matches(loaded, prof.plugins):
                raise ValueError("Engine loaded a different order")
            result.data.update(leveled.analyze(graph, limit))
        except ValueError as exc:
            result.ok = False
            result.error = str(exc)
            result.data.update(ok=False, clean=False, coverage_complete=False)
        return result

    def batch_read(
        self, requests: list, snapshot_id: str | None = None, timeout: int | None = None
    ) -> RunResult:
        from . import admission, batch

        prof = admission.snapshot_for(self.cfg, snapshot_id)
        tasks = batch.compile_tasks(self, prof, requests)
        return batch.run(self, prof, tasks, timeout)

    def snapshot(
        self,
        profile: str | None = None,
        snapshot_id: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:
        """Snapshot inventory (manifest) + engine load order in one report."""
        from . import admission

        try:
            prof = self._profile(profile, snapshot_id=snapshot_id)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        result = self._run(pascal.body_load_order(), prof, timeout, own_order_report=True)
        if result.ok:
            info = None
            if prof.snapshot_id:
                try:
                    info = admission.snapshot_info(self.cfg, prof.snapshot_id)
                except ValueError:
                    info = None
            if info is None:
                # Admission profile (or unknown snapshot): synthesize inventory.
                info = {
                    "snapshot_id": prof.snapshot_id,
                    "target": prof.target,
                    "load_order": prof.plugins,
                    "count": len(prof.plugins),
                    "masters": None,
                    "files": {n: {"sha256": e["sha256"]} for n, e in prof.entries.items()},
                    "instance": None,
                    "profile": None,
                    "source": "admission",
                    "data": str(prof.data_path),
                }
            result.data["snapshot"] = info
            loaded = [
                str(item.get("name", "")).lower() for item in result.data.get("load_order") or []
            ]
            matches = cfgmod.order_matches(loaded, prof.plugins)
            result.data["order_matches"] = matches
            if not matches:
                result.data.setdefault("warnings", []).append(
                    "El motor cargó los plugins en otro orden que el capturado: los ganadores "
                    "de estas consultas pueden no ser los del juego."
                )
        return result

    def load_order(
        self,
        profile: str | None = None,
        snapshot_id: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:
        """Alias of :meth:`snapshot` focused on the effective order."""
        return self.snapshot(profile, snapshot_id=snapshot_id, timeout=timeout)

    # -- Creación de parches (requiere 'bridge.py enable-ai') ----------------

    def patch(
        self,
        plan: dict,
        preview: bool = False,
        replace: bool = False,
        timeout: int | None = None,
        output=None,
        progress=None,
        snapshot_id: str | None = None,
    ) -> RunResult:
        """Create a new plugin from a plan, verified before it is published."""
        from . import authoring

        if not isinstance(preview, bool) or not isinstance(replace, bool):
            return RunResult(ok=False, error="preview and replace must be true or false")
        if preview:
            from . import review

            report = review.prepare(
                self.cfg,
                plan,
                replace=replace,
                snapshot_id=snapshot_id,
                timeout=timeout,
                progress=progress,
            )
            return RunResult(ok=bool(report["ok"]), data=report)
        report = authoring.build(
            self.cfg,
            plan,
            preview=preview,
            snapshot_id=snapshot_id,
            replace=replace,
            timeout=timeout,
            output=output,
            progress=progress,
        )
        return RunResult(ok=bool(report["ok"]), data=report)

    def refresh_snapshot(self, keep: int | None = 2, *, grant: dict | None = None) -> RunResult:
        """Repeat the last capture so new queries see the current mods."""
        from . import admission, maintenance, publication

        def validate() -> None:
            if grant is not None and publication.refresh_grant(self.cfg) != grant:
                raise ValueError("Permiso de recaptura revocado")

        def validate_prune() -> None:
            validate()
            if grant is not None and not grant["prune"]:
                raise ValueError("Permiso para retirar capturas no concedido")
            if admission._snapshot_index(self.cfg)["last"] != data["snapshot_id"]:
                raise ValueError("Cambió la captura elegida")

        try:
            validate()
            data = admission.recapture(self.cfg, validate=validate)
        except (ValueError, OSError, RuntimeError) as exc:
            return RunResult(ok=False, error=str(exc))
        data["removed_snapshots"] = []
        if keep is not None:
            try:
                data["removed_snapshots"] = maintenance.prune_snapshots(
                    self.cfg, keep, validate=validate_prune
                )
            except (ValueError, OSError, RuntimeError) as exc:
                data["warnings"].append(f"Captura guardada. Limpieza pendiente. {exc}")
        return RunResult(ok=True, data=data)

    # -- Fase 3: propuestas de decisiones (metadata local, sin escritura) ---

    def propose(
        self,
        ident: str,
        choices: list,
        plugin: str | None = None,
        profile: str | None = None,
        snapshot_id: str | None = None,
        timeout: int | None = None,
        persist: bool = False,
    ) -> RunResult:
        """Build a Fase 3 decision proposal for one record.

        Choices are validated before the engine runs; the Fase 2 conflict
        report resolves each chosen value to the version it comes from.
        ``persist=True`` (console only) stores the draft as local metadata
        under ``.bridge/<instance>/proposals/``; MCP previews without storing.
        Nothing here ever writes a plugin file.
        """
        try:
            choices = proposal_mod.normalize_choices(choices)
            for choice in choices:
                if choice["path"].lower() not in proposal_mod.ALLOWED_PATHS:
                    allowed = ", ".join(sorted(proposal_mod.ALLOWED_PATHS))
                    raise ValueError(
                        f"field not allowed yet: {choice['path']!r} (allowed: {allowed})"
                    )
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        fields = [(c["path"], c["path"]) for c in choices]
        conflict = self.conflict(
            ident,
            plugin=plugin,
            fields=fields,
            profile=profile,
            snapshot_id=snapshot_id,
            timeout=timeout,
        )
        if not conflict.ok:
            return conflict
        try:
            # La propuesta queda atada al orden con el que se decidió.
            conflict.data["load_order"] = conflict.data.get("load_order") or (
                self._profile(snapshot_id=conflict.data["snapshot_id"]).load_order
                if conflict.data.get("snapshot_id")
                else None
            )
            built = proposal_mod.build(ident, conflict.data, choices)
            if persist:
                built["proposal_path"] = str(proposal_mod.save(self.cfg, built))
        except (ValueError, OSError) as exc:
            # The engine already ran to read the chain; keep its telemetry so
            # the failure is traceable to a real session on disk.
            return RunResult(
                ok=False,
                error=str(exc),
                duration=conflict.duration,
                session=conflict.session,
            )
        conflict.data = built
        return conflict

    def show_proposal(self, proposal_id: str | None = None, approve: bool = False) -> RunResult:
        """Review a stored proposal; ``approve`` binds the human confirmation
        to the recomputed hash (local console operation only)."""
        try:
            stored = proposal_mod.load(self.cfg, proposal_id)
            if approve:
                stored = proposal_mod.approve(self.cfg, stored)
            stored = dict(stored)
            stored["known_ids"] = proposal_mod.list_ids(self.cfg)
        except (ValueError, OSError) as exc:
            return RunResult(ok=False, error=str(exc))
        return RunResult(ok=True, data=stored)
