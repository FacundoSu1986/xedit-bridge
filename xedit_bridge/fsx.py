"""Operaciones sobre archivos propios de una instalación Windows."""

import hashlib
import json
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
        if getattr(state, "st_file_attributes", 0) & 0x400:
            raise IntegrityChanged(f"Reparse point: {part}")


def signature(path: Path) -> list[int]:
    state = path.stat()
    return [state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_nlink]
