"""Official CheckForErrors authority. No Pascal, edits or automatic dialog actions."""

import hashlib
import re
import threading
import time
from pathlib import Path

from . import admission, jobs, labgate, locks, runner, win32gui

AUTHORITY = "SSEEdit-native-CheckForErrors"
LOG_LIMIT = 3 * 1024 * 1024


def read_log(path, limit=LOG_LIMIT):
    """At most limit+1 bytes: a log over the validated limit is refused by parse_log without loading it whole (1.0.5)."""
    try:
        with Path(path).open("rb") as stream:
            return stream.read(limit + 1)
    except FileNotFoundError:
        return b""


OWNER = re.compile(r"^(.*?)\s*\[([A-Z0-9_]{4}):([0-9A-Fa-f]{8})\](?:\s+\(.*\))?$")
# Only these three extra check-block shapes are admitted (observed in real 4.1.5f logs); anything else
# inside the check block still fails closed. Each one must name the audited target.
HEARTBEAT = re.compile(
    r"still checking for Errors in \[[^\]]+\] (.+)"
)  # UI timer progress, not traversal output
UNUSED_DATA = re.compile(r"<Warning: Unused data in:\s+\\ \[[^\]]+\] (.+?) \\ (.+)>")
CONTAINED = re.compile(
    r"Contained subrecords:(?: [A-Za-z0-9_]{1,4})*"
)  # only right after 'Errors were found in:'
RECORD_ID = re.compile(r"\[([A-Z0-9_]{4}):([0-9A-Fa-f]{8})\]")
CORE = list(admission.CORE)


def owner_of(text):
    match = OWNER.fullmatch(text.strip())
    if not match:
        return {"formid": None, "signature": None, "record_name": None}
    name, sig, formid = match.groups()
    result = {"formid": formid.upper(), "signature": sig, "record_name": name}
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        result["editor_id"] = name
    if formid.upper().startswith("FE"):
        # FE + índice ESL (12 bits) + objeto (12 bits). El registro puede ser un override
        # de un master, por lo que se conserva también el FormID de carga completo.
        result.update(
            local_id=formid[-3:].upper().zfill(6),
            local_id_source="low 12 bits of explicit light load-order FormID",
        )
    else:
        result.update(
            local_id=formid[2:].upper(),
            local_id_source="derived from explicit non-light load-order FormID",
        )
    return result


