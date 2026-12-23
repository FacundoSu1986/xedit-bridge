"""Fase 3: propuestas de decisiones sobre un registro en conflicto.

A proposal captures *which* values a human chose for the allowed WEAP
numeric fields, bound to one snapshot/record by a SHA-256 hash. Nothing here
touches plugin files: proposals are local JSON metadata under
``.bridge/<instance>/proposals/``. Approval binds the human confirmation to
the recomputed hash; exporting the patch (Fase 4) stays a separate, local
operation.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import fsx

# First delivery (plan etapa 3): numeric damage and value of WEAP records.
ALLOWED_PATHS = {
    "data - game data\\damage",
    "data - game data\\value",
}
ALLOWED_SIGNATURES = {"WEAP"}
MAX_CHOICES = len(ALLOWED_PATHS)
#: Versión del contenido que cubre el hash. Una propuesta de otra versión se vuelve a crear.
FORMAT = 2
_ID_RE = re.compile(r"[0-9a-f]{16}")


def proposals_dir(cfg) -> Path:
    return cfg.root / "proposals"


def normalize_choices(choices: Any) -> list[dict[str, str]]:
    """Validate raw choices (CLI ``PATH=VALUE`` strings or MCP objects).

    Syntax only: signature/allowlist checks that need the record are done in
    :func:`build`, but the path shape and numeric value are rejected before
    the engine runs.
    """
    if not isinstance(choices, (list, tuple)) or not choices:
        raise ValueError("at least one choice is required")
    if len(choices) > MAX_CHOICES:
        raise ValueError(f"at most {MAX_CHOICES} choices per proposal")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in choices:
        if isinstance(raw, str):
            path, sep, value = raw.partition("=")
            if not sep:
                raise ValueError(f"choice must be PATH=VALUE: {raw!r}")
        elif isinstance(raw, dict):
            obj_path, obj_value = raw.get("path"), raw.get("value")
            if not isinstance(obj_path, str) or not isinstance(obj_value, str):
                raise ValueError("each choice needs string 'path' and 'value'")
            path, value = obj_path, obj_value
        else:
            raise ValueError("choices must be PATH=VALUE strings or objects")
        path, value = path.strip(), value.strip()
        if not path or not value:
            raise ValueError("choice path and value must not be empty")
        try:
            float(value)
        except ValueError:
            raise ValueError(f"chosen value must be numeric: {value!r}") from None
        key = path.lower()
        if key in seen:
            raise ValueError(f"duplicate choice for field: {path}")
        seen.add(key)
        out.append({"path": path, "value": value})
    return out


def _numeric_equal(a: str, b: str) -> bool:
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


def _core(proposal: dict[str, Any]) -> dict[str, Any]:
    """Everything a person reads before approving, and everything export relies on.

    Only the approval state and the timestamps stay out: they change without
    changing the decision.
    """
    return {
        "format": FORMAT,
        "snapshot_id": proposal.get("snapshot_id"),
        "record": proposal["record"],
        "decisions": sorted(proposal["decisions"], key=lambda d: d["path"].lower()),
        "changes": proposal.get("changes"),
        "empty_patch": proposal.get("empty_patch"),
        "dependencies": proposal.get("dependencies"),
        "load_order": proposal.get("load_order"),
    }


def hash_of(proposal: dict[str, Any]) -> str:
    canonical = json.dumps(
        _core(proposal), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def build(ident: str, conflict: dict[str, Any], choices: list[dict[str, str]]) -> dict[str, Any]:
    """Turn a Fase 2 conflict report + chosen values into a proposal.

    Raises ``ValueError`` when the record is outside the first-delivery
    allowlist or a chosen value is not present in any version of the chain.
    """
    signature = str(conflict.get("sig") or "")
    if signature.upper() not in ALLOWED_SIGNATURES:
        raise ValueError(
            f"proposals are limited to {', '.join(sorted(ALLOWED_SIGNATURES))} "
            f"records in this release (got {signature or 'unknown'})"
        )
    versions = conflict.get("versions")
    if not isinstance(versions, list) or not versions:
        raise ValueError("conflict report has no versions to choose from")
    for choice in choices:
        if choice["path"].lower() not in ALLOWED_PATHS:
            allowed = ", ".join(sorted({p for p in ALLOWED_PATHS}))
            raise ValueError(f"field not allowed yet: {choice['path']!r} (allowed: {allowed})")

    winner = next((v for v in versions if v.get("is_winner")), versions[-1])
    decisions: list[dict[str, Any]] = []
    for choice in choices:
        matches = [
            v for v in versions if _numeric_equal(str(v.get(choice["path"], "")), choice["value"])
        ]
        if not matches:
            raise ValueError(
                f"value {choice['value']!r} for {choice['path']!r} does not appear "
                "in any version of this record's override chain"
            )
        source = matches[-1]  # winner-most version carrying the value
        previous = str(winner.get(choice["path"], ""))
        decisions.append(
            {
                "path": choice["path"],
                "chosen_value": str(source.get(choice["path"], "")),
                "from_file": str(source.get("file", "")),
                "from_files": [str(v.get("file", "")) for v in matches],
                "previous_value": previous,
                "previous_winner_file": str(winner.get("file", "")),
                "changed": not _numeric_equal(previous, str(source.get(choice["path"], ""))),
            }
        )

    record = {
        "ident": ident,
        "signature": signature,
        "formid": str(conflict.get("formid") or ""),
        "edid": str(conflict.get("edid") or ""),
        "master_file": str(conflict.get("master_file") or ""),
        "winner_file": str(winner.get("file", "")),
    }
    proposal: dict[str, Any] = {
        "format": FORMAT,
        "status": "draft",
        "snapshot_id": conflict.get("snapshot_id"),
        "record": record,
        "decisions": decisions,
        "changes": sum(1 for d in decisions if d["changed"]),
        "empty_patch": all(not d["changed"] for d in decisions),
        "dependencies": {
            "patch_masters": [record["master_file"]] if record["master_file"] else [],
            "source_files": sorted({d["from_file"] for d in decisions}),
        },
        "load_order": conflict.get("load_order"),
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "approved_at": None,
    }
    proposal["hash"] = hash_of(proposal)
    proposal["proposal_id"] = proposal["hash"][:16]
    return proposal


def save(cfg, proposal: dict[str, Any], force: bool = False) -> Path:
    """Persist a proposal as local metadata (never a plugin file).

    Re-saving an identical proposal leaves the stored file untouched — and
    with it any human approval it already carries. A stored file whose
    content no longer matches its own hash is rejected instead of being
    silently overwritten. ``force`` rewrites the file and is only used by
    :func:`approve` after the hash was revalidated.
    """
    directory = proposals_dir(cfg)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{proposal['proposal_id']}.json"
    fsx.physical(path)
    if path.is_file() and not force:
        existing = fsx.read(path)
        try:
            intact = isinstance(existing, dict) and hash_of(existing) == existing.get("hash")
        except (KeyError, TypeError):
            intact = False
        if not intact:
            raise ValueError(f"stored proposal was altered or malformed: {path.name}")
        if existing.get("hash") != proposal.get("hash"):
            raise ValueError(f"proposal id collision on {path.name}: stored hash differs")
        # Same proposal: keep the stored state (draft or approved) as-is.
        for key in ("status", "approved_at", "created_at"):
            if key in existing:
                proposal[key] = existing[key]
        return path
    fsx.replace(path, proposal)
    return path


def load(cfg, proposal_id: str | None = None) -> dict[str, Any]:
    """Load one proposal by id, or the most recent one when omitted."""
    directory = proposals_dir(cfg)
    if proposal_id is not None:
        if not _ID_RE.fullmatch(proposal_id or ""):
            raise ValueError("proposal id must be 16 lowercase hex characters")
        path = directory / f"{proposal_id}.json"
        if not path.is_file():
            raise ValueError(f"unknown proposal: {proposal_id}")
    else:
        candidates = (
            sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            if directory.is_dir()
            else []
        )
        if not candidates:
            raise ValueError("no proposals stored yet; run bridge.py propose first")
        path = candidates[0]
    proposal = fsx.read(path)
    required = {"proposal_id", "hash", "record", "decisions"}
    if not isinstance(proposal, dict) or not required.issubset(proposal):
        raise ValueError(f"malformed proposal file: {path.name}")
    if proposal.get("format") != FORMAT:
        raise ValueError(
            f"proposal {path.stem} was created by another version; run 'bridge.py propose' again"
        )
    return proposal


def approve(cfg, proposal: dict[str, Any]) -> dict[str, Any]:
    """Bind human approval to the recomputed hash of the stored proposal."""
    try:
        current = hash_of(proposal)
    except (KeyError, TypeError) as exc:
        raise ValueError("malformed proposal: cannot recompute its hash") from exc
    if current != proposal.get("hash"):
        raise ValueError("proposal hash mismatch: the stored file was altered")
    proposal["status"] = "approved"
    proposal["approved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save(cfg, proposal, force=True)
    return proposal


def list_ids(cfg) -> list[str]:
    directory = proposals_dir(cfg)
    if not directory.is_dir():
        return []
    return sorted(p.stem for p in directory.glob("*.json"))
