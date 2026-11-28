"""Windows global shortcuts backed by a native hook and testable state machines."""

from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal

from app.core.windows_hook import CLIPBOARD_COPY_TAG, WH_KEYBOARD_LL, WindowsHook

logger = logging.getLogger("ctrltrans.hotkey")


class DoubleTapDetector:
    def __init__(self, target_key: str = "ctrl", interval_ms: int = 300, clock=time.monotonic):
        self.target_key = target_key
        self.interval_ms = interval_ms
        self._clock = clock
        self._last_down: float = float("-inf")
        self._dirty = False          # 上次目标键按下后是否出现过其他按键事件
        self._pending = False        # 已检测到双击，等待目标键抬起
        self._held = False

    @staticmethod
    def normalize(name: str) -> str:
        n = (name or "").lower()
        if "ctrl" in n or "control" in n:
            return "ctrl"
        if "alt" in n:    # alt / left alt / right alt / alt gr
            return "alt"
        if "shift" in n:  # shift / left shift / right shift
            return "shift"
        if "windows" in n or "super" in n or "meta" in n:
            return "windows"
        return n

    def feed(self, key_name: str, is_down: bool) -> bool:
        """输入一个键盘事件；返回 True 表示本次事件确认了一次双击触发。"""
        key = self.normalize(key_name)
        if key != self.target_key:
            # 其他键的任何动作都使当前窗口失效（用户可能在按组合键）
            self._dirty = True
            self._pending = False
            return False

        if is_down:
            if self._held:
                return False
            self._held = True
            now = self._clock()
            if now - self._last_down <= self.interval_ms / 1000.0 and not self._dirty:
                self._pending = True
            # 无论成不成，本轮以这次按下为新起点
            self._last_down = now
            self._dirty = False
            return False

        self._held = False
        if self._pending:
            self._pending = False
            self._last_down = float("-inf")  # 三连击只触发一次
            return True
        return False


_MODIFIER_KEYS = {"ctrl", "alt", "shift", "windows"}

# 目标键两次 down 的最小人间隔：小于它视为系统 auto-repeat（按住不放的
# 重复 down），大于它必然是一次新的物理按压（上一次的 up 事件已丢失，
# 状态机借此自愈，防"热键卡死直到重启"）
REPEAT_GUARD_S = 0.3

# 命中后等待修饰键全松的时效：超时作废。修饰键 up 事件丢失时 _pending 会
# 陈旧驻留——之后用户任意一次松开任何修饰键（如打完大写字母松 Shift）都会
# spontaneous 触发截图/翻译（幽灵触发）
PENDING_EXPIRE_S = 2.0

# 钩子看门狗重挂周期：Windows 对回调超时的 WH_KEYBOARD_LL 会静默摘钩
# （LowLevelHooksTimeout 机制，keyboard 库不检测不重装）——摘钩即热键全灭。
# 周期性无条件重挂（unhook+hook 成本极低），最多丢一个周期的事件
HOOK_REARM_MS = 60_000


def is_modifier(key: str) -> bool:
    return key in _MODIFIER_KEYS


