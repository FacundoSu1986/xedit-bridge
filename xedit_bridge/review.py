"""Vista inmutable y confirmación de los mismos bytes, sin repetir el motor."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import admission, authoring, fsx, labgate, locks, publication, safety
from .config import Config, Profile

TTL_S = 3600
ID = re.compile("[a-f0-9]{16}")
KEY = re.compile("[a-zA-Z0-9_:-]{1,80}")
CHUNK = 8192


class Problem(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def fingerprint(data: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            data, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


def _context(cfg: Config, profile: Profile) -> str:
    manifest = profile.data_path.parent / "manifest.json"
    return fingerprint(
        [
            profile.snapshot_id,
            publication.digest(manifest),
            profile.load_order,
            profile.entries,
            profile.masters,
            profile.strings,
            profile.language,
            profile.missing_strings,
            str(cfg.root),
            cfg.identity,
            labgate.ENGINE_SHA,
        ]
    )


def prepare(
    cfg: Config,
    plan: dict,
    *,
    replace: bool = False,
    snapshot_id: str | None = None,
    timeout: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict:
    """El permiso y el estado previo se fijan antes de iniciar la primera sesión."""
    compiled = authoring.compile_plan(plan)
    grant = publication.settings(cfg)
    prof = admission.snapshot_for(cfg, snapshot_id)
    if snapshot_id is not None and prof.snapshot_id != snapshot_id:
        raise Problem("SNAPSHOT_CHANGED", "La captura solicitada ya no coincide")
    context = _context(cfg, prof)
    target = Path(grant["output"]) / compiled["patch"] if grant else None
    previous = publication.published(cfg, target) if target else None
    if target:
        if target.exists() and (not previous or not replace):
            raise Problem(
                "TARGET_CHANGED",
                "El destino ya existe. Solo se permite rehacer un parche propio sin editar con replace=true.",
            )
        if not previous and publication.ledger(cfg).get(target.name.lower()):
            raise Problem("TARGET_CHANGED", "El parche registrado falta o cambió de carpeta")
    if replace and (not previous or not grant or not grant["replace"]):
        raise Problem(
            "REPLACE_DENIED", "Se necesita --allow-replace y una publicación propia existente"
        )
    report = authoring.build(
        cfg, plan, preview=True, snapshot_id=prof.snapshot_id, timeout=timeout, progress=progress
    )
    if not report["ok"]:
        return report
    root = Path(report["report_path"]).parent
    if report["snapshot_id"] != prof.snapshot_id or context != _context(
        cfg, admission.snapshot_for(cfg, prof.snapshot_id)
    ):
        raise Problem("SNAPSHOT_CHANGED", "Cambió la captura durante la vista previa")
    publication.compatible(cfg, previous, report)
    latest = admission.snapshot_for(cfg).snapshot_id
    publishable = bool(grant and latest == prof.snapshot_id and publication.settings(cfg) == grant)
    meta = {
        "preview_id": root.name,
        "snapshot_id": prof.snapshot_id,
        "artifact_sha256": report["artifact_sha256"],
        "expected_target_sha256": (previous or {}).get("sha256"),
        "publishable": publishable,
        "replace": replace,
        "approval_required": bool(grant and grant["approval"]),
        "target": str(target) if target else None,
        "expires_at_unix": int(time.time()) + TTL_S,
    }
    if not publishable:
        meta["publication_note"] = (
            "Solo ensayo. Repetí la vista con permiso y la última captura para publicar."
        )
    state = {
        "meta": meta,
        "context": context,
        "grant": grant,
        "previous": previous,
        "nonce": uuid4().hex,
        "compiled": fingerprint(compiled),
        "plan": publication.digest(root / "plan.json"),
        "report": publication.digest(root / "report.json"),
    }
    if not state["report"] or fsx.read(root / "report.json") != report:
        raise Problem("PREVIEW_CHANGED", "No se conservó el informe verificado")
    fsx.write(root / "review.json", state)
    return {
        **meta,
        **report,
        "review_complete": True,
        "review_token": fsx.sha(root / "review.json"),
    }


def _load(cfg: Config, preview_id: str) -> tuple[Path, dict, dict, str]:
    if not isinstance(preview_id, str) or not ID.fullmatch(preview_id):
        raise Problem("INVALID_PREVIEW", "preview_id inválido")
    root = cfg.work_dir / "patches" / preview_id
    path = root / "review.json"
    token = publication.digest(path)
    if not token:
        raise Problem("INVALID_PREVIEW", "Vista previa desconocida")
    state = fsx.read(path)
    if (
        state["meta"]["preview_id"] != preview_id
        or token != publication.digest(path)
        or state["plan"] != publication.digest(root / "plan.json")
        or state["report"] != publication.digest(root / "report.json")
        or state["compiled"] != fingerprint(authoring.compile_plan(fsx.read(root / "plan.json")))
    ):
        raise Problem("PREVIEW_CHANGED", "El plan o su informe cambió desde la verificación")
    report = fsx.read(root / "report.json")
    if (
        not report["ok"]
        or not report["preview"]
        or report["artifact_sha256"] != state["meta"]["artifact_sha256"]
        or report["snapshot_id"] != state["meta"]["snapshot_id"]
        or state["meta"]["approval_required"] != bool((state["grant"] or {}).get("approval"))
        or state["meta"]["expected_target_sha256"] != (state["previous"] or {}).get("sha256")
        or state["meta"]["replace"] != bool(state["previous"])
        or any(
            report.get("stages", {}).get(stage, {}).get("ok") is not True
            for stage in ("inputs", "create", "verify", "native_check")
        )
    ):
        raise Problem("PREVIEW_CHANGED", "Se requiere un ensayo verificado completo")
    return root, state, report, token


def inspect(cfg: Config, preview_id: str) -> dict:
    root, state, report, token = _load(cfg, preview_id)
    return {**state["meta"], **report, "plan": fsx.read(root / "plan.json"), "review_token": token}


def approve(cfg: Config, preview_id: str, review_token: str) -> dict:
    """Sólo desde la consola local, con la huella del informe completo."""
    with locks.exclusive(cfg.root):
        root, state, _, token = _load(cfg, preview_id)
        if token != review_token:
            raise Problem("PREVIEW_CHANGED", "La huella de la vista no coincide")
        _validate(cfg, root, state)
        fsx.replace(root / "approved.json", {"review_token": token})
    return {"ok": True, "approved": preview_id}


def cursor_for(secret: str, pos: int) -> str:
    return f"{pos}.{fingerprint([secret, pos])}"


def chunked(text: str, secret: str, cursor: str | None, size: int = CHUNK) -> dict:
    pos = 0
    if cursor is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,9}\.[a-f0-9]{64}", cursor):
            raise Problem("INVALID_CURSOR", "Cursor inválido")
        pos = int(cursor.split(".")[0])
        if pos >= len(text) or cursor != cursor_for(secret, pos):
            raise Problem("INVALID_CURSOR", "Este cursor no corresponde a esta respuesta")
    end = min(pos + size, len(text))
    return {
        "chunk": text[pos:end],
        "offset": pos,
        "total_chars": len(text),
        "next_cursor": cursor_for(secret, end) if end < len(text) else None,
    }


def details(cfg: Config, preview_id: str, cursor: str | None = None) -> dict:
    """El token se entrega únicamente con la última página de la revisión."""
    _, state, report, token = _load(cfg, preview_id)
    text = json.dumps(
        safety.sanitize({**state["meta"], **report}), ensure_ascii=False, separators=(",", ":")
    )
    result = chunked(text, token, cursor)
    result["preview_id"] = preview_id
    result["review_complete"] = result["next_cursor"] is None
    if result["review_complete"]:
        result["review_token"] = token
    return result


def _validate(cfg: Config, root: Path, state: dict) -> None:
    meta = state["meta"]
    if time.time() >= meta["expires_at_unix"]:
        raise Problem("PREVIEW_EXPIRED", "Venció la vista. Volvé a ejecutarla.")
    if not meta["publishable"] or not state["grant"] or publication.settings(cfg) != state["grant"]:
        raise Problem("PERMISSION_CHANGED", "La vista no tiene un permiso vigente")
    if publication.digest(root / "written.esp") != meta["artifact_sha256"]:
        raise Problem("ARTIFACT_CHANGED", "Cambió el ESP verificado")
    latest = admission.snapshot_for(cfg)
    if latest.snapshot_id != meta["snapshot_id"] or state["context"] != _context(cfg, latest):
        raise Problem("SNAPSHOT_CHANGED", "Cambió la captura, el orden de carga o la instalación")
    labgate.check_product(cfg)
    labgate.check_admitted(cfg, latest)


def confirm(cfg: Config, request: dict, progress: Callable[[str], None] | None = None) -> dict:
    root, state, report, token = _load(cfg, request["preview_id"])
    meta = state["meta"]
    if token != request["review_token"] or any(
        request[k] != meta[k] for k in ("artifact_sha256", "snapshot_id", "expected_target_sha256")
    ):
        raise Problem("PREVIEW_CHANGED", "Las huellas o la captura no coinciden con el ensayo")
    op = request["idempotency_key"]
    if not isinstance(op, str) or not KEY.fullmatch(op):
        raise Problem(
            "INVALID_ARGUMENT",
            "idempotency_key requiere entre 1 y 80 caracteres A-Z, a-z, 0-9, _, : o -",
        )
    if not meta["publishable"] or not state["grant"]:
        raise Problem("PREVIEW_ONLY", "Una vista sin permiso vigente no se puede publicar")
    target = (
        Path(state["grant"]["output"])
        / authoring.compile_plan(fsx.read(root / "plan.json"))["patch"]
    )
    if str(target) != meta["target"]:
        raise Problem("TARGET_CHANGED", "Cambió el destino de la vista")
    receipt = {"preview_id": root.name, "request": fingerprint(request)}
    reservation = cfg.work_dir / "commits" / (fingerprint(op) + ".json")
    publication.recover(cfg)
    previous = publication.published(cfg, target)
    replayed = bool(previous and previous.get("receipt") == receipt)
    if replayed:
        patch = {
            "path": str(target),
            "sha256": meta["artifact_sha256"],
            "bytes": target.stat().st_size,
        }
        if state["previous"]:
            report["backup"] = str(root / "previous.esp")
    else:
        if progress:
            progress("publish")

        def revalidate() -> None:
            if _load(cfg, root.name)[3] != token:
                raise Problem("PREVIEW_CHANGED", "El informe cambió")
            _validate(cfg, root, state)
            if meta["approval_required"]:
                path = root / "approved.json"
                fsx.physical(path)
                if not path.is_file() or fsx.read(path) != {"review_token": token}:
                    raise Problem(
                        "APPROVAL_REQUIRED",
                        "Falta aprobación por consola con bridge.py approve-preview",
                    )
            if publication.digest(target) != meta["expected_target_sha256"]:
                raise Problem("TARGET_CHANGED", "El archivo de destino cambió")
            fsx.physical(reservation)
            if reservation.exists() and fsx.read(reservation) != receipt:
                raise Problem("IDEMPOTENCY_CONFLICT", "Esa clave ya se usó para otro pedido")
            fsx.replace(reservation, receipt)

        patch = publication.commit(
            cfg,
            root,
            target,
            meta["artifact_sha256"],
            state["previous"],
            state["grant"],
            report,
            revalidate=revalidate,
            receipt=receipt,
        )
    report.update(patch=patch, preview=False, replayed=replayed, preview_id=root.name)
    authoring.published_steps(report)
    # El informe completo sigue disponible bajo el ID original. El recibo es acotado.
    return {
        k: report[k]
        for k in (
            "ok",
            "name",
            "preview_id",
            "snapshot_id",
            "replayed",
            "patch",
            "backup",
            "next_steps",
        )
        if k in report
    }
