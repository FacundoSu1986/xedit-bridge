"""Seguimiento de los diálogos del motor para consultas de solo lectura."""

from __future__ import annotations

import os
import time
from typing import Any

from . import win32gui, win32uia

MODULE_SELECT = "TfrmModuleSelect"
MESSAGE_BOX = "#32770"

DISMISSABLE_PREFIX = "Tfrm"
NEVER_TOUCH = {"TfrmMain", "TApplication"}

AFFIRMATIVE = win32uia.AFFIRMATIVE_ORDER
CLOSE = win32uia.CLOSE_ORDER

POLL_SECONDS = 0.35
SETTLE_SECONDS = 0.6
SETTLE_MAX_SECONDS = 5.0
VERIFY_SECONDS = 10.0


def watch(pid: int, stop: Any, events: list[str]) -> None:
    """Thread body: keep xEdit's modal dialogs from blocking the run."""
    session = None
    if os.environ.get("XEDIT_BRIDGE_NO_UIA") != "1" and win32uia.available():
        try:
            session = win32uia.Session()
        except Exception as exc:  # pragma: no cover - depends on the machine
            events.append(f"uia unavailable, using ctypes fallback: {exc}")
            session = None

    handled: dict[int, float] = {}
    pending: dict[int, tuple[tuple[str, ...], float, Any]] = {}
    stuck: set[int] = set()
    try:
        while not stop.wait(POLL_SECONDS):
            try:
                windows = win32gui.windows(pid)
            except Exception:
                events.append("fatal: dialog enumeration failed; audit observation incomplete")
                return
            for hwnd, cls, title in windows:
                if cls in NEVER_TOUCH:
                    continue
                if cls != MODULE_SELECT or title.strip() != "Module Selection":
                    events.append(f"fatal: unexpected dialog {cls} {title!r}; no action taken")
                    return

                if hwnd in handled:
                    if time.monotonic() - handled[hwnd] > VERIFY_SECONDS and hwnd not in stuck:
                        stuck.add(hwnd)
                        events.append(f"fatal: dialog did not close after action: {cls} {title!r}")
                    continue

                element = session.element_from_handle(hwnd) if session else None
                signature = _signature(hwnd, element, session)
                previous = pending.get(hwnd)
                if previous is None or previous[0] != signature:
                    pending[hwnd] = (signature, time.monotonic(), element)
                    continue
                waited = time.monotonic() - previous[1]
                if waited < SETTLE_SECONDS and waited < SETTLE_MAX_SECONDS:
                    continue

                handled[hwnd] = time.monotonic()
                pending.pop(hwnd, None)
                try:
                    events.append(_act(hwnd, cls, title, element, session))
                except Exception as exc:
                    events.append(f"fatal: dialog action failed ({cls}): {exc}")
    except Exception as exc:
        events.append(f"fatal: dialog observation failed: {exc}")
    finally:
        if session is not None:
            try:
                session.close()
            except Exception as exc:
                events.append(f"fatal: dialog observer cleanup failed: {exc}")


def _is_dismissable(cls: str) -> bool:
    if cls in (MODULE_SELECT, MESSAGE_BOX):
        return True
    return cls.startswith(DISMISSABLE_PREFIX) and cls not in NEVER_TOUCH


def _signature(hwnd: int, element: Any, session: win32uia.Session | None) -> tuple[str, ...]:
    """Stable fingerprint of the dialog's own buttons, used to wait for it to settle."""
    if element is not None and session is not None:
        try:
            return tuple(sorted(b["name"] for b in _dialog_buttons(hwnd, element, session)))
        except Exception:
            return ()
    try:
        return tuple(
            sorted(t for _h, c, t in win32gui.children(hwnd) if c in ("TButton", "Button"))
        )
    except Exception:
        return ()


def _dialog_buttons(hwnd: int, element: Any, session: win32uia.Session) -> list[dict[str, Any]]:
    """Buttons that live inside the client area (i.e. not the window frame).

    UIA reports minimize/maximize/close as Button elements of the same window;
    matching "Cerrar" there invokes a decoration that does nothing and the modal
    stays open. Filtering by geometry removes the ambiguity for every dialog.
    """
    buttons = session.buttons(element)
    client = win32gui.client_rect_on_screen(hwnd)
    if not client:
        return buttons
    inside = [b for b in buttons if _inside_client(b, client)]
    return inside or buttons


