import time

import pytest

from app.core.hotkey import ComboDetector, DoubleTapDetector, format_hotkey

pytestmark = pytest.mark.usefixtures("qapp")


@pytest.fixture()
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def fresh(interval=300, key="ctrl"):
    t = [0.0]
    return t, DoubleTapDetector(target_key=key, interval_ms=interval, clock=lambda: t[0])


def run(det, clock, events):
    """events: [(name, is_down, dt_ms)]"""
    fired = 0
    for name, down, dt in events:
        clock[0] += dt / 1000.0
        if det.feed(name, down):
            fired += 1
    return fired


def test_double_tap_fires():
    t, d = fresh()
    assert run(d, t, [("ctrl", 1, 0), ("ctrl", 0, 50), ("ctrl", 1, 100), ("ctrl", 0, 50)]) == 1


def test_single_tap_no_fire():
    t, d = fresh()
    assert run(d, t, [("ctrl", 1, 0), ("ctrl", 0, 50)]) == 0


def test_slow_double_no_fire():
    t, d = fresh()
    assert run(d, t, [("ctrl", 1, 0), ("ctrl", 0, 50), ("ctrl", 1, 600), ("ctrl", 0, 50)]) == 0


def test_interval_configurable():
    t, d = fresh(interval=600)
    assert run(d, t, [("ctrl", 1, 0), ("ctrl", 0, 50), ("ctrl", 1, 500), ("ctrl", 0, 50)]) == 1


def test_combo_key_dirties_window():
    # Ctrl+C 之后紧接再按 Ctrl：是组合键的一部分，不是双击
    t, d = fresh()
    events = [
        ("ctrl", 1, 0), ("c", 1, 30), ("c", 0, 30), ("ctrl", 0, 30),
        ("ctrl", 1, 50), ("ctrl", 0, 50),
    ]
    assert run(d, t, events) == 0


def test_left_right_ctrl_both_count():
    t, d = fresh()
    assert run(d, t, [("right ctrl", 1, 0), ("right ctrl", 0, 50), ("ctrl", 1, 100), ("ctrl", 0, 50)]) == 1


def test_triple_tap_fires_once():
    t, d = fresh()
    events = [("ctrl", 1, 0), ("ctrl", 0, 50), ("ctrl", 1, 50), ("ctrl", 0, 50),
              ("ctrl", 1, 50), ("ctrl", 0, 50)]
    assert run(d, t, events) == 1


def test_tap_then_pause_then_double():
    # 第一次单击后隔很久，再来一次标准双击：应触发一次
    t, d = fresh()
    events = [("ctrl", 1, 0), ("ctrl", 0, 100), ("ctrl", 1, 800), ("ctrl", 0, 50),
              ("ctrl", 1, 100), ("ctrl", 0, 50)]
    assert run(d, t, events) == 1


# ---------------------------------------------------------------- 触发键可选

def test_normalize_variants():
    n = DoubleTapDetector.normalize
    assert n("Ctrl") == "ctrl"
    assert n("left ctrl") == "ctrl"
    assert n("right control") == "ctrl"
    assert n("alt") == "alt"
    assert n("left alt") == "alt"
    assert n("right alt") == "alt"
    assert n("shift") == "shift"
    assert n("left shift") == "shift"
    assert n("right shift") == "shift"
    assert n("c") == "c"
    assert n("") == ""


def test_double_alt_fires():
    # 左右 Alt 混用也算同一键（与 Ctrl 行为一致）
    t, d = fresh(key="alt")
    events = [("left alt", 1, 0), ("left alt", 0, 50), ("right alt", 1, 100), ("alt", 0, 50)]
    assert run(d, t, events) == 1


def test_double_shift_fires():
    t, d = fresh(key="shift")
    events = [("shift", 1, 0), ("shift", 0, 50), ("left shift", 1, 100), ("shift", 0, 50)]
    assert run(d, t, events) == 1


