"""翻译弹窗：无边框置顶，锚定取词时的鼠标位置（流式重排不追实时鼠标），流式整块渲染，失焦自动关闭。

交互契约：
- show_translation(source) 后由 Translator 信号驱动 on_chunk/on_done/on_error
- 点外或按 Esc 收起，钉住后可用关闭按钮。
- 热键弹窗不抢焦点，Windows 鼠标按下事件可识别同一前台窗口内的外部点击。
- 朗读中的按钮变为「停止」，再点即停
- 错误态：错误文案进正文区（可选中复制），无关按钮隐藏
动效契约（时长/曲线全部取 theme.MOTION 令牌，禁写裸数字）：
- 出现 = show_animated()：淡入 + 短距离上浮；消失 = close_animated()：淡出后 hide
- 流式长高 = _fit_height() → _animate_height_to()：围绕锚点平滑生长（翻转侧向上长）
- on_done 两段式：纯译文先平滑长高，术语块延迟追加再小幅长高
- loading = 骨架条呼吸（motion.breathe 正弦）
"""

from __future__ import annotations

import ctypes
import html
import logging
import os
import sys
from ctypes import wintypes

from PySide6.QtCore import QEvent, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.core.vocabulary import TERM_SECTION_RE, parse_terms
from app.db import database
from app.ui.motion import animate, breathe
from app.ui.theme import MOTION, RADIUS, READING_FONTS, SHADOW, palette
from app.ui.widgets import IconButton

logger = logging.getLogger("ctrltrans.popup")

# 「点击其他程序关窗」兜底路依赖的 Win32 前台查询；非 Windows 仅保导入可测
if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _user32.GetForegroundWindow.restype = wintypes.HWND
    from app.core.windows_hook import WH_MOUSE_LL, WindowsHook

    _user32.WindowFromPoint.argtypes = [wintypes.POINT]
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, wintypes.LPDWORD]
else:
    _user32 = None

MOUSE_DOWN_MESSAGES = {0x0201, 0x0204, 0x0207, 0x020B}
SOURCE_PADDING_X = 8
HEADER_SPACING = 8
RESULT_PADDING_X = 8
RESULT_PADDING_Y = 2
# 弹窗离锚点的偏移 + SHADOW.margin 一起构成视觉间距（此前无阴影边距时是 24）
CURSOR_OFFSET = 12
RESULT_GROW_RATIO = 0.45  # 译文区高度上限 = 锚点屏可用高度的比例；小屏 120px 兜底
WINDOW_MAX_AVAIL_RATIO = 0.6  # 整窗高度上限 = 锚点屏可用高度的比例
GROW_THROTTLE_MS = 300  # 流式输出期间窗口跟随长高的最小间隔，防逐 chunk 抖动
FG_WATCH_MS = 200  # 前台切换监视轮询间隔：点击外部后至此内关闭，感知即时


def _fg_pid(hwnd: int) -> int:
    """前台窗口归属进程 pid（仅 win32 运行路径调用）。"""
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _derived_fs(fs: int) -> tuple[int, int]:
    """由用户正文字号推导辅助区字号：(小号, 术语号)。

    状态行/术语标题用小号（fs-2, 下限 12），术语正文略大（fs-1, 下限 13）
    ——术语是读外刊最需要看清的部分，不能比状态行还小。"""
    return max(fs - 2, 12), max(fs - 1, 13)


