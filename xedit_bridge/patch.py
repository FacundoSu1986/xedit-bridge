"""Fase 4: exportar la propuesta aprobada como ESP validado (CLI local).

Este flujo de propuestas se invoca desde ``bridge.py export``. El MCP usa
la revisión y confirmación de ``review.py`` y comparte la copia de trabajo
y la publicación. La exportación local verifica cinco etapas:

1. revalidar la aprobación (hash) y las entradas del snapshot (solo lectura);
2. crear el ESP en una sesión propia con ``FileWriteToStream`` y kill controlado;
3. segunda sesión con el mismo orden y el parche al final: gana, incluye
   exactamente los registros previstos y los campos ajenos no cambian;
4. ``CheckForErrors`` completo sobre el parche (cero errores + fuentes íntegras);
5. publicar en la carpeta elegida con operación que falla si el nombre existe.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
from collections import Counter
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

from . import admission, fsx, labgate, locks, native, pascal
from . import proposal as proposal_mod
from .config import Config, Profile
from .localization import MISSING_TEXT
from .ops import parse_ident
from .runner import Bridge

PATCH_MAX_NODES = 5000
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\- ]{0,63}\.esp")


def _stage(report: dict[str, Any], name: str, ok: bool, **extra: Any) -> None:
    """Record a stage result, merging into a stage already present.

    The verify stage is staged twice -- right after its session runs
    (session/duration evidence) and again once every check passed -- and the
    second call must not drop the first one's evidence.
    """
    stages = report.setdefault("stages", {})
    stages[name] = {**stages.get(name, {}), "ok": ok, **extra}


def _fail(report: dict[str, Any], stage: str, message: str) -> dict[str, Any]:
    report["ok"] = False
    report.setdefault("errors", []).append(f"{stage}: {message}")
    _stage(report, stage, False, error=message)
    return report


def _finish(report: dict[str, Any], patch_root: Path) -> dict[str, Any]:
    try:
        labgate.write(patch_root / "report.json", report)
    except OSError:
        pass
    return report


def _same_value(got: Any, want: str) -> bool:
    """Engine strings compare numerically when both sides are numbers."""
    if got is None:
        return False
    text = str(got).strip()
    if text == want:
        return True
    try:
        return float(text) == float(want)
    except ValueError:
        return False


def lost_text(nodes: list[dict]) -> str:
    """Un texto sin resolver copiado al parche se vería en el juego como nombre del objeto."""
    for node in nodes:
        if str(node.get("v", "")).startswith(MISSING_TEXT):
            return (
                f"the game text of {node.get('p')!r} is not available, so the patch would store "
                "an error message as the text. Capture the snapshot again with the right "
                "--language, and check that the plugin's Strings files are installed"
            )
    return ""


def _path_segments(path: str, root_file: str) -> tuple[str, ...]:
    segs = tuple(seg.strip().lower() for seg in str(path).split("\\") if seg.strip())
    if segs and segs[0] == root_file.lower():
        segs = segs[1:]
    return segs


_LSTRING_ERROR = re.compile(r'\s*"<Error: No strings file for lstring ID [0-9A-Fa-f]+>"')
_REF_LABEL = re.compile(r'^(?P<head>.*?)\s*"[^"]*"\s*(?P<tail>\[[^\]]+\])$')


def _normalize_value(value: str) -> str:
    """Drop the localized display label of a reference; keep EDID + FormID.

    ``GetEditValue`` renders a FormID reference as ``EDID "label" [SIG:XXXXXXXX]``
    and resolves ``label`` through the .STRINGS files of the context it is read
    in. The snapshot carries plugins only (no ``Strings/`` folder): the original
    USSEP version resolves the real name from USSEP's own non-localized
    overrides, while the patch -- whose only master is the localized
    Skyrim.esm -- emits ``<Error: No strings file for lstring ID ...>``. The
    serialized content is identical (labels are never written to the plugin):
    identity lives in the EDID and the FormID, so only the label is dropped.
    """
    out = _LSTRING_ERROR.sub("", value)
    match = _REF_LABEL.match(out)
    if match:
        out = f"{match.group('head').rstrip()} {match.group('tail')}"
    return " ".join(out.split())


def _untouched_pairs(nodes: list[dict], root_file: str, decision_paths: list[str]) -> list[tuple]:
    """Comparable (path, name, value) triples minus the fields we meant to change.

    The record header's ``Version Control Info`` bytes are xEdit bookkeeping
    that a fresh write legitimately rewrites; they are not mod content, so they
    are excluded (and named as such in the report). Decision paths are verified
    separately against the chosen values, so they are excluded here too. Values
    are normalized with :func:`_normalize_value` so localized reference labels
    cannot produce false positives across string-resolution contexts.
    """
    decision_segs = [
        tuple(seg.strip().lower() for seg in path.split("\\") if seg.strip())
        for path in decision_paths
    ]
    pairs: list[tuple] = []
    for node in nodes:
        segs = _path_segments(str(node.get("p", "")), root_file)
        if not segs:
            continue
        if any("version control info" in seg for seg in segs):
            continue
        if any(len(segs) >= len(dp) and segs[-len(dp) :] == dp for dp in decision_segs):
            continue
        pairs.append((segs, str(node.get("n", "")), _normalize_value(str(node.get("v", "")))))
    return sorted(pairs)


def _tree_diffs(patch_pairs: list[tuple], orig_pairs: list[tuple], limit: int = 5) -> list[str]:
    extra = Counter(patch_pairs) - Counter(orig_pairs)
    missing = Counter(orig_pairs) - Counter(patch_pairs)
    samples: list[str] = []
    for segs, name, value in list(extra.elements())[:limit]:
        samples.append(f"patch has {name!r}={value!r} at {' / '.join(segs)}")
    for segs, name, value in list(missing.elements())[:limit]:
        samples.append(f"original had {name!r}={value!r} at {' / '.join(segs)}")
    return samples


class Staging:
    """Copia privada y de solo lectura del orden de carga, para una sola exportación.

    El motor, el control de integridad y el parche trabajan sobre esta carpeta y nunca
    sobre el snapshot. Puede ocupar varios GB, por eso se retira al terminar.
    """

    def __init__(self, prof: Profile, root: Path) -> None:
        self.data = root / "Data"
        self.base = prof
        self.order = list(prof.load_order or [])
        self.masters = dict(prof.masters or {})
        fsx.physical(self.data)
        # Una carpeta preexistente nunca se retira al fallar la reserva.
        self.data.mkdir(parents=True, exist_ok=False)
        try:
            with locks.exclusive(prof.data_path):
                self.entries = {name: self._copy(name, prof.entries[name]) for name in self.order}
                if prof.strings:
                    (self.data / labgate.STRINGS).mkdir()
                self.strings = {
                    n: self._copy(f"{labgate.STRINGS}/{n}", entry)
                    for n, entry in prof.strings.items()
                }
        except BaseException as error:
            # El constructor aún no devolvió el objeto al llamador.
            try:
                fsx.remove_tree(self.data)
            except (OSError, fsx.IntegrityChanged) as exc:
                error.add_note(f"No se pudo retirar la copia incompleta: {exc}")
            raise

    def _copy(self, name: str, expected: dict) -> dict:
        return self._clone(self.base.data_path / name, self.data / name, expected)

    @staticmethod
    def _clone(source: Path, target: Path, expected: dict) -> dict:
        """Contrastar la copia con el manifiesto antes de aceptarla como insumo."""
        fsx.physical(source)
        fsx.physical(target)
        before = fsx.signature(source)
        if before != expected["identity_size_mtime_links"] or before[-1] != 1:
            raise labgate.IntegrityChanged(f"Cambió el origen de {source.name}")
        with source.open("rb") as reader, target.open("xb") as writer:
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        os.utime(target, ns=(source.stat().st_atime_ns, before[3]))
        os.chmod(target, stat.S_IREAD)
        copied = labgate.capture(target)
        if fsx.signature(source) != before or copied["sha256"] != expected["sha256"]:
            raise labgate.IntegrityChanged(
                f"La copia difiere del archivo verificado: {source.name}"
            )
        return copied

    def add(self, source: Path, name: str) -> list[str]:
        """Sumar el parche recién creado al final del orden. Devuelve sus masters."""
        if name.lower() in {n.lower() for n in self.order}:
            raise labgate.IntegrityChanged(f"El nuevo archivo ya existe en la captura: {name}")
        target = self.data / name
        fsx.physical(source)
        fsx.physical(target)
        if target.exists():
            # SSEEdit puede dejar un archivo nuevo con el nombre reservado.
            fsx.unlink_copy(target, target.lstat())
        entry = self._clone(source, target, labgate.capture(source))
        parents = admission.masters(target)
        known = {n.lower(): n for n in self.order}
        missing = [n for n in parents if n.lower() not in known]
        if missing:
            raise ValueError(f"the patch needs plugins outside the load order: {missing}")
        self.masters[name] = [known[n.lower()] for n in parents]
        self.entries[name] = entry
        self.order.append(name)
        return self.masters[name]

    def profile(self) -> Profile:
        """Perfil actual: el objetivo es siempre el último plugin del orden."""
        return Profile(
            self.order[-1],
            self.data,
            list(self.order),
            dict(self.entries),
            snapshot_id=self.base.snapshot_id,
            load_order=list(self.order),
            masters=dict(self.masters),
            strings=dict(self.strings),
            language=self.base.language,
            missing_strings=list(self.base.missing_strings),
        )

    def discard(self) -> None:
        try:
            fsx.remove_tree(self.data)
        except (OSError, fsx.IntegrityChanged):
            pass  # 'clean' lo vuelve a intentar.


def publish(source: Path, destination: Path, sha256: str, *, replace: bool = False) -> None:
    """Copiar a un temporal, comprobar y recién entonces darle el nombre definitivo.

    La carpeta de salida puede ser un mod activo de MO2: nunca debe verse un ESP a medias.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    fsx.physical(destination)
    temporary = destination.with_name(f"{destination.name}.{uuid4().hex}.tmp")
    try:
        with source.open("rb") as reader, temporary.open("xb") as writer:
            shutil.copyfileobj(reader, writer)
            writer.flush()
            os.fsync(writer.fileno())
        if fsx.sha(temporary) != sha256:
            raise labgate.IntegrityChanged("published bytes differ from the verified copy")
        if replace:
            os.replace(temporary, destination)
        else:
            # Falla si el nombre existe, también con dos exportaciones a la vez.
            _exclusive_rename(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def _exclusive_rename(temporary: Path, destination: Path) -> None:
    if os.name == "nt":
        os.rename(temporary, destination)  # Windows nunca reemplaza un archivo existente.
    else:
        os.link(temporary, destination)


def export(
    cfg: Config,
    output_dir: Path,
    proposal_id: str | None = None,
    name: str | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """Export the approved proposal as a validated ESP (Fase 4, CLI only).

    Returns a report dict; ``report["ok"]`` is False on any failed stage.
    Validation problems (missing approval, changed inputs, existing
    destination) are reported the same way instead of raising, so the CLI
    always has one shape to print.
    """
    report: dict[str, Any] = {
        "ok": False,
        "authority": "xedit-bridge/patch.py",
        "proposal_id": proposal_id,
        "errors": [],
        "stages": {},
    }
    run_id = uuid4().hex[:16]
    patch_root = cfg.work_dir / "patches" / run_id
    patch_root.mkdir(parents=True, exist_ok=False)
    staged: list[Staging] = []
    with locks.exclusive(patch_root):
        try:
            return _export(cfg, output_dir, proposal_id, name, timeout, report, patch_root, staged)
        finally:
            for staging in staged:
                staging.discard()


def _export(
    cfg: Config,
    output_dir: Path,
    proposal_id: str | None,
    name: str | None,
    timeout: int | None,
    report: dict[str, Any],
    patch_root: Path,
    staged: list[Staging],
) -> dict[str, Any]:
    # ---- 1. preflight: aprobación e insumos --------------------------------
    try:
        prop = proposal_mod.load(cfg, proposal_id)
    except ValueError as exc:
        return _finish(_fail(report, "inputs", str(exc)), patch_root)
    report["proposal_id"] = prop.get("proposal_id")
    report["proposal_hash"] = prop.get("hash")
    report["snapshot_id"] = prop.get("snapshot_id")

    if prop.get("status") != "approved":
        return _finish(
            _fail(
                report,
                "inputs",
                "proposal is not approved; run 'bridge.py proposal --approve' first",
            ),
            patch_root,
        )
    if proposal_mod.hash_of(prop) != prop.get("hash"):
        return _finish(
            _fail(
                report,
                "inputs",
                "proposal hash no longer matches; the human decision would not cover it",
            ),
            patch_root,
        )
    if prop.get("empty_patch") or int(prop.get("changes") or 0) < 1:
        return _finish(
            _fail(report, "inputs", "proposal would produce an empty patch; nothing to export"),
            patch_root,
        )
    if not prop.get("snapshot_id"):
        return _finish(
            _fail(report, "inputs", "export requires a proposal built on a snapshot"),
            patch_root,
        )

    patch_name = name or f"XBProposal_{str(prop['proposal_id'])[:8]}.esp"
    if not _NAME_RE.fullmatch(patch_name):
        return _finish(
            _fail(report, "inputs", f"invalid patch name {patch_name!r} (expected <name>.esp)"),
            patch_root,
        )

    try:
        labgate.check_product(cfg)
        prof = admission.snapshot_for(cfg, str(prop["snapshot_id"]))
        labgate.check_admitted(cfg, prof)  # todas las entradas: solo lectura + sha
    except (ValueError, OSError, RuntimeError, labgate.IntegrityChanged) as exc:
        return _finish(_fail(report, "inputs", str(exc)), patch_root)

    if patch_name.lower() in {p.lower() for p in (prof.load_order or [])}:
        return _finish(
            _fail(report, "inputs", f"patch name {patch_name!r} collides with the load order"),
            patch_root,
        )
    prop_order = [str(p).lower() for p in (prop.get("load_order") or [])]
    if prop_order and prop_order != [p.lower() for p in (prof.load_order or [])]:
        return _finish(
            _fail(
                report,
                "inputs",
                "load order changed since the proposal was built; the approval no longer applies",
            ),
            patch_root,
        )
    _stage(report, "inputs", True, files_verified=len(prof.entries))

    record = prop.get("record") or {}
    decisions = [(str(d["path"]), str(d["chosen_value"])) for d in prop.get("decisions") or []]
    lookup_file, lookup_kind, lookup_value = parse_ident(str(record.get("ident") or ""), None)
    lookup_file = lookup_file or prof.target

    try:
        staging = Staging(prof, patch_root)
        staged.append(staging)
    except (OSError, labgate.IntegrityChanged) as exc:
        return _finish(_fail(report, "inputs", f"staging build failed: {exc}"), patch_root)

    bridge = Bridge(cfg)
    gate_a = partial(labgate.patch_transaction, allowed_new={patch_name})
    gate_b = partial(labgate.patch_transaction, allowed_new=())

    # ---- 2. sesión A: crear el ESP con FileWriteToStream --------------------
    out_path = patch_root / "written.esp"
    body_a = pascal.body_patch_create(
        patch_name,
        str(out_path),
        str(lookup_file),
        str(lookup_kind),
        str(lookup_value),
        str(record.get("master_file") or ""),
        decisions,
    )
    profile_a = staging.profile()
    try:
        res_a = bridge.run(
            body_a, profile_a, timeout=timeout, gate=gate_a, kill_after_sentinel=True
        )
    except labgate.IntegrityChanged as exc:
        return _finish(_fail(report, "create", str(exc)), patch_root)
    _stage(
        report,
        "create",
        res_a.ok,
        session=str(res_a.session or ""),
        duration_s=round(res_a.duration, 3),
        patch_name=patch_name,
    )
    if not res_a.ok:
        report["errors"].extend(f"create: {e}" for e in res_a.errors)
        return _finish(report, patch_root)
    if not out_path.is_file() or out_path.stat().st_size == 0:
        return _finish(
            _fail(report, "create", "engine reported success but wrote no bytes"), patch_root
        )

    # El parche queda en el staging como un insumo más (solo lectura).
    try:
        staging.add(out_path, patch_name)
    except (OSError, ValueError, labgate.IntegrityChanged) as exc:
        return _finish(_fail(report, "create", f"unusable patch: {exc}"), patch_root)
    profile_b = staging.profile()

    # ---- 3. sesión B: el parche gana y nada más cambia ----------------------
    body_b = pascal.body_patch_verify(
        patch_name,
        str(lookup_file),
        str(lookup_kind),
        str(lookup_value),
        str(record.get("master_file") or ""),
        str(record.get("winner_file") or ""),
        decisions,
        max_nodes=PATCH_MAX_NODES,
    )
    try:
        res_b = bridge.run(body_b, profile_b, timeout=timeout, gate=gate_b)
    except labgate.IntegrityChanged as exc:
        return _finish(_fail(report, "verify", str(exc)), patch_root)
    vdata = res_b.data if isinstance(res_b.data, dict) else {}
    _stage(
        report,
        "verify",
        res_b.ok,
        session=str(res_b.session or ""),
        duration_s=round(res_b.duration, 3),
    )
    if not res_b.ok:
        report["errors"].extend(f"verify: {e}" for e in res_b.errors)
        return _finish(report, patch_root)

    if vdata.get("patch_wins") is not True:
        return _finish(
            _fail(
                report, "verify", "the patch's copy is not the winning version in its own session"
            ),
            patch_root,
        )
    if int(vdata.get("patch_record_count") or 0) != 1:
        return _finish(
            _fail(
                report,
                "verify",
                f"patch must hold exactly the 1 planned record, "
                f"got {vdata.get('patch_record_count')!r}",
            ),
            patch_root,
        )
    if vdata.get("has_base_master") is not True:
        return _finish(
            _fail(report, "verify", "patch is missing the record's base master"), patch_root
        )

    value_check = vdata.get("value_check") or []
    values = value_check[0] if value_check and isinstance(value_check[0], dict) else {}
    for path, chosen in decisions:
        if not _same_value(values.get(path), chosen):
            return _finish(
                _fail(
                    report,
                    "verify",
                    f"field {path!r} reads back {values.get(path)!r}, expected {chosen!r}",
                ),
                patch_root,
            )

    patch_nodes = int(vdata.get("patch_nodes") or 0)
    orig_nodes = int(vdata.get("orig_nodes") or 0)
    if patch_nodes >= PATCH_MAX_NODES or orig_nodes >= PATCH_MAX_NODES:
        return _finish(
            _fail(
                report,
                "verify",
                f"element trees truncated at {PATCH_MAX_NODES} nodes; untouched fields "
                "cannot be verified",
            ),
            patch_root,
        )
    patch_pairs = _untouched_pairs(
        vdata.get("patch_tree") or [], patch_name, [p for p, _ in decisions]
    )
    orig_pairs = _untouched_pairs(
        vdata.get("orig_tree") or [],
        str(record.get("winner_file") or ""),
        [p for p, _ in decisions],
    )
    lost = lost_text(vdata.get("patch_tree") or [])
    if lost:
        return _finish(_fail(report, "verify", lost), patch_root)
    diffs = _tree_diffs(patch_pairs, orig_pairs)
    if diffs:
        return _finish(
            _fail(
                report,
                "verify",
                "untouched elements differ from the original winner: " + "; ".join(diffs),
            ),
            patch_root,
        )
    _stage(
        report,
        "verify",
        True,
        patch_wins=True,
        decisions_checked=len(decisions),
        untouched_nodes=len(patch_pairs),
        masters=[m.get("name") for m in vdata.get("patch_masters") or [] if isinstance(m, dict)],
    )

    # ---- 4. CheckForErrors sobre el parche ----------------------------------
    try:
        res_n = native.check(
            bridge, profile_b, patch_name, max_errors=500, timeout=timeout, gate=gate_b
        )
    except (ValueError, OSError, RuntimeError, labgate.IntegrityChanged) as exc:
        return _finish(_fail(report, "native_check", str(exc)), patch_root)
    ndata = res_n.data if isinstance(res_n.data, dict) else {}
    native_ok = (
        res_n.ok
        and ndata.get("clean") is True
        and ndata.get("check_complete") is True
        and ndata.get("prospective_integrity") == "PASS"
    )
    _stage(
        report,
        "native_check",
        native_ok,
        session=str(res_n.session or ""),
        duration_s=round(res_n.duration, 3),
        authority=ndata.get("authority"),
        clean=ndata.get("clean"),
        check_complete=ndata.get("check_complete"),
        prospective_integrity=ndata.get("prospective_integrity"),
        records=ndata.get("records"),
    )
    if not native_ok:
        report["errors"].extend(
            f"native_check: {e}" for e in res_n.errors or ["incomplete or failing CheckForErrors"]
        )
        return _finish(report, patch_root)

    # ---- 5. publicación exclusiva ------------------------------------------
    destination = output_dir / patch_name
    published_sha = staging.entries[patch_name]["sha256"]
    try:
        publish(staging.data / patch_name, destination, published_sha)
    except FileExistsError:
        return _finish(
            _fail(report, "publish", f"destination already exists: {destination}"),
            patch_root,
        )
    except (OSError, labgate.IntegrityChanged) as exc:
        return _finish(
            _fail(report, "publish", f"{exc}; destination left unpublished, retry allowed"),
            patch_root,
        )

    masters = [m.get("name") for m in vdata.get("patch_masters") or [] if isinstance(m, dict)]
    report["patch"] = {
        "name": patch_name,
        "sha256": published_sha,
        "bytes": destination.stat().st_size,
        "masters": masters,
        "required_load_order": list(prof.load_order or []) + [patch_name],
        "records": 1,
    }
    _stage(
        report, "publish", True, path=str(destination), report_path=str(patch_root / "report.json")
    )
    report["ok"] = True
    return _finish(report, patch_root)
