"""Operaciones compartidas por la consola y el servidor MCP."""

from __future__ import annotations

import re

from . import config as cfgmod
from . import pascal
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


class Ops:
    def __init__(self, cfg: cfgmod.Config):
        self.cfg = cfg
        self.bridge = Bridge(cfg)

    def _profile(self, name=None, plugin=None):
        from . import admission

        if name not in (None, "admitted"):
            if plugin and name.lower() != plugin.lower():
                raise ValueError("Profile must name the requested admission")
            plugin = name
        return admission.profile_for(self.cfg, plugin)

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
            target = prof.target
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