class TranslatePopup(QWidget):
    retry_requested = Signal(int, str)
    settings_requested = Signal(str)
    _outside_pressed = Signal(int)

    def __init__(self, cfg_getter, tts, parent: QWidget | None = None):
        super().__init__(parent)
        self._cfg_getter = cfg_getter
        self._tts = tts
        self._source = ""
        self._translated = ""
        self._task_id = -1
        self._retry_task = -1
        self._pinned = False
        self._p = palette("dark")   # 当前主题令牌，_apply_style 刷新；方法内统一用它不再各自查
        self._fs = 14               # 当前正文字号，同上
        self._speaking_btn: QPushButton | None = None
        self._pending_speak_btn: QPushButton | None = None
        self._auto_close_timer = QTimer(self)
        self._auto_close_timer.setSingleShot(True)
        self._auto_close_timer.timeout.connect(self.close_animated)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self._set_status(""))
        self._loading_timer = QTimer(self)
        self._loading_timer.setInterval(400)
        self._loading_timer.timeout.connect(self._tick_loading)
        self._loading_phase = "正在翻译"
        self._loading_dots = 0
        self._drag_pos = None
        self._dragged = False  # 用户手动拖过弹窗后，内容重排只改尺寸不再挪位置
        self._selection_area: QRect | None = None
        self._anchor = None  # 本次展示的锚点（取词瞬间的鼠标位置），重排围绕它而非实时鼠标
        self._grow_timer = QTimer(self)
        self._grow_timer.setSingleShot(True)
        self._grow_timer.setInterval(GROW_THROTTLE_MS)
        self._grow_timer.timeout.connect(self._fit_height)
        self._terms: list[tuple[str, str]] = []  # 当前译文的术语表，☆ 链接收藏用
        self._placeholder_active = False  # loading 占位生效中，首块 chunk 需替换而非追加
        self._message_active = False
        self._settings_page = ""
        self._source_expanded = False  # 原文预览展开全文中
        self._source_prefix = "原文"   # 当前预览的标题行（含取词方式后缀）
        # 动效句柄：动画对象必须被持有（无引用会被 GC 中途停止）
        self._show_anim = None    # 出现：淡入+上浮
        self._close_anim = None   # 消失：淡出
        self._grow_anim = None    # 高度平滑生长
        self._breathe_anim = None  # loading 骨架呼吸
        self._status_fade = None  # flash 状态淡入/淡出
        # on_done 两段式：纯译文先长高，术语块 dur_grow 后追加
        self._terms_timer = QTimer(self)
        self._terms_timer.setSingleShot(True)
        self._terms_timer.timeout.connect(self._append_terms)
        # 「点击其他程序关窗」兜底路：可见期间低频监视前台窗口切换，
        # 与 eventFilter 的 ApplicationDeactivate 互为快慢双路（_on_fg_tick）
        self._fg_watch_timer = QTimer(self)
        self._fg_watch_timer.setInterval(FG_WATCH_MS)
        self._fg_watch_timer.timeout.connect(self._on_fg_tick)
        self._fg_prev = 0
        self._dismiss_generation = 0
        self._native_id = 0
        self._mouse_hook = None
        if _user32 is not None and QGuiApplication.platformName() == "windows":
            self._mouse_hook = WindowsHook(WH_MOUSE_LL, self._on_mouse_event)
        self._outside_pressed.connect(self._dismiss_outside, Qt.ConnectionType.QueuedConnection)

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_DeleteOnClose, False)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        # 透明窗口本体：QSS 圆角真正裁剪窗口形状，四周留 SHADOW.margin 给阴影绘制
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        self._build_ui()
        self._apply_style()
        QApplication.instance().installEventFilter(self)
        if hasattr(tts, "state_changed"):
            tts.state_changed.connect(self._on_tts_state)

    # ---------------------------------------------------------------- UI

    def _build_ui(self) -> None:
        # 窗口本体透明，内容全部放进 shell（圆角 + 边框 + 阴影都在 shell 上）
        root = QVBoxLayout(self)
        root.setContentsMargins(SHADOW["margin"], SHADOW["margin"],
                                SHADOW["margin"], SHADOW["margin"])
        root.setSpacing(0)
        self._shell = QWidget(self)
        self._shell.setObjectName("shell")
        shadow = QGraphicsDropShadowEffect(self._shell)
        shadow.setBlurRadius(SHADOW["blur"])
        shadow.setOffset(0, SHADOW["dy"])
        shadow.setColor(QColor(0, 0, 0, SHADOW["alpha"]))
        self._shell.setGraphicsEffect(shadow)
        root.addWidget(self._shell)

        box = QVBoxLayout(self._shell)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(HEADER_SPACING)
        # 只读可滚动的原文预览：超长原文可展开看全文（QLabel 不可滚，120 字后无处看全）
        self.source_label = QTextBrowser()
        self.source_label.setObjectName("sourcePreview")
        self.source_label.setOpenExternalLinks(False)
        self.source_label.setOpenLinks(False)
        self.source_label.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.source_label.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.source_label.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.source_label.setFrameShape(QTextBrowser.NoFrame)
        self.source_label.setReadOnly(True)
        head.addWidget(self.source_label, 1)
        self._head_spacer = QWidget()
        self._head_spacer.setObjectName("headSpacer")
        self._head_spacer.hide()
        head.addWidget(self._head_spacer, 1)

        self.btn_expand = IconButton(
            "chevron-down", "查看全文", fg=self._p["text_dim"], hover=self._p["accent"])
        self.btn_expand.setVisible(False)  # 仅原文超预览上限时出现
        self.btn_expand.clicked.connect(self._toggle_source_expand)
        head.addWidget(self.btn_expand, 0, Qt.AlignTop)

        self.btn_pin = IconButton(
            "pin", "钉住：弹窗不再因点击其他程序而关闭",
            fg=self._p["text_dim"], hover=self._p["accent"])
        self.btn_pin.setCheckable(True)
        self.btn_pin.toggled.connect(self._on_pin_toggled)
        head.addWidget(self.btn_pin, 0, Qt.AlignTop | Qt.AlignRight)
        self.btn_close = IconButton("x", "关闭（Esc）", fg=self._p["text_dim"], hover=self._p["accent"])
        self.btn_close.clicked.connect(self.close_animated)
        head.addWidget(self.btn_close, 0, Qt.AlignTop | Qt.AlignRight)
        box.addLayout(head)

        self.result_view = QTextBrowser()
        self.result_view.setOpenExternalLinks(False)
        self.result_view.setOpenLinks(False)  # 术语 ☆ 链接只发 anchorClicked，不做导航
        self.result_view.anchorClicked.connect(self._on_anchor)
        self.result_view.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.result_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.result_view.setFrameShape(QTextBrowser.NoFrame)
        box.addWidget(self.result_view, 1)

        # loading 骨架：与 result_view 同位互斥显示（首 token 前的"正在成形"感）
        self._loading_widget = QWidget()
        self._loading_widget.setVisible(False)
        sk = QVBoxLayout(self._loading_widget)
        sk.setContentsMargins(4, 10, 4, 2)
        sk.setSpacing(10)
        self._skeleton_rows: list[tuple[QLabel, float]] = []
        for ratio in (0.92, 0.78, 0.55):  # 宽度递减，模拟译文段落的形态
            bar = QLabel()
            bar.setObjectName("skBar")
            bar.setFixedHeight(12)
            sk.addWidget(bar)
            self._skeleton_rows.append((bar, ratio))
        self._loading_hint = QLabel("翻译中")
        self._loading_hint.setObjectName("skHint")
        sk.addWidget(self._loading_hint)
        box.addWidget(self._loading_widget, 1)

        self.status_label = QLabel()
        self.status_label.setVisible(False)  # 空状态不占行高，窗口高度贴合内容
        self._status_effect = QGraphicsOpacityEffect(self.status_label)
        self._status_effect.setOpacity(1.0)
        self.status_label.setGraphicsEffect(self._status_effect)
        box.addWidget(self.status_label)

        self._actions = btns = QHBoxLayout()
        btns.setSpacing(4)
        fg, accent = self._p["text_dim"], self._p["accent"]
        self.btn_speak_source = IconButton(
            "volume-2", "朗读原文（朗读中再点停止）", fg=fg, hover=accent, label="读原文")
        self.btn_speak_trans = IconButton(
            "volume-2", "朗读译文（朗读中再点停止）", fg=fg, hover=accent, label="读译文")
        self.btn_star = IconButton("star", "收藏整段原文到生词本", fg=fg, hover=accent)
        # 复制是最高频动作：保留主按钮实底，图标用 accent_text 色
        self.btn_copy = IconButton(
            "copy", "复制译文", fg=self._p["accent_text"], hover=self._p["accent_text"])
        self.btn_copy.setObjectName("primary")
        self.btn_retry = IconButton("rotate-cw", "重试（绕过缓存强制重译）", fg=fg, hover=accent)
        for b in (self.btn_speak_source, self.btn_speak_trans, self.btn_star, self.btn_retry):
            btns.addWidget(b)
        self.btn_settings = QPushButton("配置翻译服务")
        self.btn_settings.setObjectName("primary")
        self.btn_settings.hide()
        self.btn_settings.clicked.connect(lambda: self.settings_requested.emit(self._settings_page))
        self.btn_settings.clicked.connect(self.close_animated)
        btns.addWidget(self.btn_settings)
        self.btn_recover = QPushButton("重试")
        self.btn_recover.setObjectName("primary")
        self.btn_recover.hide()
        self.btn_recover.clicked.connect(self._retry)
        btns.addWidget(self.btn_recover)
        btns.addStretch(1)
        btns.addWidget(self.btn_copy)
        box.addLayout(btns)

        self.btn_speak_source.clicked.connect(
            lambda: self._toggle_speak("en", self.btn_speak_source))
        self.btn_speak_trans.clicked.connect(
            lambda: self._toggle_speak("zh", self.btn_speak_trans))
        self.btn_star.clicked.connect(self._star)
        self.btn_copy.clicked.connect(self._copy)
        self.btn_retry.clicked.connect(self._retry)

    def _apply_style(self) -> None:
        cfg = self._cfg_getter().get("popup", {})
        self._p = palette(cfg.get("theme", "dark"))
        self._fs = int(cfg.get("font_size", 14))
        self._target_opacity = float(cfg.get("opacity", 0.96))
        p, fs = self._p, self._fs
        fs_small, _ = _derived_fs(fs)
        family = READING_FONTS.get(cfg.get("font_style"), READING_FONTS["sans"])
        self.setWindowOpacity(self._target_opacity)
        self.setMinimumWidth(int(cfg.get("width", 480)))
        self.setMaximumWidth(int(cfg.get("width", 480)) + 160)
        self.setStyleSheet(f"""
            TranslatePopup {{ background: transparent; }}
            #shell {{
                background: {p['panel']};
                border: 1px solid {p['border']};
                border-radius: {RADIUS['lg']}px;
            }}
            QWidget#headSpacer {{ background: transparent; }}
            QLabel {{ background: transparent; border: none; }}
            QLabel#skBar {{
                background: {p['border']};
                border-radius: {RADIUS['xs']}px;
            }}
            QLabel#skHint {{ color: {p['text_dim']}; }}
            /* 原文预览是 QTextBrowser 不是 QLabel（此前 QLabel#sourcePreview 从不命中，
               预览块裸奔用正文字号/正文色，和译文区一个视觉权重）。id 选择器直接命中。 */
            #sourcePreview {{
                background: {p['source_bg']};
                border-radius: {RADIUS['sm']}px;
                padding: 6px {SOURCE_PADDING_X}px;
                font-size: {fs_small}px;
                font-family: {family};
                color: {p['text_dim']};
            }}
            QTextBrowser {{
                background: transparent; border: none;
                padding: {RESULT_PADDING_Y}px {RESULT_PADDING_X}px;
                font-size: {fs}px; color: {p['text']};
                font-family: {family};
                selection-background-color: {p['accent']};
            }}
            IconButton {{
                background: transparent;
                border: 1px solid transparent;
                border-radius: {RADIUS['sm']}px;
                padding: 0px 2px;
                font-size: {min(fs_small, 14)}px;
            }}
            IconButton:hover {{ background: {p['panel2']}; }}
            IconButton:pressed {{ background: {p['panel2']}; }}
            IconButton:focus {{ border-color: {p['accent']}; }}
            IconButton:disabled {{ background: transparent; }}
            IconButton#primary {{ background: {p['accent']}; }}
            IconButton#primary:hover, IconButton#primary:pressed {{ background: {p['accent_hover']}; }}
            IconButton#primary:focus {{ border-color: {p['accent_text']}; }}
        """)
        for b in (self.btn_speak_source, self.btn_speak_trans, self.btn_star,
                  self.btn_retry, self.btn_pin, self.btn_expand, self.btn_close):
            b.set_colors(p["text_dim"], p["accent"])
        self.btn_copy.set_colors(p["accent_text"], p["accent_text"])
        if self._source and not self._source_expanded and not self.source_label.isHidden():
            self._set_source_preview(self._source, self._source_prefix)
        # 主题/字号变化后按当前内容重排高度；空窗口回到基线（各展示路径会自行重设）
        if self._message_active:
            self._fit_message()
        elif self.result_view.toPlainText().strip():
            self._fit_height()
        else:
            self.result_view.setFixedHeight(60)

    # ---------------------------------------------------------------- 生命周期

    def show_animated(self) -> None:
        """从下方轻微上浮并淡入。

        用 setWindowOpacity 而非 QGraphicsOpacityEffect——后者对带
        StaysOnTop 的顶层窗口在 Windows 上有渲染回退风险。"""
        if self._close_anim is not None:
            self._close_anim.stop()
            self._close_anim = None
        if self._show_anim is not None:
            self._show_anim.stop()
        base_x, base_y = self.x(), self.y()
        slide = MOTION["slide_in"]
        target = self._target_opacity

        def _apply(v: float) -> None:
            self.setWindowOpacity(v * target)
            self.move(base_x, base_y + round(slide * (1 - v)))

        self.setWindowOpacity(0.0)
        self.move(base_x, base_y + slide)
        self.show()
        self.raise_()
        self._show_anim = animate(
            _apply, 0.0, 1.0, MOTION["dur_in"], MOTION["ease_std"],
            done=lambda: self.setWindowOpacity(target))

    def close_animated(self) -> None:
        """全部关闭路径的统一出口：淡出后才 hide()。

        幂等：淡出进行中重复的关闭请求直接忽略（失焦事件与前台监视双路
        几乎必然先后到达，重启淡出会把关闭拉长 ≤ 一个轮询间隔）。
        动画期间被再次 show_animated 会 stop 本动画并清空句柄，不冲突；
        stop() 不触发 finished，done=hide 不会误执行。"""
        if not self.isVisible():
            return
        if self._close_anim is not None:
            return
        self._task_id = -1  # 已开始关闭，忽略后续翻译回调对浮层的更新
        if self._show_anim is not None:
            self._show_anim.stop()
            self._show_anim = None
        start = self.windowOpacity()
        if start <= 0.01:  # 已近乎不可见（如被中断在半途），直接收
            self.hide()
            return
        self._close_anim = animate(
            self.setWindowOpacity, start, 0.0, MOTION["dur_out"], "OutQuad",
            done=self.hide)

    def _show_skeleton(self) -> None:
        """loading 骨架：宽度递减的圆角灰条 + 呼吸（正弦透明度循环）。"""
        inner = self.width() - 2 * (SHADOW["margin"] + 14) - 8
        for bar, ratio in self._skeleton_rows:
            bar.setFixedWidth(max(120, int(inner * ratio)))
        self.result_view.setVisible(False)
        self._loading_widget.setVisible(True)
        if self._breathe_anim is not None:  # 上一轮 loading 的呼吸先停（其闭包指向将被替换的 effect）
            self._breathe_anim.stop()
            self._breathe_anim = None
        self._loading_widget.setGraphicsEffect(QGraphicsOpacityEffect(self._loading_widget))
        self._loading_widget.graphicsEffect().setOpacity(0.55)
        self._breathe_anim = breathe(
            self._loading_widget.graphicsEffect().setOpacity,
            MOTION["breathe_ms"], 0.55, 0.95)

    def _hide_skeleton(self) -> None:
        if self._breathe_anim is not None:
            self._breathe_anim.stop()
            self._breathe_anim = None
        self._loading_widget.setVisible(False)
        self._loading_widget.setGraphicsEffect(None)
        self.result_view.setVisible(True)

    def _set_source_preview(self, source: str, prefix: str) -> None:
        """按可用宽度显示一行原文，溢出时提供省略号和展开入口。"""
        self._source = source
        self.source_label.show()
        self._head_spacer.hide()
        self._source_expanded = False
        self._source_prefix = prefix
        width = (self._content_width() - self.btn_pin.width() - self.btn_close.width() - 2 * HEADER_SPACING
                 - 2 * SOURCE_PADDING_X - 2 * int(self.source_label.document().documentMargin()))
        line = " ".join(source.split())
        metrics = self.source_label.fontMetrics()
        truncated = metrics.horizontalAdvance(line) > width or line != source.strip()
        if truncated:
            width -= self.btn_expand.width() + HEADER_SPACING
        text = metrics.elidedText(line, Qt.TextElideMode.ElideRight, width)
        self.btn_expand.set_icon("chevron-down")
        self.btn_expand.setToolTip("查看原文全文")
        self.btn_expand.setAccessibleName("查看原文全文")
        self.btn_expand.setVisible(truncated)
        fs_tiny = max(self._fs - 4, 10)
        self.source_label.setHtml(
            f"<div style='font-size:{fs_tiny}px;color:{self._p['text_dim']};'>"
            f"{html.escape(prefix)}</div>"
            f"<div style='margin-top:1px;'>{html.escape(text)}</div>")
        self.source_label.setMaximumHeight(max(56, self._fs * 3 + 12))
        self.source_label.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def _toggle_source_expand(self) -> None:
        """展开/收起全文：展开后内部滚动，窗口随内容重排。"""
        self._source_expanded = not self._source_expanded
        if self._source_expanded:
            self.btn_expand.set_icon("chevron-up")
            self.btn_expand.setToolTip("收起原文")
            self.btn_expand.setAccessibleName("收起原文")
            fs_tiny = max(self._fs - 4, 10)
            full_text = html.escape(self._source).replace("\n", "<br/>")
            self.source_label.setHtml(
                f"<div style='font-size:{fs_tiny}px;color:{self._p['text_dim']};'>"
                f"{html.escape(self._source_prefix)}</div>"
                f"<div style='margin-top:1px;'>{full_text}</div>")
            self.source_label.setMaximumHeight(160)
            self.source_label.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        else:
            self._set_source_preview(self._source, self._source_prefix)
        if self._message_active:
            self._fit_message()
        else:
            self.adjustSize()
            self._fit_height()

    def _reset_for_show(self, selection_area: QRect | None = None) -> None:
        self._task_id = self._retry_task = -1
        self._message_active = False
        self._dismiss_generation += 1
        self._dragged = False
        self._selection_area = selection_area
        self._anchor = selection_area.center() if selection_area is not None else QCursor.pos()
        self._loading_timer.stop()
        self._status_timer.stop()
        self._grow_timer.stop()
        if self._grow_anim is not None:
            self._grow_anim.stop()
            self._grow_anim = None
        self.btn_settings.hide()
        self.btn_recover.hide()
        self._actions.setContentsMargins(0, 0, 0, 0)

    def show_translation(self, source: str, task_id: int, *, method: str = "",
                         kind: str = "translate", selection_area: QRect | None = None,
                         recognizing: bool = False) -> None:
        self._source = source
        self._translated = ""
        self._terms = []
        self._terms_timer.stop()
        self._reset_for_show(selection_area)
        self._task_id = self._retry_task = task_id
        self._placeholder_active = True
        if recognizing:
            self.source_label.hide()
            self._head_spacer.show()
            self.btn_expand.hide()
        else:
            self._set_source_preview(source, "截图原文" if method == "ocr" else "原文")
        self.result_view.setFixedHeight(60)
        self._loading_phase = ("正在识别截图" if recognizing else
                               "正在解释术语" if kind == "term" else "正在翻译")
        self._loading_dots = 0
        self._loading_hint.setText(self._loading_phase)
        self._loading_timer.start()
        self._set_status("")
        self.btn_speak_source.setVisible(bool(source))
        for button in (self.btn_speak_trans, self.btn_star, self.btn_copy, self.btn_retry):
            button.hide()
        self.btn_star.set_icon("star")
        self._place_near_anchor()
        self._show_skeleton()
        self.show_animated()
        self._start_auto_close(self._cfg_getter())

    def show_recognized_text(self, text: str, task_id: int, *, kind: str) -> None:
        if task_id != self._task_id:
            return
        self._set_source_preview(text, "截图原文")
        self.btn_speak_source.show()
        self._loading_phase = "正在解释术语" if kind == "term" else "正在翻译"
        self._loading_dots = 0
        self._loading_hint.setText(self._loading_phase)
        self._place_near_anchor()

    def show_result(self, source: str, translated: str) -> None:
        """历史/生词本回看：直接展示已有译文，不发翻译请求（重试可重新发起）。"""
        cfg = self._cfg_getter()
        self._source = source
        self._translated = translated
        self._terms_timer.stop()
        self._reset_for_show()
        self._placeholder_active = False
        self._set_source_preview(source, "原文")
        self.source_label.setVisible(True)
        self._hide_skeleton()
        self.result_view.setFixedHeight(60)  # 清掉上次残留的 fixed 高度，再由 _fit_height 按内容定
        self._terms = parse_terms(translated or "")
        self.result_view.setHtml(_format_result(translated or "（无译文）", self._p, self._terms, fs=self._fs))
        self._set_status("")
        for b in (self.btn_speak_source, self.btn_speak_trans, self.btn_star,
                  self.btn_copy, self.btn_retry):
            b.setVisible(True)
            b.setEnabled(True)
        self.btn_star.set_icon("star")  # 同 show_translation：实心星残留复位

        self._fit_height()
        self.show_animated()
        self._start_auto_close(cfg)

    def show_message(self, message: str, error: bool = True, keep_context: bool = False,
                     settings_page: str = "", *, source: str = "") -> None:
        p = self._p
        if keep_context:
            self._task_id = -1
            self._grow_timer.stop()
            if self._grow_anim is not None:
                self._grow_anim.stop()
                self._grow_anim = None
        else:
            self._reset_for_show()
            self._source = ""
        self._translated = ""
        self._terms = []
        self._terms_timer.stop()
        self._placeholder_active = False
        self._message_active = True
        if source:
            self._set_source_preview(source, "原文")
        elif not keep_context:
            self.source_label.setPlainText("")
            self.source_label.hide()
            self._head_spacer.show()
            self.btn_expand.hide()
        self._loading_timer.stop()
        self._auto_close_timer.stop()
        self._hide_skeleton()
        color = p["error"] if error else p["text"]
        self.result_view.setHtml(f"<div style='color:{color};'>{html.escape(message)}</div>")
        if self._status_fade is not None:
            self._status_fade.stop()
        self._status_timer.stop()
        self.status_label.hide()
        self.btn_speak_source.setVisible(bool(self._source) and self._cfg_getter().get("tts", {}).get("enabled", True))
        for b in (self.btn_speak_trans, self.btn_star, self.btn_copy, self.btn_retry):
            b.setVisible(False)
        self._actions.setContentsMargins(RESULT_PADDING_X + int(self.result_view.document().documentMargin()), 0, 0, 0)
        self._settings_page = settings_page
        self.btn_settings.setText("配置截图识别" if settings_page == "trigger" else "配置翻译服务")
        self.btn_recover.setVisible(keep_context and self._retry_task >= 0 and not settings_page)
        self.btn_settings.setVisible(bool(settings_page))

        was_visible = self.isVisible()
        if self._show_anim is not None:
            self._show_anim.stop()
            self._show_anim = None
        self._fit_message()
        if was_visible and self._close_anim is None:
            self.setWindowOpacity(self._target_opacity)
        else:
            self.show_animated()
        logger.info("popup showing message: %s", message[:60])

    def _content_width(self) -> int:
        outer = self.layout().contentsMargins()
        inner = self._shell.layout().contentsMargins()
        return self.minimumWidth() - outer.left() - outer.right() - inner.left() - inner.right()

    def _fit_message(self) -> None:
        """以当前错误态的布局定尺寸，避免带入上一状态的空白高度。"""
        width = self.minimumWidth()
        text_width = self._content_width() - 2 * RESULT_PADDING_X
        # QTextBrowser 会在布局完成前把实时文档的宽度改回旧视口宽度。
        doc = self.result_view.document().clone()
        doc.setTextWidth(text_width)
        max_height = int(self._avail_geometry().height() * RESULT_GROW_RATIO)
        self.result_view.setFixedHeight(min(int(doc.size().height()) + 2 * RESULT_PADDING_Y + 2, max_height))
        height = self.sizeHint().height()
        self.resize(width, height)
        if not self._dragged:
            self.move(*self._placement(width, height, self._avail_geometry()))

    def _avail_geometry(self):
        """锚点所在屏的可用区域（已扣任务栏）；锚点屏失效时回退主屏。"""
        screen = QGuiApplication.screenAt(self._anchor) or QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def _place_near_anchor(self) -> None:
        avail = self._avail_geometry()
        self.adjustSize()
        # 高度跟 sizeHint 走（译文区已按内容 fixed），不再设地板值——短内容小窗口
        w, h = self.width(), min(self.sizeHint().height(), int(avail.height() * 0.6))
        self.resize(w, h)
        self.move(*self._placement(w, h, avail))

    def _placement(self, width: int, height: int, avail) -> tuple[int, int]:
        if self._selection_area is not None:
            return _place_by_selection(self._selection_area, width, height, avail)
        return _compute_placement(self._anchor.x(), self._anchor.y(), width, height, avail)

    def _fit_height(self) -> None:
        """译文区高度贴合内容（带上限），窗口平滑长高，长译文内部滚动。

        每帧重算 placement：正常侧往下长高（y 不动），翻转到锚点上方时
        顶边随高度增长上移——"围绕锚点长高"而不是只改右下角。"""
        doc = self.result_view.document()
        doc.setTextWidth(self.result_view.viewport().width())  # 同步触发重新排版
        text_h = int(doc.size().height()) + 8
        max_grow = max(int(self._avail_geometry().height() * RESULT_GROW_RATIO), 120)
        # chrome = 窗口高度 − 译文区高度（head/按钮/边距/阴影边距之和，布局常量）。
        # 必须在 setFixedHeight 之前用旧布局值算：setFixedHeight 后 height() 已同步
        # 变化，再算就成 target = 当前高度（自相抵消，动画永不触发——曾踩过）。
        chrome = self.height() - self.result_view.height()
        content_h = min(max(text_h, 60), max_grow)
        # fixed 而非 minimum：sizeHint 不再被 QTextBrowser 默认值撑大，窗口才收得回去
        self.result_view.setFixedHeight(content_h)
        target = min(content_h + chrome,
                     int(self._avail_geometry().height() * WINDOW_MAX_AVAIL_RATIO))
        self._animate_height_to(target, chrome)

    def _animate_height_to(self, target_h: int, chrome: int) -> None:
        """窗口高度 → target_h 平滑过渡；拖拽态只长高不挪位。

        chrome 由调用方在改 result_view 高度前算好传入（动画每帧用
        h - chrome 反推译文区高度）；每帧手动设置不等布局激活，视觉逐帧
        正确；动画中途来了新目标直接从当前值重启。"""
        if self._grow_anim is not None:
            self._grow_anim.stop()
            self._grow_anim = None
        w = self.width()
        avail = self._avail_geometry() if self._anchor else None
        dragged = self._dragged

        def _apply(v: float) -> None:
            h = int(round(v))
            self.resize(w, h)
            self.result_view.setFixedHeight(max(h - chrome, 20))
            if not dragged and avail is not None:
                self.move(*self._placement(w, h, avail))

        start = float(self.height())
        if not self.isVisible() or abs(target_h - start) <= 2:
            _apply(float(target_h))  # 首帧/微调不动画，直接就位
            return
        self._grow_anim = animate(
            _apply, start, float(target_h), MOTION["dur_grow"], MOTION["ease_std"])

    def _start_auto_close(self, cfg: dict) -> None:
        secs = int(cfg.get("popup", {}).get("auto_close_s", 0))
        if secs > 0:
            self._auto_close_timer.start(secs * 1000)
        else:
            self._auto_close_timer.stop()

    # ---------------------------------------------------------------- 翻译回调（由 main 接线）

    def on_chunk(self, piece: str, task_id: int) -> None:
        if task_id != self._task_id:
            return
        if self._auto_close_timer.isActive():
            self._restart_auto_close_on_activity()
        replaced = self._placeholder_active  # 占位被本块替换时，块尾不再追加（否则首块显示两遍）
        if replaced:
            self._loading_timer.stop()
            self._hide_skeleton()
            self.result_view.setPlainText(piece)  # 替换 loading 占位
            self.result_view.moveCursor(QTextCursor.MoveOperation.End)  # setPlainText 会把光标重置到开头
            self._placeholder_active = False
        sb = self.result_view.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 8
        if not replaced:
            self.result_view.insertPlainText(piece)
        if at_bottom:
            sb.setValue(sb.maximum())
        # 流式期间窗口跟随长高，但按节流间隔收着长——不逐 chunk 重排抖动
        if not self._grow_timer.isActive():
            self._grow_timer.start()

    def on_done(self, text: str, task_id: int) -> bool:
        if task_id != self._task_id:
            return False
        self._loading_timer.stop()
        self._grow_timer.stop()  # 完成态直接重排，作废可能还挂着的节流重排
        self._hide_skeleton()    # 缓存命中时无 on_chunk，占位可能还挂着
        self._translated = text
        self._terms = parse_terms(text)
        # 两段式：先渲染纯译文平滑长高；有术语时延迟 dur_grow 再追加——
        # 一次"纯文本→富文本+术语块"的视觉大跳拆成两次柔和的小动作
        body = html.escape(TERM_SECTION_RE.split(text)[0].strip()).replace("\n", "<br/>")
        self.result_view.setHtml(body)
        for b in (self.btn_speak_trans, self.btn_star, self.btn_copy, self.btn_retry):
            b.show()
            b.setEnabled(True)
        self._fit_height()
        self._set_status("")
        if self._terms:
            self._terms_timer.start(MOTION["dur_grow"])
        return self.isVisible()

    def _append_terms(self) -> None:
        """on_done 第二段：追加术语块（带 ☆ 收藏链接）再小幅长高。"""
        if not self._terms or not self.isVisible():
            return
        self.result_view.setHtml(
            _format_result(self._translated, self._p, self._terms, fs=self._fs))
        self._fit_height()

    def on_error(self, message: str, task_id: int) -> None:
        if task_id != self._task_id:
            return
        self.show_message(message, keep_context=True)

    def on_fallback_started(self, task_id: int) -> None:
        """主服务失败、备用服务接管：复位占位机制（首个备用 chunk 整体替换
        主服务可能已输出的半截译文），并提示用户正在切换。"""
        if task_id != self._task_id:
            return
        self._placeholder_active = True
        self._flash_status("主服务失败，切换备用服务重试…")

    # ---------------------------------------------------------------- 按钮

    def _toggle_speak(self, lang: str, btn: QPushButton) -> None:
        if self._tts is None:
            return
        if btn in (self._speaking_btn, self._pending_speak_btn):
            self._tts.stop()
            return
        text = self._source if lang == "en" else self._translated
        if self._tts.speak(text, lang):
            self._pending_speak_btn = btn
            btn.set_icon("stop", self._p["accent"])

    def _on_tts_state(self, state: str) -> None:
        if state == "playing" and self._pending_speak_btn is not None:
            self._speaking_btn, self._pending_speak_btn = self._pending_speak_btn, None
        elif state != "playing":
            for btn in (self._speaking_btn, self._pending_speak_btn):
                if btn is not None:
                    btn.set_icon("volume-2")
            self._speaking_btn = self._pending_speak_btn = None
            if state.startswith("error:") and self.isVisible():
                self._set_status(state[6:], error=True)

    def _star(self) -> None:
        word = self._source.strip()
        if not word:
            return
        note = self._translated.strip()[:400]
        try:
            database.upsert_word(word[:500], note=note, context="")
            self._flash_status("已加入生词本")
            self.btn_star.set_icon("star-filled", self._p["accent"])
            self.btn_star.bounce()
            self.btn_star.setEnabled(False)
        except Exception as e:
            self._set_status(f"收藏失败：{e}", error=True)

    def _on_anchor(self, url) -> None:
        """术语行 ☆ 链接：单条收藏 (word=术语, note=含义, context=所在原文)。"""
        s = url.toString()
        if not s.startswith("term:"):
            return
        try:
            word, meaning = self._terms[int(s[5:])]
        except (ValueError, IndexError):
            return
        try:
            database.upsert_word(word, note=meaning, context=self._source.strip()[:200])
            self._flash_status(f"已收藏术语：{word[:30]}")
        except Exception as e:
            self._set_status(f"收藏失败：{e}", error=True)

    def _copy(self) -> None:
        text = self._translated or self._source
        QApplication.clipboard().setText(text)
        self._flash_status("已复制" + ("译文" if self._translated else "原文"))

    def _retry(self) -> None:
        if self._source or self._retry_task >= 0:
            self.retry_requested.emit(self._retry_task, self._source)

    def _on_pin_toggled(self, on: bool) -> None:
        self._pinned = on
        if self._mouse_hook is not None:
            if on:
                self._mouse_hook.stop()
            elif self.isVisible():
                self._native_id = int(self.winId())
                self._mouse_hook.start()
        if on:
            self.btn_pin.set_icon("pin-filled", self._p["accent"])
            self.btn_pin.setAccessibleName("取消钉住")
            self.btn_pin.setToolTip("已钉住：点击其他程序不再关闭")
        else:
            self.btn_pin.set_icon("pin")
            self.btn_pin.setAccessibleName("钉住")
            self.btn_pin.setToolTip("钉住：弹窗不再因点击其他程序而关闭")

    # ---------------------------------------------------------------- 杂项

    def _tick_loading(self) -> None:
        """骨架下方提示文字的三点跳动；首个 chunk 到达（占位被替换）后自停。"""
        if not self._placeholder_active:
            self._loading_timer.stop()
            return
        self._loading_dots = (self._loading_dots + 1) % 4
        self._loading_hint.setText(f"{self._loading_phase}{'.' * self._loading_dots}")

    def _set_status(self, text: str, error: bool = False) -> None:
        p = self._p
        fs_small, _ = _derived_fs(self._fs)
        color = p["error"] if error else (p["accent"] if text else p["text_dim"])
        was_visible = self.status_label.isVisible()
        self.status_label.setText(html.escape(text))
        if self._status_fade is not None:
            self._status_fade.stop()
            self._status_fade = None
        if text:
            self.status_label.setStyleSheet(f"color: {color}; font-size: {fs_small}px;")
            self.status_label.setVisible(True)  # 空文本不占行高；有文本立刻占位再淡入
            if not was_visible:  # 从无到有：淡入（已可见的内容刷新不重放动画）
                self._status_effect.setOpacity(0.0)
                self._status_fade = animate(
                    self._status_effect.setOpacity, 0.0, 1.0,
                    MOTION["dur_micro"], MOTION["ease_std"])
            else:
                self._status_effect.setOpacity(1.0)  # 可能停在淡出半途，拉回全显
        elif was_visible:  # 从有到无：淡出后再释放行高
            self._status_fade = animate(
                self._status_effect.setOpacity, self._status_effect.opacity(), 0.0,
                MOTION["dur_fade_status"], "OutQuad",
                done=self.status_label.hide)

    def _flash_status(self, text: str) -> None:
        self._set_status(text)
        self._status_timer.start(2000)

    def _restart_auto_close_on_activity(self) -> None:
        cfg = self._cfg_getter()
        secs = int(cfg.get("popup", {}).get("auto_close_s", 0))
        if secs > 0:
            self._auto_close_timer.start(secs * 1000)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.close_animated()
        super().keyPressEvent(event)

    # 无边框窗口的拖拽移动：按住窗口空白处（非文本/按钮区域）拖动。
    # 子控件会吃掉自己区域内的鼠标事件，不会干扰文本选择与按钮点击。
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            self._dragged = True
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
        if self._dragged:
            # 拖出屏外时拉回：按窗口中心找屏，夹进该屏可用区
            geo = self.frameGeometry()
            screen = (QGuiApplication.screenAt(geo.center())
                      or QGuiApplication.primaryScreen())
            x, y = _clamp_into(geo.left(), geo.top(),
                               geo.width(), geo.height(), screen.availableGeometry())
            if (x, y) != (geo.left(), geo.top()):
                self.move(x, y)
        super().mouseReleaseEvent(event)

    def eventFilter(self, obj, event) -> bool:
        if self.isVisible() and not self._pinned:
            if event.type() == QEvent.ApplicationDeactivate:
                self.close_animated()
            elif (event.type() == QEvent.MouseButtonPress and isinstance(obj, QWidget)
                  and obj.window() is not self):
                self.close_animated()
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if _user32 is not None:
            self._fg_prev = 0
            self._on_fg_tick()
            self._fg_watch_timer.start()
        if self._mouse_hook is not None and not self._pinned:
            self._native_id = int(self.winId())
            self._mouse_hook.start()

    def _on_mouse_event(self, message: int, address: int) -> None:
        if message in MOUSE_DOWN_MESSAGES:
            point = ctypes.cast(address, ctypes.POINTER(wintypes.POINT)).contents
            hit = _user32.WindowFromPoint(point)
            if hit != self._native_id and _user32.GetAncestor(hit, 2) != self._native_id:
                self._outside_pressed.emit(self._dismiss_generation)

    def _dismiss_outside(self, generation: int) -> None:
        if generation == self._dismiss_generation and not self._pinned:
            self.close_animated()

    def _on_fg_tick(self) -> None:
        """前台切换检测：前台句柄变化且新前台不属于本进程 → 未钉住即关。

        为什么需要这条路：热键在后台进程触发，Windows 前台锁会静默拒绝
        activateWindow()，应用从未激活过——ApplicationDeactivate 这个
        「激活→失活」边沿事件在首次点击外部时不会发出，弹窗因此关不掉
        （用户须先点一下弹窗激活它）。前台句柄变化是更底层的信号，与
        应用激活与否无关，首次点击即可捕获。

        语义与失焦路同构：切到本进程窗口（弹窗自身/设置/词库）不关，
        用户不动（前台无变化）不关；拿不到前台（锁屏等过渡态）跳过。
        """
        hwnd = _user32.GetForegroundWindow()
        if not hwnd or hwnd == self._fg_prev:
            return
        prev, self._fg_prev = self._fg_prev, hwnd
        if prev == 0 or self._pinned:
            return  # 基线缺失仅记录；钉住不受外部切换影响
        if _fg_pid(hwnd) != os.getpid():
            self.close_animated()

    def hideEvent(self, event) -> None:
        self._dismiss_generation += 1
        self._task_id = -1
        if self._mouse_hook is not None:
            self._mouse_hook.stop()
        self._auto_close_timer.stop()
        self._status_timer.stop()
        self._loading_timer.stop()
        self._grow_timer.stop()
        self._terms_timer.stop()
        self._fg_watch_timer.stop()
        if self._tts is not None:
            self._tts.stop()
        # 在途动画全部终止（stop 不触发 finished，无误回调），句柄清空
        for attr in ("_show_anim", "_close_anim", "_grow_anim",
                     "_breathe_anim", "_status_fade"):
            anim = getattr(self, attr)
            if anim is not None:
                anim.stop()
                setattr(self, attr, None)
        super().hideEvent(event)