def parse_log(
    raw,
    target,
    exit_code,
    max_errors=500,
    timed_out=False,
    fatal=None,
    forced=False,
    expected_plugins=None,
):
    """Strict scoped protocol over retained raw bytes; counters are not authority alone."""
    failures = []
    fatal = list(fatal or [])
    if not raw:
        failures.append("native log missing")
    if len(raw) >= LOG_LIMIT:
        failures.append("native log at or above unvalidated 3 MiB limit")
    # U+FFFD solo puede proceder de un byte indefinido en esta página de códigos.
    # La huella y la longitud se calculan siempre sobre el log original.
    text = raw.decode("cp1252", errors="replace")
    diagnostics: list[dict] = []
    warnings = []
    findings = []
    load_diagnostics = []
    pending: list[dict] = []
    owner = owner_of("")
    phase = "load"
    starts = []
    targets = []
    dones = []
    all_done = []
    load_done = []
    target_loaded = []
    counter = None
    processed = None
    check_lines = []
    dependency = False
    check_block = False
    loaded: dict[str, list[int]] = {}
    heartbeats = 0
    check_warnings = 0
    previous = None
    for number, line in enumerate(text.splitlines(), 1):
        message = re.sub(r"^\[\d[^\]]*\]\s*", "", line)
        s = message.strip()
        base = {
            "line": number,
            "phase": phase,
            "text": line,
            "message": message,
            "formid": None,
            "signature": None,
        }
        if "No strings file for lstring ID" in s:
            dependency = True
        if "Warning:" in s or "No strings file for lstring ID" in s:
            warnings.append(dict(base, kind="warning"))
        if s == f"Background Loader: [{target}] Processing completed":
            target_loaded.append(number)
        if s == "Background Loader: finished":
            load_done.append(number)
        loaded_match = re.fullmatch(r"Background Loader: \[(.+)\] Processing completed", s)
        if loaded_match:
            loaded.setdefault(loaded_match.group(1).lower(), []).append(number)
        if s == "Start: Checking for Errors":
            starts.append(number)
            phase = "check"
            check_block = True
        header = re.fullmatch(r"Checking for Errors in \[[^\]]+\] (.+)", s)
        if header:
            targets.append((number, header.group(1)))
            if header.group(1).lower() != target.lower():
                failures.append("native check selected a different target")
        done = re.fullmatch(
            r"Done: Checking for Errors, Processed Records: (\d+), Errors found: (\d+), Elapsed Time: .+",
            s,
        )
        if done:
            processed, counter = map(int, done.groups())
            dones.append(number)
            phase = "after"
        if s == "--= All Done =--":
            all_done.append(number)
        if check_block:
            check_lines.append(message)
        if done:
            check_block = False
        callback = s.removeprefix("Background Loader: ").lstrip("<")
        critical = (
            bool(
                re.match(
                    r"(?i)^(?:Error(?:\b|:)|Exception\b|Fatal\b|Aborted\b|An error occurr?ed\b)",
                    callback,
                )
            )
            or "Access violation at address" in s
        )
        structural = s.startswith("Error: record ") or s.startswith("Errors were found in:")
        beat = HEARTBEAT.fullmatch(s) if phase == "check" else None
        unused = UNUSED_DATA.fullmatch(s) if phase == "check" else None
        contained = (
            phase == "check"
            and bool(CONTAINED.fullmatch(s))
            and bool(diagnostics)
            and diagnostics[-1]["kind"] == "structural_context"
            and diagnostics[-1]["line"] == previous
        )
        # Un contexto estructural solo puede explicar el grupo de errores precedente.
        if pending and s and not (structural or beat):
            pending.clear()
        descriptive = ""
        if critical or structural:
            owner = owner_of("")
            kind = (
                "structural_error"
                if s.startswith("Error: record ")
                else "structural_context"
                if s.startswith("Errors were found in:")
                else "execution_error"
            )
            item = dict(base, kind=kind)
            diagnostics.append(item)
            if phase == "load":
                load_diagnostics.append(item)
            if kind == "structural_error":
                pending.append(item)
            if kind == "structural_context":
                supplied = owner_of(s.split(":", 1)[1])
                item.update(supplied)
                for earlier in pending:
                    earlier.update(supplied)
                pending.clear()
        elif beat:
            # Emitted by a timer while long checks run; the current record owner is unaffected.
            heartbeats += 1
            if beat.group(1).lower() != target.lower():
                failures.append(f"native heartbeat names a different target at line {number}")
        elif unused:
            # Un aviso puede referirse a otro registro.
            owner = owner_of("")
            if unused.group(1).lower() != target.lower():
                failures.append(f"native warning names a different plugin at line {number}")
            descriptive = unused.group(2)
            ids = RECORD_ID.findall(descriptive)
            if warnings and warnings[-1]["line"] == number:
                warnings[-1].update(
                    kind="check_unused_data",
                    signature=ids[-1][0] if ids else None,
                    formid=ids[-1][1].upper() if ids else None,
                )
            check_warnings += 1
        elif contained:
            diagnostics[-1]["contained_subrecords"] = s.split(":", 1)[1].split()
        elif phase == "check" and " -> " in s:
            # La descripción puede terminar en el FormID de la referencia errónea.
            descriptive = s
            path, description = s.split(" -> ", 1)
            findings.append(dict(base, **owner, path=path, description=description, plugin=target))
        elif phase == "check" and OWNER.fullmatch(s):
            owner = owner_of(s)
            descriptive = owner["record_name"]
        elif phase == "check" and s and s != "Start: Checking for Errors" and not header:
            owner = owner_of("")
            failures.append(f"unrecognized native check output at line {number}")
        elif phase == "load" and re.search(
            r"(?i)\b(?:failed|cannot load|could not load|missing master)\b", s
        ):
            item = dict(base, kind="load_error")
            load_diagnostics.append(item)
            diagnostics.append(item)
        if "\ufffd" in line:
            replacements = line.count("\ufffd")
            warnings.append(dict(base, kind="cp1252_replacement", replacements=replacements))
            # Solo se toleran sustituciones en datos descriptivos reconocidos. Una
            # línea de control dañada podría ocultar un fallo de carga o de ejecución.
            if descriptive.count("\ufffd") != replacements:
                failures.append(f"CP1252 decode failed in native protocol at line {number}")
        if s:
            previous = number
    ordered = (
        len(starts) == len(targets) == len(dones) == len(all_done) == 1
        and len(load_done) == 1
        and len(target_loaded) == 1
    )
    if ordered:
        ordered = (
            target_loaded[0] < load_done[0] < starts[0] < targets[0][0] < dones[0] < all_done[0]
        )
    traversal = bool(ordered and targets[0][1].lower() == target.lower())
    expected = list(dict.fromkeys(p.lower() for p in (expected_plugins or [*CORE, target])))
    if not load_done or any(
        len(loaded.get(p, [])) != 1 or loaded[p][0] >= load_done[0] for p in expected
    ):
        failures.append("selected plugin/master load completion missing or duplicated")
    # SSEEdit 4.1.5f enumera su módulo interno junto a los plugins físicos.
    if set(loaded) - {"skyrimse.exe"} != set(expected):
        failures.append("unexpected plugin set")
    if not traversal:
        failures.append("load/target/start/done/all-done protocol incomplete or inconsistent")
    if not re.search(r"4\.1\.5f[^\r\n]*starting session", text):
        failures.append("native session identity missing")
    # SSEEdit 4.1.5f limita su salida a 127 incluso con 130 registros erróneos.
    if counter is None or exit_code != min(counter, 127):
        failures.append(f"native exit/counter mismatch: {exit_code}/{counter}")
    if processed is None or processed < 1 or (counter is not None and counter > processed):
        failures.append("native processed/error record counters inconsistent")
    if diagnostics:
        failures.append("native structural/load/execution diagnostics present")
    # El motor cuenta registros, y cada registro puede tener varios campos con
    # errores. Un detalle sin dueño solo es inequívoco si hay un único registro.
    records = {finding["formid"] for finding in findings}
    if counter is not None and (len(records) != counter or (counter > 1 and None in records)):
        failures.append(f"native finding detail inconsistent with record counter ({counter})")
    if timed_out:
        failures.append("native timeout")
    if forced:
        failures.append("native forced termination")
    if fatal:
        failures.extend(fatal)
    truncated = len(findings) + len(diagnostics) > max_errors
    if truncated:
        failures.append("response diagnostics truncated; full raw log retained")
    complete = traversal and not failures
    return {
        "authority": AUTHORITY,
        "ok": bool(complete),
        "check_complete": bool(complete),
        "clean": bool(complete and counter == 0 and not findings),
        "native_traversal_finished": traversal,
        "native_counter_records": counter,
        "native_processed_records": processed,
        "expected_loaded_plugins": expected,
        "loaded_plugins": list(loaded),
        "error_count": len(findings),
        "errors_found": [x["path"] + " -> " + x["description"] for x in findings[:max_errors]],
        "findings": findings[:max_errors],
        "diagnostics": diagnostics[:max_errors],
        "load_diagnostics": load_diagnostics,
        "warnings": warnings,
        "check_warning_count": check_warnings,
        "native_heartbeats": heartbeats,
        "execution_failures": failures,
        "truncated": truncated,
        "raw_text": text,
        "log_encoding": "cp1252",
        "raw_log_sha256": hashlib.sha256(raw).hexdigest(),
        "raw_log_bytes": len(raw),
        "native_check_lines": check_lines,
        "dependency_localization_incomplete": dependency,
        "scope": {
            "target": target,
            "audits_all_loaded_masters": False,
            "general_mod_certification": False,
        },
    }


