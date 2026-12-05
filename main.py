"""CtrlTranslate 入口：组装所有服务并接线。

数据流：双击 Ctrl → 取词 → 弹窗 → 流式翻译 → （可选）TTS / 落库。
"""

from __future__ import annotations

import base64
import faulthandler
import logging
import sys
import traceback
from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, QRect, Qt, QTimer, QUrl, QtMsgType, qInstallMessageHandler
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from app import __version__
from app.config import DATA_DIR, load_config, save_config
from app.core.autostart import is_enabled as autostart_enabled
from app.core.autostart import reconcile as reconcile_autostart
from app.core.autostart import set_enabled as set_autostart
from app.core.backup import BackupService
from app.core.capture import TextCaptureService, get_foreground_app
from app.core.singleton import SingleInstance
from app.core.hotkey import HotkeyService, SimpleHotkey, format_hotkey
from app.core.translator import Translator, configuration_error, render_text_template
from app.core.tts import TTSService
from app.core.update import UpdateChecker, is_newer
from app.core.vocabulary import archive_terms, parse_terms, record_history
from app.db import database
from app.logger import setup_logger
from app.ui.library import LibraryWindow
from app.ui.overlay import ScreenshotOverlay
from app.ui.popup import TranslatePopup
from app.ui.settings import SettingsDialog
from app.ui.theme import build_qss, palette
from app.ui.tray import TrayController

DEFAULT_TERM_PROMPT = (
    "请解释计算机科研领域的专业术语「{text}」。\n"
    "第一行先给一句话通俗定义（50 字以内，中英对照术语名）；\n"
    "随后简练展开：它是什么、典型使用场景或例子。\n"
    "若回答涉及其他值得了解的专业术语，在最后另起「【术语】」段落，"
    "每行一条，格式：术语 — 一句话解释。"
)


@dataclass(frozen=True)
class TranslationRequest:
    source: str
    method: str
    source_app: str
    kind: str = "translate"
    png: bytes | None = None
    area: QRect | None = None


def load_icon() -> QIcon:
    # 开发环境：项目 assets/；打包后：_MEIPASS/assets/ 或 exe 同级
    from pathlib import Path

    candidates = [
        Path(getattr(sys, "_MEIPASS", "")) / "assets" / "icon.png",
        Path(sys.argv[0]).resolve().parent / "assets" / "icon.png",
        Path(__file__).resolve().parent / "assets" / "icon.png",
    ]
    for c in candidates:
        if c.exists():
            icon = QIcon(str(c))
            icon.addFile(str(c))  # 显式挂一份默认尺寸，托盘/窗口/任务栏取同一图标
            return icon
    return QIcon()