def _place_by_selection(area: QRect, width: int, height: int, avail) -> tuple[int, int]:
    anchors = (
        (area.right() + CURSOR_OFFSET, area.top()),
        (area.left(), area.bottom() + CURSOR_OFFSET),
        (area.left() - width - CURSOR_OFFSET, area.top()),
        (area.left(), area.top() - height - CURSOR_OFFSET),
    )
    positions = [_clamp_into(x, y, width, height, avail) for x, y in anchors]

    def overlap(position: tuple[int, int]) -> int:
        intersection = QRect(*position, width, height).intersected(area)
        return intersection.width() * intersection.height()

    return min(positions, key=overlap)


def _compute_placement(ax: int, ay: int, w: int, h: int, avail) -> tuple[int, int]:
    """锚点右下优先放置，右/底出屏翻转到锚点左侧/上方。纯几何，avail 为 QRect。"""
    x, y = ax + CURSOR_OFFSET, ay + CURSOR_OFFSET
    if x + w > avail.right():
        x = ax - w - CURSOR_OFFSET
    if y + h > avail.bottom():
        y = max(avail.top(), ay - h - CURSOR_OFFSET)
    return x, y


def _clamp_into(ax: int, ay: int, w: int, h: int, avail) -> tuple[int, int]:
    """把 (ax, ay) 左上角、w×h 的矩形夹回 avail 内；矩形本身超出时贴左上。纯几何。"""
    x = max(avail.left(), min(ax, avail.right() - w))
    y = max(avail.top(), min(ay, avail.bottom() - h))
    return x, y