def _closure_for(profile, target):
    """Plugins que hacen falta para chequear ``target``, en el orden de la copia.

    El motor activa lo que recibe en la línea de comandos y chequea el último. Pasarle el
    orden completo superaba el límite de Windows (32 767 caracteres) con perfiles grandes
    y siempre chequeaba el último plugin, aunque se hubiera pedido otro.
    """
    if profile.masters is None:
        # Una admisión ya es el cierre exacto de su objetivo.
        if target != profile.plugins[-1]:
            raise ValueError(f"{target} is not the audited target of this admission")
        return list(profile.plugins)
    if target not in profile.masters:
        raise ValueError(f"plugin not in this profile's load order: {target}")
    needed = {name for name in profile.plugins if name.lower() in {c.lower() for c in CORE}}
    pending = [target]
    while pending:
        name = pending.pop()
        needed.add(name)
        pending.extend(parent for parent in profile.masters[name] if parent not in needed)
    return [name for name in profile.plugins if name in needed and name != target] + [target]


def check(bridge, profile, target, max_errors=500, timeout=None, gate=None):
    """Run ``-CheckForErrors`` against ``target`` (Fase 3).

    ``gate`` swaps the staging-integrity transaction for Fase 4 exports, whose
    staging Data lives under ``work/patches`` instead of the shared snapshot
    folder; it must expose the same ``__enter__``/``poll``/``__exit__``
    protocol as :func:`labgate.transaction`.
    """
    cfg = bridge.cfg
    mutex = locks.ProcessMutex(locks.name_for(profile.data_path))
    session = None
    data: dict = {"authority": AUTHORITY, "ok": False, "clean": False, "check_complete": False}
    proc = None
    job = None
    started = time.monotonic()
    text = ""
    watcher = None
    stop = threading.Event()
    events = []
    timed_out = False
    forced = False
    try:
        labgate.check_product(cfg)
        timeout = cfg.bound_timeout(timeout)
        bridge.acquire_data(mutex, timeout)
        selected = _closure_for(profile, target)
        session = bridge._prepare(profile, selected)
        with (gate or labgate.transaction)(cfg, profile, session / "integrity") as tx:
            log = session / "run.log"
            if log.exists():
                raise RuntimeError("Native log must be a fresh path")
            command = [
                str(cfg.xedit_exe),
                cfg.game_flag,
                "-CheckForErrors",
                "-autoload",
                "-NoAutoMarkModified",
                "-nobuildrefs",
                f"-P:{session / 'plugins.txt'}",
                f"-D:{profile.data_path}",
                f"-S:{session / 'scripts'}",
                f"-C:{session / 'cache'}",
                f"-B:{session / 'backups'}",
                f"-T:{session / 'temp'}",
                f"-M:{session / 'settings'}",
                f"-G:{session / 'saves'}",
                f"-I:{session / 'ini/game.ini'}",
                f"-R:{log}",
                *selected,
            ]
            labgate.write(session / "command.json", command)
            identity = {
                "engine_sha256": labgate.ENGINE_SHA,
                "code": cfg.identity,
                "target": target,
                "target_sha256": profile.entries[target]["sha256"],
                "Data": str(profile.data_path),
                "selected": selected,
                "admission_id": profile.data_path.parent.name,
            }
            labgate.write(session / "identity.json", identity)
            started = time.monotonic()
            proc, job = bridge._launch(command, [])

            def observe():
                while not stop.wait(0.1):
                    try:
                        for hwnd, cls, title in win32gui.windows(proc.pid):
                            if cls not in ("TfrmMain", "TApplication"):
                                events.append(
                                    f"fatal: native unexpected dialog {cls} {title!r}; untouched"
                                )
                                labgate.write(
                                    session / "windows.json",
                                    {
                                        "class": cls,
                                        "title": title,
                                        "children": win32gui.children(hwnd),
                                    },
                                )
                                return
                    except Exception as exc:
                        events.append("fatal: native dialog observation failed: " + str(exc))
                        return

            watcher = threading.Thread(target=observe, daemon=True)
            watcher.start()
            deadline = started + timeout
            try:
                while True:
                    jobs.checkpoint()
                    tx.poll()
                    if time.monotonic() >= deadline:
                        timed_out = True
                        break
                    if proc.poll() is not None:
                        break
                    if events:
                        break
                    time.sleep(0.05)
            finally:
                stop.set()
                if proc.poll() is None:
                    forced = True
                    runner._kill(proc)
                peak = job.close()
                jobs.observe_peak(peak)
                job = None
                watcher.join(timeout=2)
                if watcher.is_alive():
                    events.append("fatal: native observer did not terminate")
                if proc.poll() is None:
                    proc.wait(timeout=5)
            raw = read_log(log)
            data = parse_log(
                raw,
                target,
                proc.returncode,
                max_errors,
                timed_out,
                events,
                forced,
                expected_plugins=selected,
            )
            if type(peak) is int and peak > 0:
                data["peak_job_memory_bytes"] = peak
            text = data.pop("raw_text")
            data["shutdown"] = {
                "forced": forced,
                "native_log_present": bool(raw),
                "natural_exit": not forced and proc.returncode is not None,
            }
            data["run_id"] = session.name
            data["done"] = data["native_traversal_finished"]
            data["log_path"] = str(log)
            expected_path = (
                "Using Skyrim Special Edition Data Path: " + str(profile.data_path) + "\\"
            )
            if expected_path.lower().replace("/", "\\") not in text.lower().replace("/", "\\"):
                data.update(ok=False, clean=False, check_complete=False)
                data["execution_failures"].append("Native Data path confirmation missing")
        data["prospective_integrity"] = "PASS"
        labgate.write(session / "result.json", data)
        return runner.RunResult(
            ok=data["ok"],
            data=data,
            log=text,
            session=session,
            duration=time.monotonic() - started,
            returncode=proc.returncode,
            error="; ".join(data["execution_failures"]) if data["execution_failures"] else None,
        )
    except Exception as exc:
        data.update(ok=False, clean=False, check_complete=False)
        data.setdefault("execution_failures", []).append(str(exc))

        if session and not (session / "result.json").exists():
            labgate.write(session / "result.json", data)
        return runner.RunResult(
            ok=False,
            data=data,
            log=text,
            session=session,
            duration=time.monotonic() - started,
            returncode=proc.returncode if proc else None,
            error=str(exc),
        )
    finally:
        stop.set()
        if proc is not None and proc.poll() is None:
            runner._kill(proc)
        if job is not None:
            job.close()
        mutex.release()
