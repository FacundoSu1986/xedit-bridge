"""Seguimiento local de llamadas MCP y cancelación cooperativa del proceso propio."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import fsx, locks, safety
from .config import Config

_JOB_ID = re.compile("[a-f0-9]{12}")
_RESULT_ID = re.compile("[a-f0-9]{32}")
_current: ContextVar[Control | None] = ContextVar("xedit_active_job", default=None)


class Control:
    def __init__(self):
        self.requested = threading.Event()
        self._lock = threading.Lock()
        self._sealed = False
        self.peak_bytes: int | None = None
        self.job_id: str | None = None

    def cancel(self) -> bool:
        with self._lock:
            if self._sealed:
                return False
            self.requested.set()
            return True

    def enter(self, stage: str) -> None:
        with self._lock:
            if self.requested.is_set():
                raise RuntimeError("Operación cancelada")
            if stage in ("publish", "refresh", "finished"):
                self._sealed = True


def observe_peak(peak: int | None) -> None:
    """Máximo de procesos SSEEdit secuenciales de esta llamada. Nunca sumarlos."""
    control = _current.get()
    if control is not None and type(peak) is int and peak > 0:
        control.peak_bytes = max(control.peak_bytes or 0, peak)


def checkpoint() -> None:
    control = _current.get()
    if control is not None and control.requested.is_set():
        raise RuntimeError("Operación cancelada")


class Journal:
    """Mantener solo respuestas ya saneadas. Nunca registrar argumentos ni instrucciones."""

    def __init__(self, cfg: Config, job_id: str, name: str):
        self.root = cfg.work_dir / "mcp_jobs" / job_id if cfg.root.is_absolute() else None
        self.state: dict[str, Any] = {
            "job_id": job_id,
            "tool": name,
            "started_at": time.time(),
            "status": "running",
        }
        self.start = time.monotonic()

    def write(self, **fields) -> None:
        self.state.update(fields)
        self.state["elapsed_s"] = round(time.monotonic() - self.start, 3)
        if self.root is not None:
            fsx.replace(self.root / "state.json", self.state)

    @contextmanager
    def active(self, control: Control) -> Iterator[None]:
        control.job_id = self.state["job_id"]
        token = _current.set(control)
        try:
            if self.root is not None:
                fsx.physical(self.root)
                self.root.mkdir(parents=True, exist_ok=False)
                with locks.exclusive(self.root):
                    self.write()
                    yield
            else:
                yield
        finally:
            _current.reset(token)

    def finish(self, payload: dict) -> None:
        if self.root is not None:
            fsx.replace(self.root / "response.json", payload)
        if "peak_job_memory_bytes" in payload:
            self.state["peak_job_memory_bytes"] = payload["peak_job_memory_bytes"]
        self.write(status=payload["status"])


def _folder(cfg: Config, job_id: str) -> Path:
    if not isinstance(job_id, str) or not _JOB_ID.fullmatch(job_id):
        raise ValueError("invalid job_id")
    folder = cfg.work_dir / "mcp_jobs" / job_id
    fsx.physical(folder)
    return folder


def _state(folder: Path) -> dict:
    path = folder / "state.json"
    fsx.physical(path)
    if not path.is_file():
        raise ValueError(f"unknown job_id: {folder.name}")
    state = fsx.read(path)
    if state["job_id"] != folder.name:
        raise ValueError("invalid job identity")
    if state["status"] == "running" and not locks.busy(folder):
        # Volver a leer después de adquirir el bloqueo evita perder un final simultáneo.
        state = fsx.read(path)
        if state["status"] == "running":
            state["status"] = "interrupted"
    return state


def recover(cfg: Config, job_id: str) -> dict:
    folder = _folder(cfg, job_id)
    state = _state(folder)
    response = folder / "response.json"
    fsx.physical(response)
    if state["status"] == "running":
        return {
            "ok": True,
            "status": "running",
            "job_id": job_id,
            "tool": safety.clean_text(state["tool"], 80),
        }
    if response.is_file():
        payload = fsx.read(response)
        if payload["job_id"] != job_id or type(payload.get("ok")) is not bool:
            raise ValueError("invalid stored response")
        return safety.sanitize(payload)
    return {
        "ok": False,
        "status": "interrupted",
        "job_id": job_id,
        "error_code": "INTERRUPTED",
        "notice": safety.UNTRUSTED_NOTICE,
        "errors": [
            "The process stopped before storing a response. For commits retry only the original request and idempotency key."
        ],
    }


def recent(cfg: Config, limit: int) -> dict:
    root = cfg.work_dir / "mcp_jobs"
    fsx.physical(root)
    entries = []
    if root.is_dir():
        folders = sorted(
            (p for p in root.iterdir() if _JOB_ID.fullmatch(p.name)),
            key=lambda p: p.lstat().st_mtime_ns,
            reverse=True,
        )
        for folder in folders[:limit]:
            try:
                entries.append(_state(folder))
            except (ValueError, OSError, KeyError):
                continue
    entries.sort(key=lambda e: e["started_at"], reverse=True)
    times: dict[str, list[float]] = {}
    for row in entries:
        if row["status"] == "done":
            times.setdefault(row["tool"], []).append(row["elapsed_s"])
    timings = {name: percentiles(values) for name, values in times.items()}
    for row in entries:
        if row["status"] == "done" and "peak_job_memory_bytes" in row:
            stats = timings[row["tool"]]
            stats["peak_job_memory_bytes"] = max(
                stats.get("peak_job_memory_bytes", 0), row["peak_job_memory_bytes"]
            )
    return {
        "jobs": entries,
        "timings": timings,
        "duration_scope": "call wall time including engine startup",
    }


def percentiles(values: list[float]) -> dict:
    """Percentiles por rango más próximo. Una muestra cuenta una llamada completa."""
    ordered = sorted(values)
    if not ordered:
        return {"samples": 0}
    return {
        "samples": len(ordered),
        "p50_s": round(ordered[math.ceil(0.5 * len(ordered)) - 1], 3),
        "p95_s": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3),
    }


def store_result(cfg: Config, payload: dict) -> str:
    ident = uuid4().hex
    control = _current.get()
    text = json.dumps(
        safety.complete(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":")
    )
    fsx.write(
        cfg.work_dir / "responses" / (ident + ".json"),
        {
            "id": ident,
            "nonce": uuid4().hex,
            "text": text,
            "job_id": control.job_id if control else None,
        },
    )
    return ident


def page(cfg: Config, ident: str, cursor: str | None) -> dict:
    from . import review

    if not _RESULT_ID.fullmatch(ident):
        raise ValueError("invalid result_id")
    path = cfg.work_dir / "responses" / (ident + ".json")
    fsx.physical(path)
    record = fsx.read(path)
    if record["id"] != ident:
        raise ValueError("invalid result identity")
    return {
        "result_id": ident,
        **review.chunked(record["text"], review.fingerprint(record), cursor),
    }


@contextmanager
def controlled(control: Control) -> Iterator[None]:
    """Vincular un supervisor auxiliar al bucle de espera del motor."""
    token = _current.set(control)
    try:
        yield
    finally:
        _current.reset(token)
