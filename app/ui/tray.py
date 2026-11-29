"""系统托盘：功能开关与入口。"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QSignalBlocker, Signal
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from app.ui.icons import get_icon
from app.ui.theme import palette

logger = logging.getLogger("ctrltrans.tray")

KEY_LABELS = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift"}


class TrayController(QObject):
    settings_requested = Signal()
    library_requested = Signal()
    ocr_requested = Signal()
    enabled_changed = Signal(bool)
    autostart_changed = Signal(bool)
    check_update_requested = Signal()
    about_requested = Signal()
    message_clicked = Signal()     # 托盘气泡被点击（转发 QSystemTrayIcon.messageClicked）
    quit_requested = Signal()
    term_ocr_requested = Signal()       # 术语截图解释：框选屏幕区域 → 识别 → 解释

    def __init__(self, icon: QIcon, enabled: bool = True, key: str = "ctrl",
                 parent: QObject | None = None, *, theme: str = "dark"):
        super().__init__(parent)
        self._key_label = KEY_LABELS.get(key, KEY_LABELS["ctrl"])
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip(f"CtrlTranslate · 双击 {self._key_label} 划词翻译")

        # 挂 self 防 GC：setContextMenu 不转移所有权，局部变量丢弃后 parentless
        # QMenu 存在被回收风险（托盘菜单点击无响应）
        self._menu = menu = QMenu()
        self.act_enable = QAction(f"启用双击 {self._key_label} 取词", menu)
        self.act_enable.setCheckable(True)
        self.act_enable.setChecked(enabled)
        self.act_enable.toggled.connect(self.enabled_changed.emit)

        self.act_autostart = QAction("开机自启", menu)
        self.act_autostart.setCheckable(True)
        self.act_autostart.toggled.connect(self.autostart_changed.emit)

        act_settings = QAction("设置…", menu)
        act_settings.triggered.connect(self.settings_requested.emit)
        act_library = QAction("历史与生词本…", menu)
        act_library.triggered.connect(self.library_requested.emit)
        self.act_ocr = QAction("屏幕截图翻译…", menu)
        self.act_ocr.triggered.connect(self.ocr_requested.emit)
        self.act_term_ocr = QAction("术语截图解释…", menu)
        self.act_term_ocr.triggered.connect(self.term_ocr_requested.emit)
        act_update = QAction("检查更新…", menu)
        act_update.triggered.connect(self.check_update_requested.emit)
        act_about = QAction("关于 CtrlTranslate", menu)
        act_about.triggered.connect(self.about_requested.emit)
        act_quit = QAction("退出", menu)
        act_quit.triggered.connect(self.quit_requested.emit)
        self._menu_icons = {
            act_settings: "settings-2",
            act_library: "book-open",
            self.act_ocr: "selection-translate",
            self.act_term_ocr: "book-open-text",
        }
        self.set_theme(theme)

        menu.addAction(self.act_enable)
        menu.addAction(self.act_autostart)
        menu.addSeparator()
        menu.addAction(act_settings)
        menu.addAction(act_library)
        menu.addAction(self.act_ocr)
        menu.addAction(self.act_term_ocr)
        menu.addSeparator()
        menu.addAction(act_update)
        menu.addAction(act_about)
        menu.addSeparator()
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_activated)
        self.tray.messageClicked.connect(self.message_clicked.emit)

    def set_autostart_checked(self, on: bool) -> None:
        with QSignalBlocker(self.act_autostart):
            self.act_autostart.setChecked(on)

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.settings_requested.emit()

    def show(self) -> None:
        self.tray.show()

    def set_theme(self, theme: str) -> None:
        color = palette(theme)["text_dim"]
        for action, name in self._menu_icons.items():
            action.setIcon(get_icon(name, color))

    def notify(self, title: str, message: str, seconds: int = 4) -> None:
        self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, seconds * 1000)

    def set_enabled(self, enabled: bool) -> None:
        with QSignalBlocker(self.act_enable):
            self.act_enable.setChecked(enabled)
        self.tray.setToolTip(
            f"CtrlTranslate · 双击 {self._key_label} 划词翻译"
            if enabled
            else "CtrlTranslate · 已暂停（托盘菜单可启用）"
        )

    def set_trigger_key(self, key: str) -> None:
        """触发键变更后同步菜单与 tooltip 文案（不改勾选状态）。"""
        self._key_label = KEY_LABELS.get(key, KEY_LABELS["ctrl"])
        self.act_enable.setText(f"启用双击 {self._key_label} 取词")
        if self.act_enable.isChecked():
            self.tray.setToolTip(f"CtrlTranslate · 双击 {self._key_label} 划词翻译")

    def set_combo_hotkeys(self, ocr_hotkey: str, term_hotkey: str) -> None:
        """组合热键标注进菜单项（如「屏幕截图翻译…\tAlt+Q」）；空串 = 不显示。"""
        self.act_ocr.setText(f"屏幕截图翻译…\t{ocr_hotkey}" if ocr_hotkey else "屏幕截图翻译…")
        self.act_term_ocr.setText(
            f"术语截图解释…\t{term_hotkey}" if term_hotkey else "术语截图解释…")