def _inside_client(button: dict[str, Any], client: tuple[int, int, int, int]) -> bool:
    rect = button.get("rect")
    if not rect or len(rect) < 4:
        return False
    cx = rect[0] + rect[2] / 2
    cy = rect[1] + rect[3] / 2
    return client[0] <= cx <= client[2] and client[1] <= cy <= client[3]


def _labels_for(cls: str) -> list[list[str]]:
    if cls == MODULE_SELECT:
        return [["ok"]]
    return []


def _act(
    hwnd: int,
    cls: str,
    title: str,
    element: Any,
    session: win32uia.Session | None,
) -> str:
    # Only a source-known selection dialog may confirm the configured list.
    # Generic VCL forms and message boxes must remain untouched.
    if cls != MODULE_SELECT or title.strip() != "Module Selection":
        return f"fatal: unexpected dialog {cls} {title!r}; no action taken"
    labels = {
        text.replace("&", "").strip().lower()
        for _handle, kind, text in win32gui.children(hwnd)
        if kind in ("TButton", "Button")
    }
    if labels != {"load", "save", "delete", "ok"}:
        return f"fatal: unexpected module selection controls {sorted(labels)!r}; no action taken"
    if element is not None and session is not None:
        return _act_uia(hwnd, element, cls, title, session)
    return _act_ctypes(hwnd, cls, title)


def _act_uia(hwnd: int, element: Any, cls: str, title: str, session: win32uia.Session) -> str:
    buttons = _dialog_buttons(hwnd, element, session)
    chosen = None
    for labels in _labels_for(cls):
        chosen = win32uia.pick_button(buttons, labels)
        if chosen is not None:
            break

    if chosen is None:
        if cls == MESSAGE_BOX:
            return f"{cls} {title!r}: no matching button (left open)"
        # A modal without an OK/Aceptar button: close it through the window
        # manager instead of invoking a title-bar decoration.
        win32gui.user32.PostMessageW(hwnd, win32gui.WM_CLOSE, 0, 0)
        names = ", ".join(repr(b["name"]) for b in buttons) or "none"
        return f"{cls} {title!r}: no affirmative button among [{names}], sent WM_CLOSE"

    result = session.invoke(chosen["element"])
    detail = ""
    message = ""
    if cls != MODULE_SELECT:
        message = _message_text(hwnd, element, session)
        if message:
            detail = " :: " + message
    prefix = "fatal: " if _looks_like_script_error(message) else ""
    return f"{prefix}{cls} {title!r}: pressed {chosen['name']!r} via UIA Invoke ({result}){detail}"


def _message_text(hwnd: int, element: Any, session: win32uia.Session) -> str:
    """Text of a message box: ctypes statics first, UIA text controls second.

    VCL message boxes put the message in a plain Win32 Static control, which the
    UIA Text pattern does not always expose.
    """
    try:
        statics = [t.strip() for _h, c, t in win32gui.children(hwnd) if c == "Static" and t.strip()]
        if statics:
            return " / ".join(statics[:3])
    except Exception:
        pass
    try:
        texts = session.texts(element)
        if texts:
            return " / ".join(texts[:3])
    except Exception:
        pass
    return ""


def _looks_like_script_error(message: str) -> bool:
    """A failed script never triggers -autoexit: the process would hang forever."""
    lowered = message.lower()
    return "error in unit" in lowered or "error in script" in lowered


def _hwnd_of(element: Any, session: win32uia.Session) -> int:
    try:
        return int(session._prop(element, "UIA_NativeWindowHandlePropertyId") or 0)
    except Exception:
        return 0


def _act_ctypes(hwnd: int, cls: str, title: str) -> str:
    for labels in _labels_for(cls):
        pressed = win32gui.press_button(hwnd, set(labels))
        if pressed:
            message = ""
            if cls != MODULE_SELECT:
                try:
                    statics = [
                        t.strip()
                        for _h, c, t in win32gui.children(hwnd)
                        if c == "Static" and t.strip()
                    ]
                    message = " / ".join(statics[:3])
                except Exception:
                    message = ""
            prefix = "fatal: " if _looks_like_script_error(message) else ""
            detail = f" :: {message}" if message else ""
            return f"{prefix}{cls} {title!r}: pressed {pressed!r} via BM_CLICK{detail}"
    if cls == MESSAGE_BOX:
        win32gui.user32.PostMessageW(hwnd, win32gui.WM_CLOSE, 0, 0)
        return f"{cls} {title!r}: no button, sent WM_CLOSE"
    return f"{cls} {title!r}: no matching button (ctypes)"