def _format_result(text: str, p: dict, terms: list[tuple[str, str]] | None = None,
                   fs: int = 14) -> str:
    """译文完成后渲染：'【术语】' 段落做轻微强调，每行行首 ☆ 链接可单条收藏。

    fs 为用户正文字号，术语标题/正文从它推导——此前写死 12/13px，
    用户调大字号时术语区不跟随，同一屏两种尺度。"""
    accent, border, body_color = p["accent"], p["border"], p["text"]
    fs_small, fs_term = _derived_fs(fs)
    parts = TERM_SECTION_RE.split(text)
    body = html.escape(parts[0].strip()).replace("\n", "<br/>")
    if len(parts) > 1:
        if terms is None:
            terms = parse_terms(text)
        rows = []
        for i, (word, meaning) in enumerate(terms):
            line = html.escape(f"{word} — {meaning}" if meaning else word)
            rows.append(
                f"<a href='term:{i}' style='color:{accent};text-decoration:none;'>☆</a> {line}"
            )
        terms_html = "<br/>".join(rows)
        body += (
            f"<div style='margin-top:10px;padding-top:8px;border-top:1px solid {border};'>"
            f"<span style='color:{accent};font-weight:600;font-size:{fs_small}px;'>术语</span>"
            f"<span style='color:{accent};font-size:{fs_small}px;'> · 点 ☆ 收藏</span>"
            f"<div style='white-space:pre-wrap;margin:4px 0 0;"
            f"color:{body_color};font-size:{fs_term}px;line-height:1.7;'>{terms_html}</div></div>"
        )
    return f"<div style='line-height:1.55;'>{body}</div>"