class ComboDetector:
    """组合热键状态机（如 alt+q）：修饰键精确按下 + 目标键 down 命中，
    **修饰键全部松开的瞬间触发**（与 DoubleTapDetector 的抬起触发对齐——
    触发时修饰键已松开，紧随其后的取词模拟 Ctrl+C 才不会变成 Alt+Ctrl+C
    而复制失败，这是"划了词仍降级截图"的根因）。

    为什么不用 keyboard.add_hotkey：它的匹配靠查询"事件被消费时刻"的共享
    按下键集合——按得快时（q down 还在队列排队、alt up 已先处理），查表
    集合里已没有 alt，匹配漏掉，表现为热键时灵时不灵。本实现与
    DoubleTapDetector 同管线只吃事件流本身（顺序 + 自家状态），无该竞态。

    抬起事件丢失的自愈：目标键 down 间隔超过 REPEAT_GUARD_S 视为新按压
    （清 _fired 重评）；修饰键残留由 SimpleHotkey 在目标键 down 时用物理
    键态对齐（resync_modifiers）。多余修饰键不命中（alt+shift+q 不算 alt+q）。
    """

    def __init__(self, combo: str, clock=time.monotonic):
        raw = [p.strip() for p in (combo or "").split("+")]
        if not combo or not all(raw):
            raise ValueError(f"invalid combo: {combo!r}")
        parts = [p.lower() for p in raw]
        if len(set(parts)) != len(parts):
            raise ValueError(f"invalid combo: {combo!r}")
        self.key = parts[-1]
        if is_modifier(self.key):
            raise ValueError(f"combo target key must not be a modifier: {combo!r}")
        self.mods = frozenset(parts[:-1])
        for m in self.mods:
            if not is_modifier(m):
                raise ValueError(f"non-modifier in combo prefix: {combo!r}")
        self._clock = clock
        self._mods_down: set[str] = set()
        self._fired = False        # 本轮按压已命中（防 auto-repeat 重复触发）
        self._pending = False      # 已命中，等修饰键全部松开即触发
        self._pending_since = float("-inf")  # _pending 置位时刻（时效判定用）
        self._last_target_down = float("-inf")

    def resync_modifiers(self, physically_down: set[str]) -> bool:
        """用物理按下状态刷新修饰键集合，返回当前是否恰好组成注册的组合。

        抬起事件极小概率丢失会让状态机残留"修饰键还按着"（后续组合永不
        命中，热键卡死直到重启）；目标键 down 时对齐一次物理真相即可自愈。
        """
        self._mods_down = {m for m in _MODIFIER_KEYS if m in physically_down}
        return self._mods_down == self.mods

    def feed(self, key_name: str, is_down: bool) -> bool:
        """输入一个键盘事件；返回 True 表示本次事件命中组合热键（触发）。"""
        key = DoubleTapDetector.normalize(key_name)
        if is_modifier(key):
            if is_down:
                self._mods_down.add(key)
            else:
                self._mods_down.discard(key)
                if self._pending and not self._mods_down:
                    self._pending = False
                    # 陈旧挂起（修饰键 up 丢失后残留）不作数：宁可错过一次
                    # 触发，也不能让用户松 Shift 时凭空弹截图遮罩
                    if self._clock() - self._pending_since <= PENDING_EXPIRE_S:
                        return True  # 修饰键全部松开：此刻触发（取词可安全模拟 Ctrl+C）
            return False
        if key != self.key:
            return False
        if is_down:
            now = self._clock()
            if now - self._last_target_down > REPEAT_GUARD_S:
                self._fired = False  # 新的一次物理按压（上轮 up 已丢则借此重置）
            self._last_target_down = now
            if self._mods_down == self.mods and not self._fired:
                self._fired = True
                self._pending = True  # 命中：等修饰键全松
                self._pending_since = now
        else:
            self._fired = False
            if self._pending and not self._mods_down:
                self._pending = False
                return self._clock() - self._pending_since <= PENDING_EXPIRE_S
        return False


def format_hotkey(combo: str) -> str:
    """配置串 → 展示串："alt+q" → "Alt+Q"（每段首字母大写：f1→F1、esc→Esc）。"""
    parts = [p.strip() for p in (combo or "").split("+") if p.strip()]
    return "+".join(p[:1].upper() + p[1:] for p in parts)


_user32 = ctypes.windll.user32
_user32.VkKeyScanW.argtypes = [wintypes.WCHAR]
_user32.VkKeyScanW.restype = ctypes.c_short
_MODIFIER_VKS = {
    "ctrl": (0x11, 0xA2, 0xA3),
    "shift": (0x10, 0xA0, 0xA1),
    "alt": (0x12, 0xA4, 0xA5),
    "windows": (0x5B, 0x5C),
}
_VK_MODIFIERS = {code: name for name, codes in _MODIFIER_VKS.items() for code in codes}


def physical_mods() -> set[str]:
    return {name for name, codes in _MODIFIER_VKS.items()
            if any(_user32.GetAsyncKeyState(code) & 0x8000 for code in codes)}


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD), ("extra_info", ctypes.c_size_t),
    ]


