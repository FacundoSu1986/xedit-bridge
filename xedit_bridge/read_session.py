"""Sesión supervisada y exclusiva de consultas. Solo admite lotes validados."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from uuid import uuid4

from . import admission, batch, fsx, jobs, labgate, ops, pascal, review, worker_pas
from .runner import RunResult


class ReadSession:
    def __init__(self, api: ops.Ops, snapshot_id: str | None):
        self.api = api
        self.cfg = api.cfg
        self.prof = admission.snapshot_for(api.cfg, snapshot_id)
        self.id = uuid4().hex[:16]
        self.context = review._context(self.cfg, self.prof)
        self.folder = self.cfg.work_dir / "read" / self.id
        self.started = time.monotonic()
        self.startup_s: float | None = None
        self.batch_times: list[float] = []
        self.batches = 0
        self.run_id = ""
        self.end: RunResult | None = None
        self.control = jobs.Control()
        self.done = threading.Event()

    def _supervise(self) -> None:
        try:
            with jobs.controlled(self.control):

                def program(session: Path) -> str:
                    self.run_id = session.name
                    return worker_pas.body(str(self.folder) + os.sep)

                self.end = self.api.bridge.run(
                    program,
                    self.prof,
                    timeout=self.cfg.max_timeout,
                    prelude=worker_pas.prelude(),
                    gate=labgate.transaction,
                )
        except Exception as exc:
            self.end = RunResult(False, error=str(exc))
        finally:
            self.done.set()

    def _check(self) -> None:
        prof = admission.snapshot_for(self.cfg, self.prof.snapshot_id)
        if self.context != review._context(self.cfg, prof):
            raise review.Problem("SNAPSHOT_CHANGED", "La captura de la sesión cambió")
        # No confiar en una respuesta en vivo solo porque el proceso sigue abierto.
        labgate.check_product(self.cfg)
        labgate.check_admitted(self.cfg, prof)

    def open(self, timeout: int | None) -> dict:
        bound = self.cfg.bound_timeout(timeout)
        fsx.physical(self.folder)
        self.folder.mkdir(parents=True, exist_ok=False)
        threading.Thread(
            target=self._supervise, name=f"xedit-reader-{self.id}", daemon=True
        ).start()
        try:
            ready = self._wait(0, "", bound)
            names = [n.lower() for n in ready["loaded_order"] if n.lower() != "skyrimse.exe"]
            if names != [n.lower() for n in self.prof.plugins]:
                raise review.Problem("ORDER_MISMATCH", "El motor abrió un orden de carga diferente")
            self._check()
            self.startup_s = round(time.monotonic() - self.started, 3)
            return self.status()
        except BaseException:
            self.abort()
            raise

    def status(self) -> dict:
        return {
            "session_id": self.id,
            "snapshot_id": self.prof.snapshot_id,
            "status": "closed" if self.done.is_set() else "ready",
            "read_only": True,
            "batches": self.batches,
            "startup_s": self.startup_s,
            "peak_job_memory_bytes": self.control.peak_bytes,
            "timings": jobs.percentiles(self.batch_times),
            "duration_scope": "startup to verified ready, then successful batches including integrity checks",
            "idle_timeout_s": worker_pas.IDLE_SECONDS,
            "max_batches": worker_pas.MAX_BATCHES,
            "max_lifetime_s": self.cfg.max_timeout,
            "elapsed_s": round(time.monotonic() - self.started, 3),
            "integrity_verified": bool(self.done.is_set() and self.end and self.end.ok),
        }

    def _wait(self, sequence: int, nonce: str, timeout: int) -> dict:
        path = self.folder / f"out{sequence}.json"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            jobs.checkpoint()
            fsx.physical(path)
            if path.is_file():
                try:
                    response = fsx.read(path)
                except (OSError, ValueError):
                    # El motor aún puede estar escribiendo.
                    if self.done.is_set():
                        raise
                else:
                    if (
                        not isinstance(response, dict)
                        or not self.run_id
                        or (
                            response.get("run_id") != self.run_id
                            or response.get("nonce") != nonce
                            or response.get("sequence") != sequence
                            or response.get("done") is not True
                            or response.get("ok") is not True
                        )
                    ):
                        raise review.Problem(
                            "INVALID_RESPONSE", "No coincide la respuesta de la sesión"
                        )
                    if self.done.is_set() and (self.end is None or not self.end.ok):
                        raise review.Problem("SESSION_CLOSED", "La sesión terminó sin verificar")
                    return response
            if self.done.is_set():
                raise review.Problem(
                    "SESSION_CLOSED",
                    "Sesión terminada: " + str(self.end.errors if self.end else "unknown"),
                )
            self.done.wait(0.025)
        raise review.Problem("SESSION_TIMEOUT", "Se agotó la espera de la sesión")

    def _request(self, task: batch.Task) -> dict:
        raw = task.params
        plugin = ops._in_order(self.prof, ops._plugin_name(raw.get("plugin")))
        sig = raw.get("signature", "*" if task.op == "scan" else "").upper()
        pos = raw.get("offset", 0)
        limit = raw.get("limit", 100)
        row = {
            "op": task.op,
            "plugin": plugin or "",
            "signature": sig,
            "offset": pos,
            "limit": limit,
            "end": pos + (limit if task.op == "references" else raw.get("max_children", 200)),
            "fields": "|".join(raw.get("fields", [])),
            "where": raw.get("where") or {},
            "max_nodes": raw.get("max_nodes", 400),
            "path": ops._path(raw.get("path")),
            "direction": raw.get("direction", "incoming"),
            "indexed": task.op == "scan" or sig not in pascal._TOP,
            "real_only": raw.get("real_only", False),
            "edid_contains": (raw.get("edid_contains") or "").lower(),
            "name_contains": (raw.get("name_contains") or "").lower(),
        }
        if "ident" in raw:
            at = self.api._locate(raw["ident"], plugin, None, self.prof.snapshot_id)
            row.update(
                kind=at.kind,
                ident=at.value,
                plugin=at.plugin or "",
                version=at.version or "",
                requested=at.version or at.plugin or "",
            )
        if raw.get("parent"):
            owner, _, local = ops.parse_ident(raw["parent"])
            row.update(parent_file=owner, parent_id=local)
        return row

    def read(self, requests: list, snapshot_id: str | None, timeout: int | None) -> RunResult:
        if self.done.is_set() or self.batches >= worker_pas.MAX_BATCHES:
            raise review.Problem("SESSION_CLOSED", "La sesión terminó. Cerrala y abrí otra.")
        if snapshot_id is not None and snapshot_id != self.prof.snapshot_id:
            raise review.Problem("SNAPSHOT_CHANGED", "La sesión pertenece a otra captura")
        bound = self.cfg.bound_timeout(timeout)
        tasks = batch.compile_tasks(self.api, self.prof, requests)
        rows = [self._request(t) for t in tasks]
        started = time.monotonic()
        try:
            self._check()
            self.batches += 1
            seq = self.batches
            nonce = uuid4().hex
            fsx.replace(
                self.folder / f"in{seq}.json", {"nonce": nonce, "sequence": seq, "requests": rows}
            )
            data = self._wait(seq, nonce, bound)
            self._check()
            data.update(snapshot_id=self.prof.snapshot_id, session_id=self.id)
            result = batch.decode(
                self.prof, tasks, RunResult(True, data, duration=time.monotonic() - started)
            )
            if result.ok:
                self.batch_times.append(time.monotonic() - started)
            elif not result.data.get("failed_indexes"):
                self.abort()
            return result
        except BaseException:
            self.abort()
            raise

    def abort(self) -> None:
        self.control.cancel()
        self._signal()
        self.done.wait(5)

    def _signal(self) -> None:
        path = self.folder / "stop"
        if self.folder.is_dir() and not path.exists():
            fsx.write(path, {})

    def close(self, timeout: int = 10) -> dict:
        self._signal()
        if not self.done.wait(timeout):
            self.abort()
            raise review.Problem("SESSION_TIMEOUT", "El motor no se cerró a tiempo")
        if not self.end or not self.end.ok:
            raise review.Problem(
                "SESSION_CLOSED",
                "Cierre sin confirmar: " + str(self.end.errors if self.end else "unknown"),
            )
        self._check()
        result = self.status()
        jobs.observe_peak(self.control.peak_bytes)
        if self.end.data.get("expired"):
            result["expired"] = True
        # Borrar solo el buzón propio. La evidencia de integridad queda en runs.
        if self.folder.exists():
            for name in [
                "stop",
                "out0.json",
                *(
                    f"{prefix}{i}.json"
                    for i in range(1, self.batches + 1)
                    for prefix in ("in", "out")
                ),
            ]:
                path = self.folder / name
                fsx.physical(path)
                path.unlink(missing_ok=True)
            self.folder.rmdir()
        return result
