"""Operaciones compartidas por la consola y el servidor MCP."""

from __future__ import annotations

import re

from . import config as cfgmod
from . import pascal
from . import proposal as proposal_mod
from .runner import Bridge, RunResult

#: 8 hex digits = an absolute (load-order) FormID, e.g. 05000804
HEX8_RE = re.compile(r"^(?:0x|\$)?[0-9a-fA-F]{8}$")
#: plugin:localid, e.g. Example.esp:000804
PREFIX_RE = re.compile(r"^(?P<plugin>[^:\\/]+):(?P<id>(?:0[xX]|\$)?[0-9a-fA-F]+)$")
SIGNATURE_RE = re.compile(r"^[A-Za-z0-9_]{4}$")
PLUGIN_NAME_RE = re.compile(r'^[^\\/:*?"<>|\x00-\x1f]{1,255}$')

LIMIT_RANGE = (1, 1000)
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
    return plugin, "edid", ident


def _target_for(prof, requested: str | None) -> str:
    """Resolve which file the Pascal body must open for this operation.

    A snapshot profile's ``target`` is just the last plugin of the load order
    (good enough for ``check``), but ``conflict``/``conflicts`` must honour the
    explicit ``--plugin`` / ``plugin:localid`` pin when one was given.
    """
    target = requested or prof.target
    if prof.load_order and target.lower() not in {n.lower() for n in prof.load_order}:
        raise ValueError(f"plugin not in this profile's load order: {target}")
    return target


def _validate_fields(fields: list[tuple[str, str]] | None) -> list[tuple[str, str]]:
    fields = list(fields or [])
    if len(fields) > MAX_FIELDS:
        raise ValueError(f"at most {MAX_FIELDS} fields per query")
    for _key, path in fields:
        _text("field", path, MAX_PATH)
    return fields


def diff_versions(versions: list[dict], fields: list[str]) -> list[dict]:
    """Field-by-field diff across an override chain (Fase 2).

    ``versions`` is the Pascal ``versions`` array (master first, winner last).
    For each requested field path, values are compared across versions:
    ``identical`` when every version agrees, ``modified`` when at least two
    differ, ``missing`` when the winner has no value but a loser does.
    """
    diff: list[dict] = []
    winner = next((v for v in versions if v.get("is_winner")), versions[-1] if versions else {})
    for path in fields:
        values = [str(v.get(path, "")) for v in versions]
        distinct = sorted(set(values))
        if len(distinct) <= 1:
            status = "identical"
        elif winner.get(path, "") == "" and any(v != "" for v in values):
            status = "missing"
        else:
            status = "modified"
        diff.append(
            {
                "path": path,
                "status": status,
                "winner_value": winner.get(path, ""),
                "values": [{"file": v.get("file", ""), "value": v.get(path, "")} for v in versions],
            }
        )
    return diff