def test_non_target_key_double_ignored():
    # 目标是 Ctrl 时，双击 Alt 不触发（反之亦然）
    t, d = fresh()
    events = [("alt", 1, 0), ("alt", 0, 50), ("alt", 1, 100), ("alt", 0, 50)]
    assert run(d, t, events) == 0
    t2, d2 = fresh(key="alt")
    events2 = [("ctrl", 1, 0), ("ctrl", 0, 50), ("ctrl", 1, 100), ("ctrl", 0, 50)]
    assert run(d2, t2, events2) == 0


def test_service_set_key_switches_detector():
    from app.core.hotkey import HotkeyService

    svc = HotkeyService(interval_ms=450, key="ctrl")
    assert svc.detector.target_key == "ctrl"
    svc.set_key("alt")
    assert svc.detector.target_key == "alt"
    assert svc.detector.interval_ms == 450  # 切键不丢间隔配置
    svc.set_key("alt")  # 幂等：重复设置不重建
    assert svc.detector.target_key == "alt"


# ---------------------------------------------------------------- SimpleHotkey 跨线程语义

# ---------------------------------------------------------------- ComboDetector（组合热键状态机）

def combo_events(det: ComboDetector, events):
    """events: [(name, is_down)]；返回触发次数。"""
    fired = 0
    for name, down in events:
        if det.feed(name, down):
            fired += 1
    return fired


def test_combo_alt_q_fires():
    d = ComboDetector("alt+q")
    assert combo_events(d, [
        ("alt", 1), ("q", 1), ("q", 0), ("alt", 0),
    ]) == 1


def test_combo_not_fired_until_modifiers_released():
    # 修饰键全部松开的瞬间才触发：按住 Alt 期间不触发（取词模拟的 Ctrl+C
    # 才不会变成 Alt+Ctrl+C 而复制失败——"划了词仍降级截图"的根因）
    d = ComboDetector("alt+q")
    assert d.feed("alt", 1) is False
    assert d.feed("q", 1) is False      # 命中但等待修饰键松开
    assert d.feed("q", 0) is False
    assert d.feed("alt", 0) is True     # Alt 松开瞬间触发


def test_combo_fast_press_release_still_fires():
    # 快按快放（add_hotkey 查表竞态的触发场景）：状态机只吃顺序流，不受影响
    d = ComboDetector("alt+q")
    assert combo_events(d, [
        ("alt", 1), ("q", 1), ("q", 0), ("alt", 0),
        ("alt", 1), ("q", 1), ("q", 0), ("alt", 0),
    ]) == 2


def test_combo_without_modifier_no_fire():
    d = ComboDetector("alt+q")
    assert combo_events(d, [("q", 1), ("q", 0)]) == 0


def test_combo_extra_modifier_no_fire():
    # alt+shift+q 不命中 alt+q（与 add_hotkey 语义一致）
    d = ComboDetector("alt+q")
    assert combo_events(d, [
        ("alt", 1), ("shift", 1), ("q", 1), ("q", 0), ("shift", 0), ("alt", 0),
    ]) == 0


def test_combo_key_repeat_fires_once():
    # 目标键按住不放的系统重复 down 只触发一次（重复 down 间隔远小于
    # REPEAT_GUARD_S，不重置命中标志）
    d = ComboDetector("alt+q")
    assert combo_events(d, [
        ("alt", 1), ("q", 1), ("q", 1), ("q", 1), ("q", 0), ("alt", 0),
    ]) == 1


def test_combo_refire_after_key_release():
    d = ComboDetector("alt+q")
    events = [("alt", 1), ("q", 1), ("q", 0), ("alt", 0),
              ("alt", 1), ("q", 1), ("q", 0), ("alt", 0)]
    assert combo_events(d, events) == 2


def test_combo_left_right_modifier_equivalent():
    d = ComboDetector("ctrl+s")
    assert combo_events(d, [
        ("right ctrl", 1), ("s", 1), ("s", 0), ("right ctrl", 0),
    ]) == 1


