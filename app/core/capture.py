"""取词：获取当前选中文字。

两级策略：
1. UIA（UI Automation TextPattern.GetSelection）——不动剪贴板，Chromium 系
   浏览器等可用；部分 PDF 阅读器不支持。
2. 剪贴板模拟——模拟 Ctrl+C 复制选中文本再读剪贴板，几乎万能；期间保存/
   恢复剪贴板白名单格式（文本、DIB 位图、文件列表），尽量不破坏用户剪贴板。
   注：只快照白名单格式——私有/注册格式（Office 的 Embed Source 等）常带
   延迟渲染，GetClipboardData 会同步等属主进程渲染，属主挂起时无限期阻塞
   （生产日志实证：取词线程挂死 → _busy 永真 → 热键全灭直到重启）。

仅支持 Windows。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import re
import threading
import time

from PySide6.QtCore import QObject, Signal

from app.core.windows_hook import CLIPBOARD_COPY_TAG

logger = logging.getLogger("ctrltrans.capture")

CF_UNICODETEXT = 13
CF_DIB = 8
CF_DIBV5 = 17
CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

# 快照白名单：只读写已知会立即渲染的标准格式。私有/注册格式不碰——
# GetClipboardData 对延迟渲染格式会跨进程同步等属主渲染，无超时上限
SNAPSHOT_FORMATS = frozenset({CF_UNICODETEXT, CF_DIB, CF_DIBV5, CF_HDROP})

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32

# 64 位下 ctypes 默认 restype=c_int 会把 HGLOBAL/指针截断，必须显式声明，
# 否则 GlobalAlloc 返回高地址句柄时剪贴板写入静默失败
_HGLOBAL = ctypes.c_void_p
_user32.SetClipboardData.restype = _HGLOBAL
_user32.SetClipboardData.argtypes = [ctypes.c_uint, _HGLOBAL]
_user32.GetClipboardData.restype = _HGLOBAL
_user32.GetClipboardData.argtypes = [ctypes.c_uint]
_user32.OpenClipboard.restype = ctypes.c_int
_user32.OpenClipboard.argtypes = [_HGLOBAL]
_user32.CloseClipboard.restype = ctypes.c_int
_user32.CloseClipboard.argtypes = []
_user32.EnumClipboardFormats.restype = ctypes.c_uint
_user32.EnumClipboardFormats.argtypes = [ctypes.c_uint]
_user32.GetClipboardSequenceNumber.restype = ctypes.c_uint
_user32.GetClipboardSequenceNumber.argtypes = []
_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetWindowThreadProcessId.argtypes = [wt.HWND, wt.LPDWORD]
_user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
_user32.CreateWindowExW.restype = wt.HWND
_user32.DestroyWindow.argtypes = [wt.HWND]
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, wt.LPDWORD]
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.GlobalAlloc.restype = _HGLOBAL
_kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
_kernel32.GlobalLock.restype = _HGLOBAL
_kernel32.GlobalLock.argtypes = [_HGLOBAL]
_kernel32.GlobalUnlock.restype = ctypes.c_int
_kernel32.GlobalUnlock.argtypes = [_HGLOBAL]
_kernel32.GlobalFree.restype = _HGLOBAL
_kernel32.GlobalFree.argtypes = [_HGLOBAL]
_kernel32.GlobalSize.restype = ctypes.c_size_t
_kernel32.GlobalSize.argtypes = [_HGLOBAL]


# ---------------------------------------------------------------- 文本清洗

_HYPHEN_BREAK = re.compile(r"([A-Za-z])-\n([a-z])")   # PDF 断词：inter-\nnetwork
_WORD_BREAK = re.compile(r"([A-Za-z,;:])\n([a-z])")   # 无标点换行：local\nmemory


def clean_text(raw: str, max_chars: int = 3000) -> str:
    """合并 PDF/网页里的硬换行、压缩空白；超长截断。"""
    if not raw:
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    # 段落 = 连续非空行；段内行合并
    paragraphs: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        lines = [ln.strip() for ln in para.split("\n") if ln.strip()]
        if not lines:
            continue
        merged = lines[0]
        for ln in lines[1:]:
            merged = _merge_line(merged, ln)
        paragraphs.append(merged)
    text = "\n".join(paragraphs)
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars]
    return text


def _merge_line(acc: str, nxt: str) -> str:
    tail, head = acc[-1:], nxt[:1]
    if tail and head:
        # 行尾连字符：保留（原词带连字符的场景更常见，软连字符由 LLM 容错）
        if tail == "-":
            return acc + nxt
        if (tail.isalnum() or tail in ",;:") and head.islower():
            return acc + " " + nxt         # 英文句中断行补空格
        if tail.isalnum() and head.isalnum():
            return acc + nxt               # CJK 等直接拼
    return acc + "\n" + nxt


# ---------------------------------------------------------------- UIA 取词

def uia_get_selection() -> str:
    """UIA 取词：焦点控件的 TextPattern.GetSelection。

    注意：这些是跨进程 COM 调用，目标应用无响应时可长时间阻塞且无法在线程内
    打断（UIA 超时参数管不到属性请求）——调用方在独立 daemon 线程里跑，
    挂死由 TextCaptureService 的 busy 看门狗兜底（功能自愈，线程随进程去）。
    """
    try:
        import uiautomation as auto
    except Exception:
        return ""
    try:
        # uiautomation 2.0.29 的模块级 API 是 GetFocusedControl（历史上这里
        # 误写成不存在的 GetFocusedElement，AttributeError 被吞导致 UIA 路径
        # 从未生效，所有取词都退化到剪贴板模拟）
        with auto.UIAutomationInitializerInThread():
            el = auto.GetFocusedControl()
            if el is None:
                return ""
            pattern = el.GetPattern(auto.PatternId.TextPattern)
            if pattern is None:
                return ""
            ranges = pattern.GetSelection()
            parts = []
            for r in ranges:
                try:
                    parts.append(r.GetText(-1))
                except Exception:
                    pass
            return "\n".join(p for p in parts if p)
    except Exception:
        return ""


# ---------------------------------------------------------------- 剪贴板工具

def _open_clipboard(retries: int = 10, delay: float = 0.04, *, owner=None) -> bool:
    for _ in range(retries):
        if _user32.OpenClipboard(owner):
            return True
        time.sleep(delay)
    return False


def _save_clipboard() -> list[tuple[int, str | bytes]] | None:
    """None 表示现有内容无法保存。空列表表示剪贴板原本为空。"""
    saved: list[tuple[int, str | bytes]] = []
    skipped = 0
    if not _open_clipboard():
        return None
    try:
        fmt = _user32.EnumClipboardFormats(0)
        had_data = bool(fmt)
        while fmt:
            if fmt in SNAPSHOT_FORMATS:
                data = _read_format(fmt)
                if data is None:
                    return None
                saved.append((fmt, data))
            else:
                skipped += 1
            fmt = _user32.EnumClipboardFormats(fmt)
    finally:
        _user32.CloseClipboard()
    if skipped:
        logger.debug("clipboard snapshot: %d formats kept, %d skipped (non-whitelist)",
                     len(saved), skipped)
    return saved if saved or not had_data else None


def _read_format(fmt: int) -> str | bytes | None:
    h = _user32.GetClipboardData(fmt)
    if not h:
        return None
    size = _kernel32.GlobalSize(h)
    ptr = _kernel32.GlobalLock(h)
    if not ptr or size == 0:
        if ptr:
            _kernel32.GlobalUnlock(h)
        return None
    try:
        if fmt == CF_UNICODETEXT:
            raw = ctypes.string_at(ptr, size)
            return raw.decode("utf-16-le", errors="ignore").rstrip("\x00")
        return ctypes.string_at(ptr, size)
    finally:
        _kernel32.GlobalUnlock(h)


def _restore_clipboard(saved: list[tuple[int, str | bytes]], expected_seq: int) -> None:
    # EmptyClipboard transfers ownership to this HWND. A NULL owner cannot write data.
    owner = _user32.CreateWindowExW(0, "STATIC", None, 0, 0, 0, 0, 0, None, None, None, None)
    if not owner:
        logger.warning("clipboard restore: could not create owner window")
        return
    handles = {}
    try:
        for fmt, data in saved:
            payload = data.encode("utf-16-le") + b"\x00\x00" if isinstance(data, str) else data
            handle = _kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
            if not handle:
                return
            handles[fmt] = handle
            ptr = _kernel32.GlobalLock(handle)
            if not ptr:
                return
            try:
                ctypes.memmove(ptr, payload, len(payload))
            finally:
                _kernel32.GlobalUnlock(handle)
        if not _open_clipboard(owner=owner):
            return
        try:
            if _user32.GetClipboardSequenceNumber() != expected_seq:
                return  # A newer user copy takes precedence over our snapshot.
            if not _user32.EmptyClipboard():
                return
            for fmt, handle in list(handles.items()):
                if _user32.SetClipboardData(fmt, handle):
                    del handles[fmt]  # Windows now owns the handle.
                else:
                    logger.warning("clipboard restore failed for format %s", fmt)
        finally:
            _user32.CloseClipboard()
    finally:
        for handle in handles.values():
            _kernel32.GlobalFree(handle)
        _user32.DestroyWindow(owner)


def get_clipboard_text() -> str:
    if not _open_clipboard():
        return ""
    try:
        data = _read_format(CF_UNICODETEXT)
        return data if isinstance(data, str) else ""
    finally:
        _user32.CloseClipboard()


# ---------------------------------------------------------------- 模拟 Ctrl+C

VK_CONTROL = 0x11
KEYEVENTF_KEYUP = 0x0002
_user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]


def send_ctrl_c() -> None:
    for vk, flags in (
        (VK_CONTROL, 0),
        (ord("C"), 0),
        (ord("C"), KEYEVENTF_KEYUP),
        (VK_CONTROL, KEYEVENTF_KEYUP),
    ):
        _user32.keybd_event(vk, 0, flags, CLIPBOARD_COPY_TAG)
        time.sleep(0.01)


_copy_lock = threading.Lock()


def clipboard_get_selection(wait_ms: int = 400, *, can_copy=lambda: True) -> str:
    """模拟复制并保留用户在这段时间内的新剪贴板内容。"""
    if not _copy_lock.acquire(blocking=False):
        return ""
    try:
        foreground = _user32.GetForegroundWindow()
        before = _user32.GetClipboardSequenceNumber()
        saved = _save_clipboard()
        if saved is None or not can_copy() or _user32.GetForegroundWindow() != foreground:
            return ""
        if _user32.GetClipboardSequenceNumber() != before:
            return ""
        send_ctrl_c()
        deadline = time.monotonic() + wait_ms / 1000.0
        while time.monotonic() < deadline:
            copied = _user32.GetClipboardSequenceNumber()
            if copied != before:
                try:
                    text = get_clipboard_text()
                    return text if _user32.GetClipboardSequenceNumber() == copied else ""
                finally:
                    _restore_clipboard(saved, copied)
            time.sleep(0.02)
        return ""
    finally:
        _copy_lock.release()


# ---------------------------------------------------------------- 对外服务

# busy 看门狗：一次取词从 UIA（跨进程 COM）到剪贴板路径理论上秒级完成；
# 超过该时限仍在 busy，视为 worker 挂死（COM/GetClipboardData 无线程内打断
# 手段），强制复位让热键继续可用——生产日志实证过挂死后热键全灭直到重启
CAPTURE_WATCHDOG_S = 15.0


def get_foreground_app() -> str:
    """前台窗口进程名（仅记录用，失败返回空串）。"""
    try:
        import os

        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wt.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wt.DWORD(512)
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            _kernel32.CloseHandle(h)
    except Exception:
        return ""
    return ""


class TextCaptureService(QObject):
    """取词服务。UIA/剪贴板调用放短命线程，避免 COM 初始化/阻塞卡主线程。"""

    captured = Signal(int, str, str)  # request id, text, method
    failed = Signal(int, str)

    def __init__(self, cfg_getter, parent: QObject | None = None):
        super().__init__(parent)
        self._cfg_getter = cfg_getter
        self._busy = False
        self._busy_since = 0.0
        self._request_id = 0
        self._lock = threading.Lock()

    def capture(self) -> int | None:
        with self._lock:
            now = time.monotonic()
            if self._busy:
                age = now - self._busy_since
                if age < CAPTURE_WATCHDOG_S:
                    return None
                logger.warning("capture watchdog: retiring request after %.1fs", age)
            self._request_id += 1
            request_id = self._request_id
            self._busy = True
            self._busy_since = now
        threading.Thread(target=self._run, args=(request_id, _user32.GetForegroundWindow()), daemon=True).start()
        return request_id

    def cancel(self) -> None:
        with self._lock:
            self._request_id += 1
            self._busy = False

    def _is_active(self, request_id: int) -> bool:
        with self._lock:
            return request_id == self._request_id

    def _run(self, request_id: int, foreground=None) -> None:
        text, method = "", "clipboard"
        try:
            if foreground and _user32.GetForegroundWindow() != foreground:
                raise RuntimeError("取词期间前台窗口已切换")
            cfg = self._cfg_getter()
            capture_cfg = cfg.get("capture", {})
            if capture_cfg.get("prefer_uia", True):
                text = uia_get_selection()
                if text:
                    method = "uia"
            if not text and self._is_active(request_id):
                wait_ms = int(capture_cfg.get("clipboard_wait_ms", 400))
                text = clipboard_get_selection(wait_ms, can_copy=lambda: self._is_active(request_id))
            if foreground and _user32.GetForegroundWindow() != foreground:
                raise RuntimeError("取词期间前台窗口已切换")
            text = clean_text(text, int(cfg.get("translate", {}).get("max_chars", 3000)))
            key = cfg.get("trigger", {}).get("key", "ctrl").title()
            message = f"未取到选中文本，请选中文字后再双击 {key}。"
        except Exception as e:
            text = ""
            logger.exception("capture failed")
            message = f"取词失败：{e}"
        with self._lock:
            if request_id != self._request_id:
                return
            self._busy = False
        if text:
            self.captured.emit(request_id, text, method)
        else:
            self.failed.emit(request_id, message)