class CtrlApp(QObject):
    """必须继承 QObject：热键/取词/更新检查的信号都从工作线程 emit，
    接收者带主线程亲和（QObject）Qt 才会排队回主线程执行；否则是直连——
    回调在钩子线程里直接建 GUI 对象（如 OCR 遮罩），违反 Qt 线程规则。"""

    def __init__(self, qapp: QApplication):
        super().__init__()
        self.qapp = qapp
        self.cfg = load_config()

        # 基础
        self.logger = setup_logger()
        database.init_db()

        # 服务
        self.translator = Translator(self._cfg)
        self.tts = TTSService(self._cfg)
        self.capture = TextCaptureService(self._cfg)
        self.hotkey = HotkeyService(
            interval_ms=int(self.cfg["trigger"]["interval_ms"]),
            key=self.cfg["trigger"].get("key", "ctrl"),
        )
        self.popup = TranslatePopup(self._cfg, self.tts)
        self.ocr_hotkey = SimpleHotkey()
        self.term_hotkey = SimpleHotkey()
        self.backup = BackupService()

        # 会话状态
        self._pending_capture: tuple[int, str, str] | None = None
        self._request: TranslationRequest | None = None
        self._request_id = -1
        self._archived = False
        self._overlay_kind = "translate"
        self._library: LibraryWindow | None = None
        self._settings: SettingsDialog | None = None
        self._overlay: ScreenshotOverlay | None = None

        # 托盘
        self.tray = TrayController(
            load_icon(),
            enabled=self.cfg["trigger"]["enabled"],
            key=self.cfg["trigger"].get("key", "ctrl"),
            theme=self.cfg["popup"]["theme"],
        )
        # 先按持久化的意图修复注册表漂移（勾选后被测试/清理工具删键 → 补写），
        # 再以注册表实际状态初始化勾选框
        self.tray.set_autostart_checked(reconcile_autostart(self.cfg.get("autostart")))

        # 更新检查
        self.updater = UpdateChecker()
        self.updater.done.connect(self._on_update_info)
        self.updater.failed.connect(self._on_update_failed)
        self._update_manual = False
        self._update_pending = False
        self._release_url = ""
        self.tray.message_clicked.connect(self._open_release_page)

        self._wire()

        qapp.setStyleSheet(build_qss(palette(self.cfg["popup"]["theme"])))

    def _cfg(self) -> dict:
        return self.cfg

    # ---------------------------------------------------------------- 接线

    def _wire(self) -> None:
        self.hotkey.triggered.connect(self.on_hotkey, Qt.ConnectionType.QueuedConnection)
        self.capture.captured.connect(self.on_captured)
        self.capture.failed.connect(self.on_capture_failed)
        self.translator.chunk.connect(self.popup.on_chunk)
        self.translator.finished.connect(self.on_translated)
        self.translator.failed.connect(self.popup.on_error)
        self.translator.fallback_started.connect(self.popup.on_fallback_started)
        self.translator.ocr_text_ready.connect(self.on_ocr_text)
        self.popup.retry_requested.connect(self.on_retry)
        self.popup.settings_requested.connect(self.open_settings)
        self.tray.settings_requested.connect(self.open_settings)
        self.tray.library_requested.connect(self.open_library)
        self.tray.ocr_requested.connect(self.on_ocr)
        self.tray.term_ocr_requested.connect(self.on_term_ocr)
        self.ocr_hotkey.triggered.connect(self.on_ocr, Qt.ConnectionType.QueuedConnection)
        self.term_hotkey.triggered.connect(self.on_term, Qt.ConnectionType.QueuedConnection)
        self.tray.enabled_changed.connect(self.on_enabled_changed)
        self.tray.autostart_changed.connect(self.on_autostart_changed)
        self.tray.check_update_requested.connect(self._check_update)
        self.tray.about_requested.connect(self.open_about)
        self.tray.quit_requested.connect(self.quit)

    def start(self) -> None:
        self.tray.show()
        enabled = self.cfg["trigger"].get("enabled", True)
        if enabled:
            if not self.hotkey.start():
                self.tray.notify("启动失败", "全局键盘钩子初始化失败（权限不足？）", 6)
        self._sync_ocr_hotkey()
        self._sync_term_hotkey()
        self.tray.set_combo_hotkeys(*self._combo_hotkey_labels())
        self.tray.act_ocr.setEnabled(self.cfg.get("ocr", {}).get("enabled", True))
        self.tray.act_term_ocr.setEnabled(self.cfg.get("term", {}).get("enabled", True))
        if configuration_error(self.cfg):
            QTimer.singleShot(
                900,
                lambda: self.tray.notify(
                    "CtrlTranslate 已启动",
                    "双击 Ctrl 翻译选中文字。请先到 托盘菜单 → 设置 填写 API Key"
                    "（推荐智谱 GLM Flash，免费且国内直连）。",
                    8,
                ),
            )
        QTimer.singleShot(5000, lambda: self._check_update(manual=False))  # 静默查一次

    # ---------------------------------------------------------------- 事件链

    def on_hotkey(self) -> None:
        if self.cfg["trigger"].get("enabled", True):
            self._capture_text("translate")

    def on_term(self) -> None:
        if self.cfg.get("term", {}).get("enabled", True):
            self._capture_text("term")

    def _capture_text(self, kind: str) -> None:
        if self._overlay is not None or (kind == "term" and not self._check_configuration()):
            return
        source_app = get_foreground_app()
        capture_id = self.capture.capture()
        if capture_id is not None:
            self._pending_capture = (capture_id, kind, source_app)

    def on_capture_failed(self, capture_id: int, message: str) -> None:
        if self._pending_capture is None or self._pending_capture[0] != capture_id:
            return
        _, kind, _ = self._pending_capture
        self._pending_capture = None
        if kind == "term":
            self.on_term_ocr()
        elif self._check_configuration():
            self.popup.show_message(message)

    def on_captured(self, capture_id: int, text: str, method: str) -> None:
        if self._pending_capture is None or self._pending_capture[0] != capture_id:
            return
        _, kind, source_app = self._pending_capture
        self._pending_capture = None
        self._submit(TranslationRequest(text, method, source_app, kind))

    def _check_configuration(self, *, image: bool = False, keep_context: bool = False, source: str = "") -> bool:
        message = configuration_error(self.cfg, image=image)
        if message is None:
            return True
        page = "trigger" if image and configuration_error(self.cfg) is None else "provider"
        if source:
            self.tts.stop()
        self.popup.show_message(message, keep_context=keep_context, settings_page=page, source=source)
        return False

    def _submit(self, request: TranslationRequest, *, force: bool = False) -> None:
        recognizing = request.png is not None and not request.source
        source = request.source if request.method != "ocr" and request.kind == "translate" and not force else ""
        if not self._check_configuration(image=recognizing, keep_context=force, source=source):
            return
        term_prompt = None
        if request.kind == "term":
            custom = self.cfg.get("prompts", {}).get("term", "").strip()
            term_prompt = custom or DEFAULT_TERM_PROMPT

        self.tts.stop()
        if recognizing:
            image_b64 = base64.b64encode(request.png).decode("ascii")
            task_id = self.translator.translate_image(
                image_b64, followup_prompt=term_prompt, use_cache=not force)
        else:
            payload = render_text_template(term_prompt, request.source) if term_prompt else request.source
            task_id = self.translator.translate(payload, use_cache=not force, raw=bool(term_prompt))
        self._request, self._request_id = request, task_id
        self._archived = False
        self.popup.show_translation(
            request.source, task_id, method=request.method, kind=request.kind,
            selection_area=request.area, recognizing=recognizing)

    def on_retry(self, task_id: int, source: str) -> None:
        if task_id < 0 and source:
            self._submit(TranslationRequest(source, "", "历史记录"), force=True)
        elif task_id == self._request_id and self._request is not None:
            self._submit(self._request, force=True)

    def on_ocr(self) -> None:
        self._launch_overlay("translate")

    def on_term_ocr(self) -> None:
        self._launch_overlay("term")

    def _launch_overlay(self, kind: str) -> None:
        key = "term" if kind == "term" else "ocr"
        if not self.cfg.get(key, {}).get("enabled", True) or self._overlay is not None:
            return
        if not self._check_configuration(image=True):
            return
        self._pending_capture = None
        self.capture.cancel()
        self.popup.hide()
        self._overlay_kind = kind
        overlay = self._overlay = ScreenshotOverlay(kind=kind)
        overlay.selected.connect(self._on_ocr_selected)
        overlay.cancelled.connect(self._discard_overlay)
        overlay.failed.connect(self._on_ocr_failed)
        # Let Windows remove the tray menu and the previous popup before grabbing pixels.
        QTimer.singleShot(0, overlay, overlay.show)

    def _on_ocr_selected(self, png: bytes) -> None:
        if self._overlay is None:
            return
        area = self._overlay.selection_area
        self._discard_overlay()
        self._submit(TranslationRequest("", "ocr", "OCR", self._overlay_kind, png, area))

    def _on_ocr_failed(self, message: str) -> None:
        self._discard_overlay()
        self.popup.show_message(message)

    def _discard_overlay(self) -> None:
        if self._overlay is not None:
            self._overlay.deleteLater()
            self._overlay = None

    def on_ocr_text(self, text: str, task_id: int) -> None:
        if task_id != self._request_id or self._request is None:
            return
        self._request = replace(self._request, source=text, png=None)
        self.popup.show_recognized_text(text, task_id, kind=self._request.kind)

    def _combo_hotkey_labels(self) -> tuple[str, str]:
        """(OCR, 术语) 热键的规范化展示串；功能停用或热键留空时该侧为空串。"""
        ocr = self.cfg.get("ocr", {})
        term = self.cfg.get("term", {})
        ocr_hk = format_hotkey(ocr.get("hotkey", "")) if ocr.get("enabled", True) else ""
        term_hk = format_hotkey(term.get("hotkey", "")) if term.get("enabled", True) else ""
        return ocr_hk, term_hk

    def _sync_ocr_hotkey(self) -> None:
        """按当前配置注册/注销 OCR 截图热键（空串 = 禁用）。"""
        ocr = self.cfg.get("ocr", {})
        hotkey = ocr.get("hotkey", "") if ocr.get("enabled", True) else ""
        if hotkey and not self.ocr_hotkey.start(hotkey):
            self.tray.notify("OCR 热键", f"热键「{hotkey}」注册失败（格式无效或被占用）", 5)
        elif not hotkey:
            self.ocr_hotkey.stop()

    def _sync_term_hotkey(self) -> None:
        """按当前配置注册/注销术语解释热键（空串 = 禁用）。"""
        term = self.cfg.get("term", {})
        hotkey = term.get("hotkey", "") if term.get("enabled", True) else ""
        if hotkey and not self.term_hotkey.start(hotkey):
            self.tray.notify("术语解释热键", f"热键「{hotkey}」注册失败（格式无效或被占用）", 5)
        elif not hotkey:
            self.term_hotkey.stop()

    def on_translated(self, translated: str, task_id: int) -> None:
        shown = self.popup.on_done(translated, task_id)
        request = self._request
        if request is None or task_id != self._request_id or self._archived:
            return
        self._archived = True
        record_history(self.cfg, request.source, translated, request.source_app)
        self._archive_terms_if_enabled(request, translated)
        tts_cfg = self.cfg.get("tts", {})
        if tts_cfg.get("enabled") and tts_cfg.get("auto_play") and shown:
            use_source = request.method != "ocr" and tts_cfg.get("auto_play_what", "source") == "source"
            self.tts.speak(request.source if use_source else translated)

    def _archive_terms_if_enabled(self, request: TranslationRequest, translated: str) -> None:
        if request.kind != "term" or not self.cfg.get("term", {}).get("auto_archive", True):
            return
        word = request.source.strip()
        definition = translated.strip().splitlines()[0][:200] if translated.strip() else ""
        for sep in (" — ", "—", " - "):
            if sep in definition:
                tail = definition.split(sep, 1)[1].strip()
                if tail:
                    definition = tail
                break
        rows = [(word[:500], definition)] if word else []
        rows.extend(parse_terms(translated))
        n = archive_terms(rows, context=word[:200])
        if n:
            self.logger.info("terms archived (%s): %d", request.kind, n)

    # ---------------------------------------------------------------- 窗口

    def open_settings(self, page: str = "") -> None:
        if self._settings is None:
            dlg = SettingsDialog(self.cfg, self.translator, backup=self.backup)
            dlg.config_saved.connect(self.on_config_saved)
            dlg.finished.connect(lambda _=0: self._settings_closed())
            self._settings = dlg
            dlg.show()
        self._settings.raise_()
        if page:
            self._settings.activateWindow()
            self._settings.focus_configuration(page)

    def _settings_closed(self) -> None:
        self._settings = None

    def open_library(self) -> None:
        if self._library is None:
            self._library = LibraryWindow(theme=self.cfg["popup"]["theme"], popup=self.popup)
        self._library.set_theme(self.cfg["popup"]["theme"])
        self._library.refresh()
        self._library.show()
        self._library.raise_()
        self._library.activateWindow()

    # ---------------------------------------------------------------- 更新与关于

    def _check_update(self, manual: bool = True) -> None:
        self._update_manual = self._update_manual or manual
        if not self._update_pending:
            self._update_pending = True
            self.updater.start()

    def _on_update_info(self, latest: str, url: str) -> None:
        self._update_pending = False
        manual, self._update_manual = self._update_manual, False
        self._release_url = url
        if is_newer(latest, __version__):
            self.tray.notify(
                "发现新版本",
                f"v{latest} 已发布（当前 v{__version__}）。点击本通知打开下载页。",
                10,
            )
        elif manual:
            self.tray.notify("检查更新", f"已是最新版本 v{__version__}", 5)

    def _on_update_failed(self, msg: str) -> None:
        self._update_pending = False
        manual, self._update_manual = self._update_manual, False
        if manual:
            self.tray.notify(
                "检查更新",
                "无法获取最新版本（仓库私有 / 尚无发布 / 网络不通）",
                5,
            )

    def _open_release_page(self) -> None:
        if self._release_url:
            QDesktopServices.openUrl(QUrl(self._release_url))

    def open_about(self) -> None:
        QMessageBox.about(
            None,
            "关于 CtrlTranslate",
            f"<b>CtrlTranslate</b> v{__version__}<br><br>"
            "双击触发键划词翻译 · 屏幕截图 OCR · 流式输出 · 术语收藏 · 生词本导出 Anki · WebDAV 备份<br><br>"
            f'<a href="https://github.com/techdou/CtrlTranslate">'
            f"github.com/techdou/CtrlTranslate</a>",
        )

    # ---------------------------------------------------------------- 配置变更

    def on_config_saved(self, new_cfg: dict) -> None:
        # 设置页保存的是打开时的 deepcopy 快照：托盘勾选自启写入的意图较新，
        # 整包替换会把它回退掉（丢自愈记录）——以运行时值为准回填
        if "autostart" in self.cfg:
            new_cfg["autostart"] = self.cfg["autostart"]
        try:
            save_config(new_cfg)
        except OSError as exc:
            self.logger.error("could not save settings: %s", exc)
            QMessageBox.warning(self._settings, "保存失败", "无法写入配置，请检查数据目录的权限和可用空间。")
            return
        self.cfg = new_cfg

        self.hotkey.set_interval(int(new_cfg["trigger"]["interval_ms"]))
        self.hotkey.set_key(new_cfg["trigger"].get("key", "ctrl"))
        enabled = new_cfg["trigger"].get("enabled", True)
        if enabled:
            self.hotkey.start()
        else:
            self.hotkey.stop()
        self.tray.set_enabled(enabled)
        self.tray.set_trigger_key(new_cfg["trigger"].get("key", "ctrl"))
        self._sync_ocr_hotkey()
        self._sync_term_hotkey()
        self.tray.set_combo_hotkeys(*self._combo_hotkey_labels())
        self.tray.act_ocr.setEnabled(new_cfg.get("ocr", {}).get("enabled", True))
        self.tray.act_term_ocr.setEnabled(new_cfg.get("term", {}).get("enabled", True))
        self.popup._apply_style()
        self.qapp.setStyleSheet(build_qss(palette(new_cfg["popup"]["theme"])))
        self.tray.set_theme(new_cfg["popup"]["theme"])
        if self._library is not None:
            self._library.set_theme(new_cfg["popup"]["theme"])
        if self._settings is not None:
            self._settings.show_saved()

    def on_enabled_changed(self, enabled: bool) -> None:
        current = self.cfg["trigger"]["enabled"]
        new_cfg = dict(self.cfg, trigger=dict(self.cfg["trigger"], enabled=enabled))
        try:
            save_config(new_cfg)
        except OSError:
            self.tray.set_enabled(current)
            self.tray.notify("取词设置", "无法保存开关，请检查数据目录。")
            return
        self.cfg = new_cfg
        if enabled:
            self.hotkey.start()
        else:
            self.hotkey.stop()
            if self._pending_capture is not None and self._pending_capture[1] == "translate":
                self._pending_capture = None
                self.capture.cancel()
            self.tts.stop()
            self.popup.close_animated()
        self.tray.set_enabled(enabled)

    def on_autostart_changed(self, on: bool) -> None:
        previous = autostart_enabled()
        if set_autostart(on):
            new_cfg = dict(self.cfg, autostart=on)
            try:
                save_config(new_cfg)
            except OSError:
                set_autostart(previous)
                self.tray.notify("开机自启", "无法保存设置，请检查数据目录。")
            else:
                self.cfg = new_cfg
        else:
            self.tray.notify("开机自启", "无法写入开机自启设置。")
        self.tray.set_autostart_checked(autostart_enabled())

    def quit(self) -> None:
        self.qapp.quit()

    def shutdown(self) -> None:
        self.hotkey.stop()
        self.ocr_hotkey.stop()
        self.term_hotkey.stop()
        self.tts.stop()
        self.capture.cancel()
        self.translator.cancel_all()
        if self._overlay is not None:
            self._overlay.cancel()
        self.popup.hide()