def test_combo_modifier_up_before_target_no_fire():
    # alt 已抬起再按 q：不触发
    d = ComboDetector("alt+q")
    assert combo_events(d, [
        ("alt", 1), ("alt", 0), ("q", 1), ("q", 0),
    ]) == 0


def test_combo_released_modifier_resets():
    # alt↓ q↓(触发) q↑ alt↑ alt↓ q↓ q↑ alt↑：再次触发
    d = ComboDetector("alt+q")
    assert combo_events(d, [
        ("alt", 1), ("q", 1), ("q", 0), ("alt", 0),
        ("alt", 1), ("q", 1), ("q", 0), ("alt", 0),
    ]) == 2


def test_combo_target_up_lost_still_fires():
    # q 的 up 事件丢失：修饰键松开时仍触发（触发判定只依赖修饰键 up）
    d = ComboDetector("alt+q")
    d.feed("alt", 1)
    d.feed("q", 1)   # q up 丢失
    assert d.feed("alt", 0) is True


# ---------------------------------------------------------------- _pending 时效（防幽灵触发）

def test_combo_stale_pending_no_ghost_fire():
    # 修饰键 up 丢失 → _pending 陈旧驻留；物理对齐清了 mods_down 后，
    # 松开无关修饰键（如打完大写字母松 Shift）不得凭空触发截图/翻译
    t = [0.0]
    d = ComboDetector("alt+q", clock=lambda: t[0])
    d.feed("alt", 1)
    d.feed("q", 1)              # 命中，_pending 置位；alt up 丢失
    t[0] = 5.0                  # 5s 后用户裸按 q（SimpleHotkey 物理对齐发生）
    d.resync_modifiers(set())   # mods_down 清空，但 _pending 仍残留
    assert d.feed("q", 1) is False
    assert d.feed("q", 0) is False
    assert d.feed("shift", 1) is False
    assert d.feed("shift", 0) is False   # 不得幽灵触发


def test_combo_pending_fires_within_expiry():
    # 时效窗口内（2s）等到了修饰键松开：正常触发
    t = [0.0]
    d = ComboDetector("alt+q", clock=lambda: t[0])
    d.feed("alt", 1)
    d.feed("q", 1)
    t[0] = 1.0
    d.feed("q", 0)
    assert d.feed("alt", 0) is True


def test_combo_pending_expiry_boundary():
    # 恰好压线超时：作废不触发
    t = [0.0]
    d = ComboDetector("alt+q", clock=lambda: t[0])
    d.feed("alt", 1)
    d.feed("q", 1)
    t[0] = 2.1                  # > PENDING_EXPIRE_S
    assert d.feed("alt", 0) is False


def test_combo_recovery_after_up_events_lost():
    # alt/q 的 up 全丢失（状态卡死，旧实现热键失灵直到重启）：
    # 300ms 后的重新按压 + 物理对齐（SimpleHotkey 在目标键 down 时调
    # resync_modifiers）让状态机恢复
    t = [0.0]
    d = ComboDetector("alt+q", clock=lambda: t[0])
    t[0] = 0.0
    d.feed("alt", 1)
    assert d.feed("q", 1) is False
    # —— up 事件全部丢失，状态残留 ——
    t[0] = 1.0  # 1s 后用户重新按完整组合
    d.feed("alt", 1)              # 物理重按 alt（残留集合本就含 alt）
    d.resync_modifiers({"alt"})   # SimpleHotkey 层的物理对齐
    assert d.feed("q", 1) is False   # 间隔 > REPEAT_GUARD_S：新按压，重新命中
    assert d.feed("q", 0) is False
    assert d.feed("alt", 0) is True  # 状态机已恢复，正常触发