class Ops:
    def __init__(self, cfg: cfgmod.Config):
        self.cfg = cfg
        self.bridge = Bridge(cfg)

    def _profile(self, name=None, plugin=None, snapshot_id: str | None = None):
        from . import admission

        if snapshot_id is not None:
            return admission.snapshot_for(self.cfg, snapshot_id)
        if name not in (None, "admitted"):
            # A snapshot id (16 hex) also selects a profile, so conflict
            # tools work unchanged against a full load-order snapshot.
            if re.fullmatch(r"[0-9a-f]{16}", str(name)):
                try:
                    return admission.snapshot_for(self.cfg, str(name))
                except ValueError:
                    pass
            if plugin and name.lower() != plugin.lower():
                raise ValueError("Profile must name the requested admission")
            plugin = name
        try:
            return admission.profile_for(self.cfg, plugin)
        except ValueError:
            # Fall back to the last snapshot when no admission matches, so
            # the inspector works on a snapshot-only installation.
            try:
                return admission.snapshot_for(self.cfg)
            except ValueError:
                raise

    def selftest(self, profile: str | None = None, timeout: int | None = None) -> RunResult:
        return self.bridge.run(pascal.body_selftest(), self._profile(profile), timeout)

    def plugins(self, profile: str | None = None, timeout: int | None = None) -> RunResult:
        return self.bridge.run(pascal.body_plugins(), self._profile(profile), timeout)

    def query(
        self,
        signature: str,
        plugin: str | None = None,
        edid_contains: str | None = None,
        limit: int = 100,
        fields: list[tuple[str, str]] | None = None,
        profile: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:
        try:
            prof = self._profile(profile, plugin)
            if not isinstance(signature, str) or not SIGNATURE_RE.match(signature):
                raise ValueError("signature must be 4 letters/digits, e.g. WEAP")
            limit = _bounded("limit", limit, LIMIT_RANGE)
            edid_contains = _text("edid_contains", edid_contains, MAX_IDENT)
            fields = list(fields or [])
            if len(fields) > MAX_FIELDS:
                raise ValueError(f"at most {MAX_FIELDS} fields per query")
            for _key, path in fields:
                _text("field", path, MAX_PATH)
            target = prof.target
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_query(signature.upper(), target, edid_contains, limit, fields)
        return self.bridge.run(body, prof, timeout)

    def record(
        self,
        ident: str,
        plugin: str | None = None,
        max_nodes: int = 400,
        profile: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:
        try:
            max_nodes = _bounded("max_nodes", max_nodes, NODES_RANGE)
            pinned, kind, value = parse_ident(ident, _plugin_name(plugin))
            prof = self._profile(profile, pinned)
            # Mismo criterio que conflict/conflicts: el pin plugin:localid
            # gana sobre el target por defecto del perfil snapshot.
            target = _target_for(prof, pinned)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_record(value or ident, kind or "edid", target, max_nodes)
        return self.bridge.run(body, prof, timeout)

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
            prof = self._profile(profile, plugin)
            return native.check(self.bridge, prof, prof.target, max_errors, timeout)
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
    ) -> RunResult:
        """Override chain + winner + per-field diff for one record."""
        try:
            max_nodes = _bounded("max_nodes", max_nodes, NODES_RANGE)
            pinned, kind, value = parse_ident(ident, _plugin_name(plugin))
            fields = _validate_fields(fields)
            prof = self._profile(profile, pinned, snapshot_id=snapshot_id)
            target = _target_for(prof, pinned)
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_conflict(value or ident, kind or "edid", target, fields, max_nodes)
        result = self.bridge.run(body, prof, timeout)
        if result.ok and isinstance(result.data.get("versions"), list):
            paths = [path for _key, path in fields]
            result.data["diff"] = diff_versions(result.data["versions"], paths)
            result.data["fields"] = paths
            result.data["snapshot_id"] = prof.snapshot_id
            result.data["load_order"] = prof.load_order
        return result

    def conflicts(
        self,
        signature: str,
        plugin: str | None = None,
        limit: int = 100,
        fields: list[tuple[str, str]] | None = None,
        profile: str | None = None,
        snapshot_id: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:
        """All records of ``signature`` with at least one override."""
        try:
            if not isinstance(signature, str) or not SIGNATURE_RE.match(signature):
                raise ValueError("signature must be 4 letters/digits, e.g. WEAP")
            limit = _bounded("limit", limit, LIMIT_RANGE)
            fields = _validate_fields(fields)
            prof = self._profile(profile, plugin, snapshot_id=snapshot_id)
            target = _target_for(prof, _plugin_name(plugin))
        except ValueError as exc:
            return RunResult(ok=False, error=str(exc))
        body = pascal.body_conflicts_scan(signature.upper(), target, limit, fields)
        result = self.bridge.run(body, prof, timeout)
        if result.ok:
            result.data["snapshot_id"] = prof.snapshot_id
            result.data["load_order"] = prof.load_order
        return result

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
        result = self.bridge.run(pascal.body_load_order(), prof, timeout)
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
            result.data["snapshot_id"] = prof.snapshot_id
        return result

    def load_order(
        self,
        profile: str | None = None,
        snapshot_id: str | None = None,
        timeout: int | None = None,
    ) -> RunResult:
        """Alias of :meth:`snapshot` focused on the effective order."""
        return self.snapshot(profile, snapshot_id=snapshot_id, timeout=timeout)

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
