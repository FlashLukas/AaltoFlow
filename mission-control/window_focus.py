"""Bring an already running GUI's window to the front (Windows).

Mission Control starts every GUI as a child process, so all it knows about a
GUI is its process id -- not its window. To raise the window it asks Windows
for every visible top-level window and keeps those that belong to that process
OR TO ONE OF ITS CHILDREN: a GUI started through `uv run` is a uv process
whose child is the python that actually owns the window.

Off Windows (and when no window is found, e.g. a GUI still starting up) the
functions simply report failure; the caller then says so in the log.
"""
from __future__ import annotations

import sys


def process_tree(pid: int) -> set[int]:
    """`pid` and every process below it (children, grandchildren ...)."""
    pids = {int(pid)}
    try:
        import psutil
        pids |= {c.pid for c in psutil.Process(pid).children(recursive=True)}
    except Exception:          # gone already, no psutil, no permission
        pass
    return pids


def find_windows(pid: int) -> list[int]:
    """The visible, titled, top-level windows of `pid`'s process tree, as
    window handles, front-most first (EnumWindows walks the Z order)."""
    if sys.platform != "win32" or not pid:
        return []
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindow.restype = wintypes.HWND
    pids = process_tree(pid)
    found: list[int] = []
    GW_OWNER = 4

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        # visible, a real window title, and not owned by another window
        # (owned = a tool window or dialog of some main window)
        if (user32.IsWindowVisible(hwnd) and user32.GetWindowTextLengthW(hwnd) > 0
                and not user32.GetWindow(hwnd, GW_OWNER)):
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value in pids:
                found.append(int(hwnd))
        return True

    user32.EnumWindows(visit, 0)
    return found


def bring_to_front(pid: int) -> bool:
    """Restore (if minimised) and raise every window of `pid`'s GUI; the
    front-most of them gets the keyboard focus. True if a window was found.

    Windows lets a process hand the foreground to another one only while it is
    in the foreground itself -- which Mission Control is, right after its GUI
    button was clicked."""
    hwnds = find_windows(pid)
    if not hwnds:
        return False
    import ctypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    SW_RESTORE = 9
    for hwnd in reversed(hwnds):           # back-most first: the order is kept
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    return True
