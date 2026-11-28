"""Own the actual Win32 low-level hook for the lifetime of its subscription."""

from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes

logger = logging.getLogger("ctrltrans.windows_hook")
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
CLIPBOARD_COPY_TAG = 0x4354524C

_Proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _Proc, wintypes.HMODULE, wintypes.DWORD]
_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
_user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class WindowsHook:
    """Install and remove on the same thread, which must run a message loop."""

    def __init__(self, kind: int, on_event):
        self._kind = kind
        self._on_event = on_event
        self._proc = _Proc(self._dispatch)
        self._handle = None

    def start(self) -> bool:
        if not self._handle:
            self._handle = _user32.SetWindowsHookExW(
                self._kind, self._proc, _kernel32.GetModuleHandleW(None), 0)
            if not self._handle:
                logger.warning("could not install hook %s (Win32 %s)", self._kind, ctypes.get_last_error())
        return bool(self._handle)

    def stop(self) -> None:
        if self._handle:
            _user32.UnhookWindowsHookEx(self._handle)
            self._handle = None

    def _dispatch(self, code: int, message: int, data: int) -> int:
        if code == 0:
            try:
                self._on_event(message, data)
            except Exception:
                logger.exception("input hook callback failed")
        return _user32.CallNextHookEx(None, code, message, data)