def test_resync_drops_stale_modifier():
    # 抬起事件丢失场景：状态机残留 alt，物理复核发现没按 → 自愈并拦截误触发
    d = ComboDetector("alt+q")
    assert d.feed("alt", 1) is False        # alt down（up 事件丢失）
    assert d.resync_modifiers(set()) is False
    assert d.feed("q", 1) is False          # 自愈后裸按 q 不再误触发
    assert d.feed("q", 0) is False


def test_resync_confirms_match():
    d = ComboDetector("alt+q")
    d.feed("alt", 1)
    assert d.resync_modifiers({"alt"}) is True


def test_resync_extra_modifier_blocks():
    # 物理上还按着 shift（alt+shift+q）：不构成注册组合
    d = ComboDetector("alt+q")
    d.feed("alt", 1)
    assert d.resync_modifiers({"alt", "shift"}) is False


def test_physical_mods_returns_modifier_subset_or_none():
    from app.core.hotkey import physical_mods

    r = physical_mods()
    assert r is None or r <= {"ctrl", "alt", "shift", "windows"}


def test_combo_invalid_specs_raise():
    for bad in ("", "alt", "alt++q", "alt+alt+q", "alt+ctrl", "x+q", "  "):
        with pytest.raises(ValueError):
            ComboDetector(bad)


def test_simple_hotkey_start_rejects_invalid(qapp):
    from app.core.hotkey import SimpleHotkey

    hk = SimpleHotkey()
    assert hk.start("") is False          # 空串 = 不注册
    assert hk.start("alt+") is False      # 残缺段
    assert hk.start("alt+ctrl") is False  # 目标键是修饰键
    assert hk._hook is None


# ---------------------------------------------------------------- format_hotkey 展示规范化

def test_format_hotkey_basic():
    assert format_hotkey("alt+q") == "Alt+Q"
    assert format_hotkey("ctrl+alt+e") == "Ctrl+Alt+E"
    assert format_hotkey("Alt+Q") == "Alt+Q"      # 已规范的原样
    assert format_hotkey("ctrl+shift+f1") == "Ctrl+Shift+F1"
    assert format_hotkey("esc") == "Esc"
    assert format_hotkey("") == ""


def test_simple_hotkey_signal_queued_to_receiver_thread(qapp):
    """keyboard 钩子线程 emit → QObject 接收者必须排队到主线程执行。

    回归：接收者若非 QObject，Qt 走直连——回调在钩子线程跑，OCR 遮罩
    曾因此在非 GUI 线程创建窗口（未定义行为，实际表现为按热键无反应）。
    """
    import threading

    from PySide6.QtCore import QThread, QObject

    from app.core.hotkey import SimpleHotkey

    class Sink(QObject):
        def __init__(self):
            super().__init__()
            self.threads = []

        def on_fire(self):
            self.threads.append(QThread.currentThread())

    main_thread = QThread.currentThread()
    sink = Sink()
    hk = SimpleHotkey()
    hk.triggered.connect(sink.on_fire)

    fired = threading.Event()

    def hook_thread():
        hk._fire()  # 模拟 keyboard 库在钩子线程调 _fire
        fired.set()

    worker = threading.Thread(target=hook_thread)
    worker.start()
    worker.join(timeout=5)
    assert fired.is_set()
    assert sink.threads == []  # 没有直连在钩子线程执行，而是排队等主线程派发

    deadline = time.monotonic() + 5
    while not sink.threads and time.monotonic() < deadline:
        qapp.processEvents()
    assert len(sink.threads) == 1
    assert sink.threads[0] is main_thread  # 回调落在主线程


def test_hotkey_skips_own_clipboard_input_and_accepts_accessibility_input():
    import ctypes

    from app.core.hotkey import _KeyboardInput, keyboard_event
    from app.core.windows_hook import CLIPBOARD_COPY_TAG

    event = _KeyboardInput(0x11, 0, 0x10, 0, CLIPBOARD_COPY_TAG)
    assert keyboard_event(0x0100, ctypes.addressof(event)) is None
    event.extra_info = 0
    assert keyboard_event(0x0100, ctypes.addressof(event)) == (0x11, True)