def _install_crash_guards() -> None:
    """异常兜底三件套：excepthook / faulthandler / qInstallMessageHandler。

    windowed exe 里 sys.stderr 是 None（PyInstaller 5+ 行为），PySide6 槽内
    未捕获异常、线程异常、native 崩溃默认全部无痕蒸发——"功能莫名失灵、
    查无实锤"的根源。全部改落 ~/.ctrltrans/logs/。"""
    logger = setup_logger()

    # 1. native 崩溃（segv / access violation）的调用栈转储
    try:
        log_dir = DATA_DIR / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        f = open(log_dir / "faulthandler.log", "a", encoding="utf-8")
        faulthandler.enable(file=f)
        globals()["_faultlog_keepalive"] = f  # 文件必须保持打开（fd 被持有）
    except Exception:
        logger.warning("faulthandler unavailable", exc_info=True)

    # 2. 主线程/daemon 线程未捕获的 Python 异常
    def _excepthook(exc_type, exc, tb):
        logging.getLogger("ctrltrans.crash").error(
            "unhandled exception: %s",
            "".join(traceback.format_exception(exc_type, exc, tb)))

    sys.excepthook = _excepthook

    # 3. Qt 内部警告/错误（多媒体后端失败、QObject 生命周期）
    _qt_level = {
        QtMsgType.QtDebugMsg: logging.DEBUG,
        QtMsgType.QtInfoMsg: logging.INFO,
        QtMsgType.QtWarningMsg: logging.WARNING,
        QtMsgType.QtCriticalMsg: logging.ERROR,
        QtMsgType.QtFatalMsg: logging.CRITICAL,
    }

    def _qt_handler(mode, context, message):
        logging.getLogger("ctrltrans.qt").log(
            _qt_level.get(mode, logging.WARNING),
            "%s (%s:%s)", message, context.file, context.line)

    qInstallMessageHandler(_qt_handler)


def main() -> int:
    _install_crash_guards()
    QApplication.setApplicationName("CtrlTranslate")
    app = QApplication(sys.argv)
    app.setWindowIcon(load_icon())  # 任务栏/标题栏统一应用图标（托盘另有实例）
    app.setQuitOnLastWindowClosed(False)

    # 单实例：第二实例唤醒主实例弹设置窗后静默退出（双击 exe = "打开程序"意图被满足）
    single = SingleInstance()
    if not single.acquire():
        single.notify_primary()
        return 0
    app.aboutToQuit.connect(single.release)

    ctrl = CtrlApp(app)
    app.aboutToQuit.connect(ctrl.shutdown)
    ctrl.start()
    single.activated.connect(ctrl.open_settings)
    ctrl.logger.info("application ready")
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
