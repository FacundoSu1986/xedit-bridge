"""Operaciones sobre archivos propios de una instalación Windows."""

import hashlib
import json
import os
import stat
import uuid
from pathlib import Path


def read(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path: Path, value) -> None:
    path = Path(path)
    physical(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, indent=2, ensure_ascii=False)
        output.write("\n")


def replace(path: Path, value) -> None:
    """Reescritura atómica: un corte deja el archivo anterior o el nuevo, nunca uno a medias."""
    path = Path(path)
    physical(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        write(temporary, value)
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def sha(path: Path) -> str:
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class IntegrityChanged(RuntimeError):
    """Cambió un archivo, una carpeta o una condición de integridad."""


def physical(path: Path) -> None:
    # lstat también reconoce un enlace cuyo destino ya desapareció.
    for part in [path, *path.parents]:
        try:
            state = part.lstat()
        except FileNotFoundError:
            continue
        # st_file_attributes only exists on Windows; elsewhere there are no
        # reparse points to reject.
        if stat.S_ISLNK(state.st_mode) or getattr(state, "st_file_attributes", 0) & 0x400:
            raise IntegrityChanged(f"Reparse point: {part}")


def remove_tree(folder: Path) -> None:
    """Borrar una carpeta de trabajo propia, incluidas sus copias de solo lectura."""
    physical(folder)
    if not folder.exists():
        return
    for item in folder.iterdir():
        physical(item)
        if item.is_symlink():
            item.unlink()
        elif item.is_dir():
            remove_tree(item)
        else:
            item.chmod(stat.S_IWRITE | stat.S_IREAD)
            item.unlink()
    folder.rmdir()


def signature(path: Path) -> list[int]:
    state = path.stat()
    return [state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_nlink]
