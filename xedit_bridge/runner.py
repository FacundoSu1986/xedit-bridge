"""Ejecución de consultas de lectura en un proceso propio de SSEEdit."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config as cfgmod
from . import dialogs as dialog_policy
from . import jobs, labgate, locks, pascal, procs, win32gui

#: Tiempo para que el motor termine de escribir result.json antes de cerrarlo (modo creación).
RESULT_GRACE = 20.0


def minimal_ini(language: str) -> str:
    """El motor toma de aquí el idioma de los textos y la codificación al escribir."""
    return f"[General]\nsLanguage={language.upper()}\n"


@dataclass
class RunResult:
    ok: bool
    data: dict = field(default_factory=dict)
    log: str = ""
    duration: float = 0.0
    session: Path | None = None
    returncode: int | None = None
    error: str | None = None

    @property
    def errors(self) -> list[str]:
        out = list(self.data.get("errors") or [])
        if self.error:
            out.insert(0, self.error)
        return out


class Bridge:
    def __init__(self, cfg: cfgmod.Config):
        self.cfg = cfg

    def _prepare(self, profile: cfgmod.Profile, plugins: list[str] | None = None) -> Path:
        session = self.cfg.work_dir / "runs" / uuid.uuid4().hex[:16]
        labgate.physical(session)
        session.mkdir(parents=True, exist_ok=False)
        # La limpieza toma el mismo mutex Data que el motor antes de tocar una sesión.
        copy = profile.data_path.parent
        labgate.write(
            session / "owner.json",
            {
                "admission_id": copy.name,
                "kind": copy.parent.name,
                "session_id": session.name,
            },
        )
        for name in ("scripts", "settings", "backups", "temp", "saves", "ini", "cache"):
            (session / name).mkdir()
        # Sin BOM el motor lee el archivo como ANSI y pierde los nombres con acentos.
        (session / "plugins.txt").write_text(
            "".join(f"*{n}\n" for n in plugins or profile.plugins), encoding="utf-8-sig"
        )
        (session / "ini/game.ini").write_text(minimal_ini(profile.language), encoding="utf-8")
        return session

    @staticmethod
    def acquire_data(mutex: locks.ProcessMutex, timeout: int) -> None:
        if not mutex.acquire(timeout + 60):
            raise RuntimeError(
                "La copia para auditar está ocupada. Reintentá al terminar la sesión."
            )

    def run(
        self,
        body: str | Callable[[Path], str],
        profile: cfgmod.Profile,
        timeout: int | None = None,
        *,
        gate: Callable[[cfgmod.Config, cfgmod.Profile, Path], Any] | None = None,
        kill_after_sentinel: bool = False,
        files: dict[str, Any] | None = None,
        prelude: str = "",
        cache: Path | None = None,
    ) -> RunResult:
        """Run one engine script under the staging-integrity gate (Fase 1).

        ``gate`` swaps the transaction for Fase 4 exports, whose staging Data
        lives under ``work/patches`` instead of the shared snapshot folder.
        ``kill_after_sentinel`` is the export-create mode: the script has
        already written its bytes with ``FileWriteToStream``, so the session is
        terminated as soon as ``result.json`` appears instead of asking xEdit
        to close -- closing a session that holds a modified plugin pops the
        save-selection dialog, which this process must never touch.
        ``files`` are JSON documents written into the session folder before the
        launch. A ``body`` that needs their path is a function of that folder.
        ``prelude`` adds constant Pascal functions (see ``authoring_pas``).
        ``cache`` replaces the private folder of the engine's reference cache.
        """
        mutex = locks.ProcessMutex(locks.name_for(profile.data_path))
        session = None
        result = None
        try:
            jobs.checkpoint()
            timeout = self.cfg.bound_timeout(timeout)
            self.acquire_data(mutex, timeout)
            session = self._prepare(profile)
            for name, value in (files or {}).items():
                labgate.write(session / name, value)
            with (gate or labgate.transaction)(
                self.cfg, profile, session / "integrity"
            ) as observed:
                source = body if isinstance(body, str) else body(session)
                result = self._run_locked(
                    source,
                    profile,
                    timeout,
                    session,
                    observed,
                    kill_after_sentinel,
                    prelude,
                    cache,
                )
            return result
        except (ValueError, OSError, RuntimeError) as exc:
            # El control de salida puede invalidar el informe incluso después de leerlo.
            if result is None:
                result = RunResult(ok=False, session=session)
            result.ok = False
            result.data.update(ok=False, clean=False, check_complete=False)
            result.error = f"{result.error}; {exc}" if result.error else str(exc)
            return result
        finally:
            mutex.release()

    def _run_locked(
        self,
        body,
        profile,
        timeout,
        session,
        observed,
        kill_after_sentinel=False,
        prelude="",
        cache=None,
    ):
        warnings: list[str] = []
        run_id = session.name
        out_json = session / "result.json"
        task_pas = session / "scripts" / "XBTask.pas"
        try:
            source = pascal.render(body, str(out_json), run_id, prelude)
            task_pas.write_text(source, encoding="ascii")
        except (ValueError, UnicodeEncodeError) as exc:
            return RunResult(
                ok=False,
                session=session,
                error=f"task not generated: {exc}",
            )

        log = session / "run.log"
        # NOTE: never add literal quotes here. subprocess quotes arguments for
        # CreateProcess, and xEdit does not strip embedded quotes from -X:value.
        cmd = [
            str(self.cfg.xedit_exe),
            self.cfg.game_flag,
            "-autoload",
            "-NoAutoMarkModified",
            "-autoexit",
            f"-script:{task_pas}",
            f"-P:{session / 'plugins.txt'}",
            f"-D:{profile.data_path}",
            f"-S:{session / 'scripts'}",
            f"-C:{cache or session / 'cache'}",
            f"-B:{session / 'backups'}",
            f"-T:{session / 'temp'}",
            f"-M:{session / 'settings'}",
            f"-G:{session / 'saves'}",
            f"-I:{session / 'ini' / 'game.ini'}",
            f"-R:{log}",
            "-nobuildrefs",
            # Sin esta opción el motor solo indexa el EditorID de los GMST y buscar
            # cualquier otro registro por su nombre no encuentra nada.
            "-TrackAllEditorID",
        ]
        (session / "cmd.txt").write_text(subprocess.list2cmdline(cmd), encoding="utf-8")

        started = time.monotonic()
        try:
            proc, job = self._launch(cmd, warnings)
        except OSError as exc:
            return RunResult(ok=False, session=session, error=f"contained launch failed: {exc}")
        peak: int | None = None
        stop = threading.Event()
        seen: list[str] = []
        try:
            watcher = threading.Thread(
                target=dialog_policy.watch, args=(proc.pid, stop, seen), daemon=True
            )
            watcher.start()
        except Exception as exc:
            stop.set()
            try:
                _kill(proc)
            finally:
                if job is not None:
                    job.close()
            return RunResult(
                ok=False,
                data={"clean": False, "check_complete": False},
                session=session,
                returncode=proc.returncode,
                error=f"observer startup failed: {exc}",
            )

        # The result file is the completion signal: xEdit's own -autoexit is not
        # reliable when the script aborts the per-record loop, so we close it.
        timed_out = False
        aborted = False
        normal_close_requested = False
        forced_close = False
        dialogs: list[str] = []
        deadline = started + timeout
        try:
            while True:
                jobs.checkpoint()
                if observed is not None:
                    observed.poll()
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                if proc.poll() is not None:
                    break
                # Export-create mode: the sentinel means FileWriteToStream has
                # already flushed the patch bytes. Stop the watcher before
                # -autoexit can raise its save-selection dialog, then leave.
                # The file shows up before it is complete: killing the engine
                # at that point would truncate a valid report.
                if kill_after_sentinel and out_json.is_file():
                    stop.set()
                    watcher.join(timeout=2)
                    grace = min(deadline, time.monotonic() + RESULT_GRACE)
                    while (
                        not _complete(out_json, run_id)
                        and proc.poll() is None
                        and time.monotonic() < grace
                    ):
                        time.sleep(0.05)
                    timed_out = time.monotonic() >= deadline
                    break
                if _settled(out_json):
                    # Settlement includes a wait; completion must still meet
                    # the execution deadline after that wait.
                    timed_out = time.monotonic() >= deadline
                    break
                # El motor puede quedar abierto si el script falla al compilar.
                # Ante un diálogo inesperado se interrumpe sin pulsar ningún botón.
                if any(event.startswith("fatal:") for event in list(seen)):
                    aborted = True
                    break
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                time.sleep(0.05 if kill_after_sentinel else 0.25)

            if timed_out or not out_json.is_file():
                try:
                    dialogs = win32gui.dialog_text(proc.pid)
                except Exception:
                    dialogs = []
        finally:
            # Let xEdit persist its native log before using the kill fallback.
            # Keep the watcher active: any save/error/unknown modal invalidates
            # the run and will never be accepted to finish the shutdown.
            try:
                if (
                    not kill_after_sentinel
                    and proc.poll() is None
                    and out_json.is_file()
                    and not timed_out
                    and not any(e.startswith("fatal:") for e in seen)
                ):
                    normal_close_requested = win32gui.request_main_close(proc.pid)
                    close_deadline = time.monotonic() + 3
                    while proc.poll() is None and time.monotonic() < close_deadline:
                        if any(e.startswith("fatal:") for e in seen):
                            break
                        time.sleep(0.05)
            except Exception as exc:
                seen.append(f"fatal: shutdown observation failed: {exc}")
            stop.set()
            try:
                if proc.poll() is None:
                    forced_close = True
                    _kill(proc)
            finally:
                if job is not None:
                    peak = job.close()  # terminates anything still inside the job
                    jobs.observe_peak(peak)
            watcher.join(timeout=2)
            if watcher.is_alive():
                seen.append("fatal: dialog watcher did not terminate")
            if proc.poll() is None:
                try:
                    proc.wait(timeout=5)
                except Exception:
                    warnings.append(
                        f"xEdit pid {proc.pid} did not terminate; it may still hold plugin locks"
                    )
        duration = time.monotonic() - started
        dialogs = seen + dialogs

        log_text = _read(log)
        got_result = out_json.is_file()
        data: dict = {}
        for attempt in range(3):
            if not out_json.is_file():
                break
            try:
                parsed = json.loads(out_json.read_text(encoding="utf-8-sig"))
                data = (
                    parsed
                    if isinstance(parsed, dict)
                    else {"ok": False, "errors": ["result.json is not an object"]}
                )
                for key in ("errors", "warnings"):
                    if key in data and (
                        not isinstance(data[key], list)
                        or not all(isinstance(item, str) for item in data[key])
                    ):
                        data = {"ok": False, "errors": [f"result.json: invalid {key}"]}
                        break
                if not isinstance(data.get("ok"), bool) and not data.get("errors"):
                    data = {"ok": False, "errors": ["result.json: invalid ok"]}
                break
            except (ValueError, OSError, RecursionError) as exc:
                if attempt == 2:
                    data = {"ok": False, "errors": [f"unreadable result.json: {exc}"]}
                else:
                    time.sleep(0.4)

        sentinel_ok = data.get("run_id") == run_id and data.get("done") is True
        data["shutdown"] = {
            "normal_close_requested": normal_close_requested,
            "forced": forced_close,
            "native_log_present": bool(log_text),
        }
        if not log_text and not kill_after_sentinel:
            data["ok"] = False
            data.setdefault("errors", []).append("native log missing; audit incomplete")
        if forced_close and not kill_after_sentinel:
            data["ok"] = False
            data["clean"] = False
            data["check_complete"] = False
            data.setdefault("errors", []).append("forced shutdown; audit incomplete")
        if proc.returncode != 0 and not kill_after_sentinel:
            data["ok"] = False
            data["clean"] = False
            data["check_complete"] = False
            data.setdefault("errors", []).append(
                f"abnormal or unconfirmed engine exit: {proc.returncode}; audit incomplete"
            )
        if got_result and data and not sentinel_ok and not data.get("errors"):
            data["ok"] = False
            data["errors"] = [
                "result.json is not a completed result of this run (run_id/done sentinel missing)"
            ]

        run_ok = (
            bool(data)
            and data.get("ok") is True
            and not data.get("errors")
            and sentinel_ok
            and not timed_out
            # En modo kill los fatals posteriores al sentinel son esperados (el
            # diálogo de guardado de -autoexit); los previos abortan por
            # "audit aborted" más abajo, sin result.json completo.
            and (kill_after_sentinel or not any(event.startswith("fatal:") for event in seen))
        )

        if type(peak) is int and peak > 0:
            data["peak_job_memory_bytes"] = peak
        if not run_ok:
            data["ok"] = False
        if seen and isinstance(data, dict):
            data.setdefault("dialogs", list(seen))
        if warnings:
            data.setdefault("warnings", []).extend(warnings)

        if timed_out:
            return RunResult(
                ok=False,
                data=data,
                log=log_text,
                duration=duration,
                session=session,
                returncode=proc.returncode,
                error=f"timeout after {timeout}s (process killed)"
                + (f"; dialogs: {dialogs}" if dialogs else ""),
            )
        if not got_result:
            reason = "xEdit produced no result.json (script failed to compile or run)"
            if aborted:
                reason = "audit aborted by dialog policy (dialog left untouched)"
            return RunResult(
                ok=False,
                data=data,
                log=log_text,
                duration=duration,
                session=session,
                returncode=proc.returncode,
                error=reason + (f"; dialogs: {dialogs}" if dialogs else ""),
            )
        return RunResult(
            ok=run_ok and not data.get("errors"),
            data=data,
            log=log_text,
            duration=duration,
            session=session,
            returncode=proc.returncode,
            error=(
                "audit aborted: " + "; ".join(event for event in seen if event.startswith("fatal:"))
            )
            if any(event.startswith("fatal:") for event in seen) and not kill_after_sentinel
            else None,
        )

    def _launch(
        self, cmd: list[str], warnings: list[str]
    ) -> tuple[subprocess.Popen, procs.KillOnCloseJob | None]:
        """Start xEdit inside a kill-on-close Job Object (the only Popen here)."""
        job = procs.KillOnCloseJob()
        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(self.cfg.xedit_exe.parent),
                env={**os.environ, **self.cfg.environment()},
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                startupinfo=_minimized(),
                creationflags=procs.CREATE_SUSPENDED,
            )
            job.assign(proc.pid)
            procs.resume_primary_thread(proc.pid)
        except BaseException:
            if proc is not None:
                _kill(proc)
            job.close()
            raise
        return proc, job


def _minimized() -> subprocess.STARTUPINFO | None:
    if os.name != "nt":
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 6  # SW_MINIMIZE
    return info


def _kill(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
        proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _complete(path: Path, run_id: str) -> bool:
    """El informe ya se puede leer entero y lleva la marca final de esta sesión."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("run_id") == run_id and data.get("done") is True


def _settled(path: Path) -> bool:
    """True once the file exists and its size stopped changing."""
    try:
        if not path.is_file():
            return False
        size = path.stat().st_size
        if size <= 0:
            return False
        time.sleep(0.3)
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


def _read(path: Path) -> str:
    if not path.is_file():
        return ""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")
