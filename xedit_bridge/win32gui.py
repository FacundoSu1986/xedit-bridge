"""Minimal Win32 window helpers (ctypes only) to keep xEdit head-less.

xEdit is a VCL application: even with -autoload it can stop on the
``TfrmModuleSelect`` dialog. This module finds that window and posts a click on
its OK button, and it can also read the text of any dialog for diagnostics.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

user32 = ctypes.windll.user32

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
BM_CLICK = 0x00F5

MODULE_SELECT_CLASS = "TfrmModuleSelect"
ERROR_DIALOG_CLASS = "#32770"  # generic Win32 dialog used by VCL message boxes
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
IDOK = 1

#: Captions accepted as "confirm", so a localized Windows still works.
OK_LABELS = {
    "ok",
    "aceptar",
    "aplicar",
    "continuar",
    "continue",
    "yes",
    "si",
    "sí",
    "run",
    "ejecutar",
}


def _dialog_message(hwnd: int) -> str:
    parts = []
    for _ch, ccls, ctext in children(hwnd):
        if ccls in ("Static", "TLabel") and ctext.strip():
            parts.append(ctext.strip())
    return " / ".join(parts) if parts else _text(hwnd)


def dismiss_errors(pid: int) -> list[str]:
    """Close modal error boxes so a failed script does not block for minutes.

    The text is returned so the caller can surface the real cause instead of a
    generic timeout.
    """
    texts: list[str] = []
    for hwnd, cls, _title in windows(pid):
        if cls != ERROR_DIALOG_CLASS:
            continue
        texts.append(_dialog_message(hwnd))
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return texts


def _text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def windows(pid: int, visible_only: bool = True) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []

    def cb(hwnd, _):
        if _pid(hwnd) == pid and (not visible_only or user32.IsWindowVisible(hwnd)):
            found.append((hwnd, _class(hwnd), _text(hwnd)))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found


def request_main_close(pid: int) -> bool:
    """Request normal shutdown only on this PID's known main form, never modals."""
    for hwnd, cls, _title in windows(pid, visible_only=False):
        if cls == "TfrmMain":
            return bool(user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0))
    return False


def children(hwnd: int) -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []

    def cb(ch, _):
        found.append((ch, _class(ch), _text(ch)))
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    return found


def dialog_text(pid: int) -> list[str]:
    """Human readable dump of every visible window of the process."""
    out = []
    for hwnd, cls, title in windows(pid):
        if cls in ("TfrmMain", "TApplication"):
            continue
        out.append(f"{cls} :: {title}")
        for _ch, ccls, ctext in children(hwnd)[:20]:
            if ctext.strip():
                out.append(f"    {ccls}: {ctext}")
    return out


def client_rect_on_screen(hwnd: int) -> tuple[int, int, int, int] | tuple[()]:
    """Client area of *hwnd* in screen coordinates, or () on failure.

    Used to tell the dialog's own buttons from the window frame decorations
    (minimize/maximize/close), which UIA also reports as Button elements.
    """
    try:
        rect = wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return ()
        origin = wintypes.POINT(0, 0)
        if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            return ()
        return (
            origin.x,
            origin.y,
            origin.x + rect.right,
            origin.y + rect.bottom,
        )
    except Exception:
        return ()


def press_button(hwnd: int, labels: set[str]) -> str | None:
    """BM_CLICK the first child button whose caption is in *labels*.

    Returns the caption that was pressed, or None. Works for any VCL form, not
    just the module-selection dialog.
    """
    for ch, ccls, ctext in children(hwnd):
        label = ctext.replace("&", "").strip().lower()
        if ccls in ("TButton", "Button") and label in labels:
            user32.PostMessageW(ch, BM_CLICK, 0, 0)
            return ctext
    return None


def click_ok(pid: int) -> bool:
    """Press OK on xEdit's module-selection dialog (ctypes fallback).

    Used only when UI Automation is not available; the label set covers a
    localized Windows ("Aceptar") instead of hardcoding "OK".
    """
    for hwnd, cls, _title in windows(pid):
        if cls != MODULE_SELECT_CLASS:
            continue
        for ch, ccls, ctext in children(hwnd):
            label = ctext.replace("&", "").strip().lower()
            if ccls in ("TButton", "Button") and label in OK_LABELS:
                user32.PostMessageW(ch, BM_CLICK, 0, 0)
                return True
        # Last resort for a real Win32 dialog: IDOK through WM_COMMAND.
        user32.PostMessageW(hwnd, WM_COMMAND, IDOK, 0)
        return True
    return False