def keyboard_event(message: int, address: int) -> tuple[int, bool] | None:
    info = ctypes.cast(address, ctypes.POINTER(_KeyboardInput)).contents
    if info.vk == 0xE7 or (info.flags & 0x10 and info.extra_info == CLIPBOARD_COPY_TAG):
        return None
    return info.vk, message in (0x0100, 0x0104)


def _target_vkeys(name: str) -> set[int]:
    from keyboard._canonical_names import normalize_name
    from keyboard._winkeyboard import official_virtual_keys

    normalized = normalize_name(name)
    if len(normalized) == 1:
        mapped = _user32.VkKeyScanW(normalized)
        if mapped != -1:
            return {mapped & 0xFF}
    return {code for code, (key, _) in official_virtual_keys.items() if key == normalized}


class HotkeyService(QObject):
    triggered = Signal()

    def __init__(self, interval_ms: int = 300, key: str = "ctrl", parent: QObject | None = None):
        super().__init__(parent)
        self.detector = DoubleTapDetector(target_key=key, interval_ms=interval_ms)
        self._hook = WindowsHook(WH_KEYBOARD_LL, self._on_event)
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(HOOK_REARM_MS)
        self._watchdog.timeout.connect(self._rearm)

    def set_interval(self, interval_ms: int) -> None:
        self.detector.interval_ms = interval_ms

    def set_key(self, key: str) -> None:
        if self.detector.target_key != key:
            self.detector = DoubleTapDetector(target_key=key, interval_ms=self.detector.interval_ms)

    def start(self) -> bool:
        self._watchdog.start()
        return self._hook.start()

    def stop(self) -> None:
        self._watchdog.stop()
        self._hook.stop()
        self.detector = DoubleTapDetector(self.detector.target_key, self.detector.interval_ms)

    def _rearm(self) -> None:
        self._hook.stop()
        self.detector = DoubleTapDetector(self.detector.target_key, self.detector.interval_ms)
        self._hook.start()

    def _on_event(self, message: int, address: int) -> None:
        event = keyboard_event(message, address)
        if event is not None:
            vk, down = event
            if self.detector.feed(_VK_MODIFIERS.get(vk, ""), down):
                self.triggered.emit()


class SimpleHotkey(QObject):
    """A single configurable combo using the native event order."""

    triggered = Signal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._hook: WindowsHook | None = None
        self._detector: ComboDetector | None = None
        self._hotkey = ""
        self._vkeys: set[int] = set()
        self._watchdog = QTimer(self)
        self._watchdog.setInterval(HOOK_REARM_MS)
        self._watchdog.timeout.connect(self._rearm)

    def start(self, hotkey: str) -> bool:
        self.stop()
        hotkey = (hotkey or "").strip()
        try:
            detector = ComboDetector(hotkey)
            vkeys = _target_vkeys(detector.key)
        except (ImportError, ValueError):
            return False
        if not vkeys:
            return False
        self._hotkey, self._detector, self._vkeys = hotkey, detector, vkeys
        self._hook = WindowsHook(WH_KEYBOARD_LL, self._on_event)
        self._watchdog.start()
        return self._hook.start()

    def stop(self) -> None:
        self._watchdog.stop()
        if self._hook is not None:
            self._hook.stop()
            self._hook = None
        self._detector = None

    def _rearm(self) -> None:
        if self._hook is not None:
            self._hook.stop()
            self._detector = ComboDetector(self._hotkey)
            self._hook.start()

    def _on_event(self, message: int, address: int) -> None:
        event = keyboard_event(message, address)
        if self._detector is None or event is None:
            return
        vk, down = event
        if vk in _VK_MODIFIERS:
            name = _VK_MODIFIERS[vk]
        elif vk in self._vkeys:
            name = self._detector.key
            if down:
                self._detector.resync_modifiers(physical_mods())
        else:
            return
        if self._detector.feed(name, down):
            self._fire()

    def _fire(self) -> None:
        self.triggered.emit()
