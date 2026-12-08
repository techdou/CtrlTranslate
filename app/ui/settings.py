"""设置界面：左分类侧栏（图标 + 滑动指示条）+ 右侧卡片式分组表单。

启用类总闸用 ToggleSwitch 滑动开关（接口对齐 QCheckBox，调用方无感）；
保存后发 config_saved 信号（完整配置对象），按钮短暂停留「✓ 已保存」再关闭。
"""

from __future__ import annotations

import copy

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import PROVIDER_PRESETS
from app.core.hotkey import format_hotkey
from app.core.thinking import thinking_protocol
from app.ui.icons import get_icon
from app.ui.motion import animate
from app.ui.theme import MOTION, RADIUS, READING_FONTS, build_qss, palette
from app.ui.widgets import ChevronComboBox, ChevronSpinBox, ShortcutHint, ToggleSwitch

# edge-tts 常用音色（中英各留几个，够用不堆全表）
VOICE_ZH = [
    "zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural", "zh-CN-YunyangNeural",
    "zh-CN-XiaoyiNeural", "zh-TW-HsiaoChenNeural",
]
VOICE_EN = [
    "en-US-AriaNeural", "en-US-GuyNeural", "en-US-JennyNeural",
    "en-GB-SoniaNeural", "en-US-RyanNeural",
]
RATES = ["-30%", "-15%", "+0%", "+15%", "+30%"]
VOLUMES = ["-50%", "-30%", "-15%", "+0%"]  # edge-tts 音量为 ±N% 格式，放大无效只提供降档


class SettingsDialog(QDialog):
    config_saved = Signal(dict)

    def __init__(self, cfg: dict, translator, backup=None, parent=None):
        super().__init__(parent)
        self._orig = copy.deepcopy(cfg)
        self.cfg = copy.deepcopy(cfg)
        self._translator = translator
        self._backup = backup  # BackupService（main 持有）；None 时自建，测试/独立打开用
        if self._backup is None:
            from app.core.backup import BackupService
            self._backup = BackupService()
        self._backup.action_result.connect(self._on_backup_action)
        self._backup.snapshot_ready.connect(self._on_snapshot_ready)
        self.setWindowTitle("CtrlTranslate 设置")
        self.resize(760, 540)
        self._build_ui()
        self._apply_theme()

    # ---------------------------------------------------------------- 布局

    def _build_ui(self) -> None:
        root = QHBoxLayout()  # 不带 parent，最后统一 setLayout
        self.pages = QStackedWidget()

        p = palette(self.cfg["popup"]["theme"])
        self.nav = QListWidget()
        self._nav_rows: dict[str, int] = {}
        self._nav_icon_names: list[str] = []
        for key, label, icon_name in [
            ("provider", "翻译服务", "languages"),
            ("tts", "语音播报", "volume-2"),
            ("trigger", "触发与取词", "mouse-pointer-click"),
            ("popup", "弹窗外观", "palette"),
            ("data", "历史与数据", "database"),
            ("backup", "数据备份", "cloud-upload"),
        ]:
            self._nav_rows[key] = self.nav.count()
            self.nav.addItem(QListWidgetItem(get_icon(icon_name, p["text_dim"]), label))
            self._nav_icon_names.append(icon_name)
        self.nav.setIconSize(QSize(16, 16))
        self.nav.setFixedWidth(168)

        self.pages.addWidget(self._page_provider())
        self.pages.addWidget(self._page_tts())
        self.pages.addWidget(self._page_trigger())
        self.pages.addWidget(self._page_popup())
        self.pages.addWidget(self._page_data())
        self.pages.addWidget(self._page_backup())

        root.addWidget(self.nav)
        root.addWidget(self.pages, 1)

        # 侧栏选中指示条：3px accent 竖条浮在视口上，切换时滑动过去（替代旧的
        # 静态左边框）。WA_TransparentForMouseEvents 不挡点击
        self._nav_indicator = QFrame(self.nav.viewport())
        self._nav_indicator.setFixedSize(3, 18)
        self._nav_indicator.setStyleSheet(f"background: {p['accent']}; border-radius: 1px;")
        self._nav_indicator.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._nav_indicator.show()
        self._nav_indicator.raise_()
        self._nav_anim = None
        self._page_fade = None
        self._faded_page = None

        self.nav.setCurrentRow(0)
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        self.pages.currentChanged.connect(self._fade_in_page)

        btns = QHBoxLayout()
        self.btn_save = QPushButton("保存")
        self.btn_save.setObjectName("primary")
        self.btn_save.clicked.connect(self._save)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btns.addStretch(1)
        btns.addWidget(btn_cancel)
        btns.addWidget(self.btn_save)

        wrap = QVBoxLayout()
        wrap.addLayout(root, 1)
        wrap.addLayout(btns)
        self.setLayout(wrap)

    def _page(self, title: str) -> tuple[QVBoxLayout, QWidget]:
        """页骨架：页标题 + 纵向卡片容器（各页往 vbox 里加 _card）。"""
        page = QWidget()
        v = QVBoxLayout(page)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(12)
        head = QLabel(title)
        head.setObjectName("sectionTitle")
        v.addWidget(head)
        return v, page

    def _card(self, v: QVBoxLayout, title: str | None = None) -> QFormLayout:
        """圆角卡片容器：可选组标题 + 表单。组间靠卡片与留白分隔，不再平铺到底。"""
        card = QFrame()
        card.setObjectName("card")
        cv = QVBoxLayout(card)
        cv.setContentsMargins(16, 12, 16, 14)
        cv.setSpacing(8)
        if title:
            t = QLabel(title)
            t.setObjectName("cardTitle")
            cv.addWidget(t)
        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        cv.addLayout(form)
        v.addWidget(card)
        return form

    def _mk_toggle(self, checked: bool) -> ToggleSwitch:
        """启用类总闸的统一形态；颜色随当前主题（保存换主题后重开对话框生效）。"""
        p = palette(self.cfg["popup"]["theme"])
        return ToggleSwitch(checked, accent=p["accent"], track_off=p["border"])

    # ---- 侧栏与页面切换的微动效 ----

    def _on_nav_changed(self, row: int) -> None:
        self.pages.setCurrentIndex(row)
        p = palette(self.cfg["popup"]["theme"])
        for i, name in enumerate(self._nav_icon_names):  # 选中项图标点亮 accent
            color = p["accent"] if i == row else p["text_dim"]
            self.nav.item(i).setIcon(get_icon(name, color))
        self._move_nav_indicator(row, animate_it=True)

    def _move_nav_indicator(self, row: int, animate_it: bool) -> None:
        item = self.nav.item(row)
        if item is None:
            return
        rect = self.nav.visualItemRect(item)
        if not rect.isValid():  # 布局未完成（构造期）时由 showEvent 补定位
            return
        y = rect.center().y() - self._nav_indicator.height() // 2
        if not animate_it:
            self._nav_indicator.move(0, y)
            return
        if self._nav_anim is not None:
            self._nav_anim.stop()
        self._nav_anim = animate(
            lambda v: self._nav_indicator.move(0, round(v)),
            float(self._nav_indicator.y()), float(y),
            MOTION["dur_micro"], MOTION["ease_std"])

    def _fade_in_page(self, index: int) -> None:
        """页面切换淡入；播完即卸 effect（离屏渲染路径常驻会让后续滚动发糊）。"""
        w = self.pages.widget(index)
        if w is None:
            return
        if self._page_fade is not None:
            self._page_fade.stop()  # stop 不触发 finished，旧页的清理在这里兜
            self._page_fade = None
            if self._faded_page is not None and self._faded_page is not w:
                self._faded_page.setGraphicsEffect(None)
                self._faded_page = None
        eff = QGraphicsOpacityEffect(w)
        w.setGraphicsEffect(eff)
        self._faded_page = w

        def _cleanup() -> None:
            if self._faded_page is w:
                w.setGraphicsEffect(None)
                self._faded_page = None

        self._page_fade = animate(eff.setOpacity, 0.0, 1.0,
                                  MOTION["dur_in"], "OutQuad", done=_cleanup)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 布局完成后补指示条初始定位（构造期 visualItemRect 还没算出有效矩形）
        QTimer.singleShot(0, lambda: self._move_nav_indicator(self.nav.currentRow(), False))

    def focus_configuration(self, page: str) -> None:
        self.nav.setCurrentRow(self._nav_rows[page])
        if page == "trigger":
            field = self.cb_ocr_model
        elif not self.ed_base_url.text().strip() or not self.cb_model.currentText().strip():
            self.btn_advanced.setChecked(True)
            field = self.ed_base_url if not self.ed_base_url.text().strip() else self.cb_model
        else:
            field = self.ed_api_key
        scroll = self.pages.currentWidget()
        scroll.ensureWidgetVisible(field)
        field.setFocus()

    # ---------------------------------------------------------------- 各页

    def _page_provider(self) -> QWidget:
        p = self.cfg["provider"]
        vbox, page = self._page("翻译服务")

        self.cb_preset = ChevronComboBox()
        for key, preset in PROVIDER_PRESETS.items():
            label = preset["label"] + ("  · 需代理" if preset["needs_proxy"] else "")
            self.cb_preset.addItem(label, key)
        current = p.get("name", "zhipu")
        _select_combo(self.cb_preset, current)  # findData 找不到时保持第 0 项
        self.ed_base_url = QLineEdit(p["base_url"])
        self.cb_model = ChevronComboBox()
        self.cb_model.setEditable(True)
        preset = PROVIDER_PRESETS[self.cb_preset.currentData()]
        self.cb_model.addItems(preset["models"] or [p["model"]])
        self.cb_model.setCurrentText(p["model"])

        self.ed_api_key = QLineEdit(p["api_key"])
        self.ed_api_key.setPlaceholderText("粘贴 API Key")
        self.ed_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_link = QLabel()
        self.key_link.setOpenExternalLinks(True)
        self.key_link.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse |
                                              Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.btn_eye = QPushButton("显示")
        self.btn_eye.setCheckable(True)
        self.btn_eye.setFixedWidth(52)
        self.btn_eye.toggled.connect(
            lambda on: self.ed_api_key.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        key_row = QHBoxLayout()
        key_row.addWidget(self.ed_api_key, 1)
        key_row.addWidget(self.btn_eye)

        self.btn_test = QPushButton("测试连接")
        self.btn_test.setObjectName("secondaryAction")
        self.lbl_test = _hint("")
        self.btn_test.clicked.connect(self._test_connection)
        test_row = QHBoxLayout()
        test_row.addWidget(self.btn_test)
        test_row.addWidget(self.lbl_test, 1)

        self.rb_study = QRadioButton("学习模式（推荐读文献）")
        self.rb_concise = QRadioButton("简洁模式")
        mode = self.cfg["translate"].get("mode", "study")
        (self.rb_study if mode == "study" else self.rb_concise).setChecked(True)
        lbl_mode_hint = _hint("学习模式输出译文 + 专业术语表；简洁模式仅输出译文")

        self.ck_thinking = self._mk_toggle(self.cfg["translate"].get("thinking_enabled", False))
        self.ck_thinking.setAccessibleName("模型思考")
        self.cb_thinking_effort = ChevronComboBox()
        self.cb_thinking_effort.setAccessibleName("思考强度")
        for effort, label in (("low", "低强度"), ("high", "高强度"), ("max", "最高（DeepSeek 官方）")):
            self.cb_thinking_effort.addItem(label, effort)
        _select_combo(self.cb_thinking_effort, self.cfg["translate"].get("thinking_effort", "low"))
        self.lbl_thinking = _hint("")
        thinking_row = QHBoxLayout()
        thinking_row.addWidget(self.ck_thinking)
        thinking_row.addWidget(self.cb_thinking_effort)
        thinking_row.addStretch()

        self.ed_prompt = QPlainTextEdit(self.cfg["translate"].get("custom_prompt", ""))
        self.ed_prompt.setPlaceholderText("留空使用内置 prompt；可自定义，用 {text} 代表原文")
        self.ed_prompt.setFixedHeight(72)

        # ---- 备用服务（fallback）----
        fb = p.get("fallback", {})

        self.cb_fb_preset = ChevronComboBox()
        for key, preset in PROVIDER_PRESETS.items():
            label = preset["label"] + ("  · 需代理" if preset["needs_proxy"] else "")
            self.cb_fb_preset.addItem(label, key)
        self.cb_fb_preset.setCurrentIndex(0)
        # 按已存地址反查预设让下拉不误导；blockSignals 防止反查触发模板覆盖已填值
        fb_url = fb.get("base_url", "")
        self.cb_fb_preset.blockSignals(True)
        if fb_url:  # 空配置不反查（custom 的 base_url 也是空串，会误匹配）
            for i in range(self.cb_fb_preset.count()):
                if PROVIDER_PRESETS[self.cb_fb_preset.itemData(i)]["base_url"] == fb_url:
                    self.cb_fb_preset.setCurrentIndex(i)
                    break
        self.cb_fb_preset.blockSignals(False)
        self.cb_fb_preset.currentIndexChanged.connect(self._on_fb_preset_changed)

        self.ed_fb_url = QLineEdit(fb.get("base_url", ""))
        self.cb_fb_model = ChevronComboBox()
        self.cb_fb_model.setEditable(True)
        self.cb_fb_model.addItems(PROVIDER_PRESETS["zhipu"]["models"])
        self.cb_fb_model.setCurrentText(fb.get("model", ""))

        self.ed_fb_key = QLineEdit(fb.get("api_key", ""))
        self.ed_fb_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.btn_fb_eye = QPushButton("显示")
        self.btn_fb_eye.setCheckable(True)
        self.btn_fb_eye.setFixedWidth(52)
        self.btn_fb_eye.toggled.connect(
            lambda on: self.ed_fb_key.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        fb_key_row = QHBoxLayout()
        fb_key_row.addWidget(self.ed_fb_key, 1)
        fb_key_row.addWidget(self.btn_fb_eye)

        self.btn_fb_test = QPushButton("测试备用")
        self.lbl_fb_test = _hint("")
        self.btn_fb_test.clicked.connect(self._test_fallback)
        fb_test_row = QHBoxLayout()
        fb_test_row.addWidget(self.btn_fb_test)
        fb_test_row.addWidget(self.lbl_fb_test, 1)

        lbl_fb_hint = _hint("主服务失败（网络 / 限流 / Key 失效）时自动用备用服务重试；三项填写完整后启用")

        self.sp_timeout = ChevronSpinBox()
        self.sp_timeout.setRange(10, 300)
        self.sp_timeout.setSuffix(" 秒")
        self.sp_timeout.setValue(int(self.cfg["translate"].get("timeout_s", 60)))
        lbl_timeout_hint = _hint("单次翻译/OCR 请求的超时上限；慢代理或长文可调大")
        self.ed_proxy = QLineEdit(self.cfg.get("network", {}).get("proxy", ""))
        self.ed_proxy.setPlaceholderText("http://127.0.0.1:7890 —— OpenRouter / Gemini 等需代理的服务商；留空 = 直连")
        lbl_proxy_hint = _hint("翻译与语音合成出站请求共用；仅支持 http(s) 代理地址")

        main_card = self._card(vbox, "服务连接")
        main_card.addRow("服务商", self.cb_preset)
        main_card.addRow("API Key", _wrap_h(key_row))
        main_card.addRow("", self.key_link)
        main_card.addRow("", _wrap_h(test_row))

        thinking_card = self._card(vbox)
        thinking_card.addRow("模型思考", _wrap_h(thinking_row))
        thinking_card.addRow(self.lbl_thinking)

        mode_card = self._card(vbox, "译文内容")
        mode_card.addRow(self.rb_study)
        mode_card.addRow(self.rb_concise)
        mode_card.addRow(lbl_mode_hint)

        self.btn_advanced = QPushButton()
        self.btn_advanced.setObjectName("disclosure")
        self.btn_advanced.setCheckable(True)
        self.btn_advanced.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        vbox.addWidget(self.btn_advanced)
        advanced = QWidget()
        advanced_layout = QVBoxLayout(advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        advanced_layout.setSpacing(vbox.spacing())
        vbox.addWidget(advanced)

        endpoint_card = self._card(advanced_layout, "主服务参数")
        endpoint_card.addRow("API 地址", self.ed_base_url)
        endpoint_card.addRow("模型", self.cb_model)
        endpoint_card.addRow("自定义提示词", self.ed_prompt)

        fb_card = self._card(advanced_layout, "备用服务（可选）")
        fb_card.addRow("预设（填表模板）", self.cb_fb_preset)
        fb_card.addRow("备用 API 地址", self.ed_fb_url)
        fb_card.addRow("备用模型", self.cb_fb_model)
        fb_card.addRow("备用 API Key", _wrap_h(fb_key_row))
        fb_card.addRow("", _wrap_h(fb_test_row))
        fb_card.addRow("", lbl_fb_hint)

        net_card = self._card(advanced_layout, "网络")
        net_card.addRow("请求超时", self.sp_timeout)
        net_card.addRow("", lbl_timeout_hint)
        net_card.addRow("代理地址", self.ed_proxy)
        net_card.addRow("", lbl_proxy_hint)

        def set_advanced(expanded: bool) -> None:
            advanced.setVisible(expanded)
            self.btn_advanced.setText("进阶设置")
            color = palette(self.cfg["popup"]["theme"])["text_dim"]
            self.btn_advanced.setIcon(get_icon("chevron-up" if expanded else "chevron-down", color, 14))
            self.btn_advanced.setAccessibleName("收起进阶设置" if expanded else "展开进阶设置")

        self.btn_advanced.toggled.connect(set_advanced)
        self.btn_advanced.setChecked(self.cb_preset.currentData() == "custom")
        set_advanced(self.btn_advanced.isChecked())
        self._sync_key_link()
        self.cb_preset.currentIndexChanged.connect(self._on_preset_changed)
        for signal in (self.ed_api_key.textChanged, self.ed_base_url.textChanged,
                       self.cb_model.currentTextChanged, self.ed_proxy.textChanged,
                       self.ck_thinking.toggled, self.cb_thinking_effort.currentIndexChanged):
            signal.connect(self.lbl_test.clear)
        for signal in (self.ed_fb_key.textChanged, self.ed_fb_url.textChanged,
                       self.cb_fb_model.currentTextChanged, self.ed_proxy.textChanged,
                       self.ck_thinking.toggled, self.cb_thinking_effort.currentIndexChanged):
            signal.connect(self.lbl_fb_test.clear)
        for signal in (self.ed_base_url.textChanged, self.cb_model.currentTextChanged,
                       self.ed_fb_url.textChanged, self.cb_fb_model.currentTextChanged,
                       self.ed_fb_key.textChanged, self.ck_thinking.toggled,
                       self.cb_thinking_effort.currentIndexChanged):
            signal.connect(self._sync_thinking_controls)
        self._sync_thinking_controls()
        vbox.addStretch(1)
        return _scroll(page)

    def _sync_thinking_controls(self) -> None:
        primary = thinking_protocol(self.ed_base_url.text().strip(), self.cb_model.currentText().strip())
        fb_url = self.ed_fb_url.text().strip()
        fb_model = self.cb_fb_model.currentText().strip()
        has_fallback = bool(fb_url and fb_model and self.ed_fb_key.text().strip())
        fallback = thinking_protocol(fb_url, fb_model) if has_fallback else ""
        protocols = {primary, fallback}
        available = bool(primary or fallback)
        has_effort = bool(protocols & {"deepseek", "effort", "openai"})
        enabled = self.ck_thinking.isChecked()
        self.ck_thinking.setEnabled(available)
        self.cb_thinking_effort.setVisible(has_effort)
        self.cb_thinking_effort.setEnabled(enabled and has_effort)
        if not available:
            hint = "当前翻译模型的思考模式由服务商决定。"
        elif not primary:
            hint = "仅对备用模型生效。主模型的思考模式由服务商决定。"
        elif has_fallback and not fallback:
            hint = "仅对主模型生效。备用模型的思考模式由服务商决定。"
        else:
            hint = "保存后应用于支持的翻译模型。" if enabled else "默认关闭。开启后需保存。"
        if enabled and self.cb_thinking_effort.currentData() == "max":
            if protocols & {"effort", "openai"}:
                hint += " 其他可调强度的模型使用高档。"
        self.lbl_thinking.setText(hint)

    def _page_tts(self) -> QWidget:
        t = self.cfg["tts"]
        c = t.get("custom", {})
        vbox, page = self._page("语音播报（TTS）")

        self.ck_tts = self._mk_toggle(t.get("enabled", True))

        self.cb_engine = ChevronComboBox()
        self.cb_engine.addItem("自动（在线优先，失败转系统语音）", "auto")
        self.cb_engine.addItem("仅 edge-tts 在线语音", "edge")
        self.cb_engine.addItem("仅系统语音（离线）", "sapi")
        self.cb_engine.addItem("自定义（OpenAI 兼容 TTS）", "custom")
        _select_combo(self.cb_engine, t.get("engine", "auto"))

        self.cb_voice_zh = ChevronComboBox()
        self.cb_voice_zh.setEditable(True)
        self.cb_voice_zh.addItems(VOICE_ZH)
        self.cb_voice_zh.setCurrentText(t.get("voice_zh", VOICE_ZH[0]))
        self.cb_voice_en = ChevronComboBox()
        self.cb_voice_en.setEditable(True)
        self.cb_voice_en.addItems(VOICE_EN)
        self.cb_voice_en.setCurrentText(t.get("voice_en", VOICE_EN[0]))

        # 自定义 TTS（OpenAI 兼容 /audio/speech）：地址 / 模型 / 音色 / Key
        self.ed_tts_url = QLineEdit(c.get("base_url", ""))
        self.ed_tts_url.setPlaceholderText("如 https://api.siliconflow.cn/v1")
        self.ed_tts_model = QLineEdit(c.get("model", ""))
        self.ed_tts_model.setPlaceholderText("如 FunAudioLLM/CosyVoice2-0.5B、tts-1")
        self.ed_tts_voice = QLineEdit(c.get("voice", ""))
        self.ed_tts_voice.setPlaceholderText("如 alloy（留空 = 服务端默认音色）")
        self.ed_tts_key = QLineEdit(c.get("api_key", ""))
        self.ed_tts_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.btn_tts_eye = QPushButton("显示")
        self.btn_tts_eye.setCheckable(True)
        self.btn_tts_eye.setFixedWidth(52)
        self.btn_tts_eye.toggled.connect(
            lambda on: self.ed_tts_key.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        tts_key_row = QHBoxLayout()
        tts_key_row.addWidget(self.ed_tts_key, 1)
        tts_key_row.addWidget(self.btn_tts_eye)

        self.cb_rate = ChevronComboBox()
        self.cb_rate.addItems(RATES)
        self.cb_rate.setCurrentText(t.get("rate", "+0%"))

        self.cb_volume = ChevronComboBox()
        self.cb_volume.addItems(VOLUMES)
        self.cb_volume.setCurrentText(t.get("volume", "+0%"))

        self.ck_autoplay = QCheckBox("翻译完成后自动播报")
        self.ck_autoplay.setChecked(t.get("auto_play", False))
        self.cb_autoplay_what = ChevronComboBox()
        self.cb_autoplay_what.addItem("播报英文原文", "source")
        self.cb_autoplay_what.addItem("播报中文译文", "translated")
        _select_combo(self.cb_autoplay_what, t.get("auto_play_what", "source"))
        self.ck_tts.toggled.connect(self._sync_tts_enabled)
        self.cb_engine.currentIndexChanged.connect(
            lambda _i: self._sync_engine_fields())
        for w in (self.cb_engine, self.cb_voice_zh, self.cb_voice_en, self.cb_rate, self.cb_volume,
                  self.ed_tts_url, self.ed_tts_model, self.ed_tts_voice, self.ed_tts_key,
                  self.btn_tts_eye, self.ck_autoplay, self.cb_autoplay_what):
            w.setEnabled(self.ck_tts.isChecked())

        self._form_tts_main = self._card(vbox, "播报设置")
        self._form_tts_main.addRow("启用", self.ck_tts)
        self._form_tts_main.addRow("合成引擎", self.cb_engine)
        self._form_tts_main.addRow("中文音色（读译文）", self.cb_voice_zh)
        self._form_tts_main.addRow("英文音色（读原文）", self.cb_voice_en)
        self._form_tts_main.addRow("语速", self.cb_rate)
        self._form_tts_main.addRow("音量", self.cb_volume)
        self._form_tts_main.addRow("", self.ck_autoplay)
        self._form_tts_main.addRow("自动播报内容", self.cb_autoplay_what)

        # 自定义引擎的四个字段独立成卡：整卡显隐比逐行显隐更整，少一列对齐噪音
        form_custom = self._card(vbox, "自定义 TTS（OpenAI 兼容）")
        form_custom.addRow("TTS API 地址", self.ed_tts_url)
        form_custom.addRow("TTS 模型", self.ed_tts_model)
        form_custom.addRow("TTS 音色", self.ed_tts_voice)
        form_custom.addRow("TTS API Key", _wrap_h(tts_key_row))
        self._card_tts_custom = form_custom.parentWidget()

        vbox.addStretch(1)
        self._sync_engine_fields()  # 按当前引擎初始化显隐
        return _scroll(page)

    def _sync_engine_fields(self) -> None:
        """custom 引擎显示自定义卡、隐藏 edge 音色行；其余引擎反之。"""
        custom = self.cb_engine.currentData() == "custom"
        self._card_tts_custom.setVisible(custom)
        for w in (self.cb_voice_zh, self.cb_voice_en):
            self._form_tts_main.setRowVisible(w, not custom)

    def _sync_tts_enabled(self) -> None:
        on = self.ck_tts.isChecked()
        for w in (self.cb_engine, self.cb_voice_zh, self.cb_voice_en, self.cb_rate, self.cb_volume,
                  self.ed_tts_url, self.ed_tts_model, self.ed_tts_voice, self.ed_tts_key,
                  self.btn_tts_eye, self.ck_autoplay, self.cb_autoplay_what):
            w.setEnabled(on)

    def _page_trigger(self) -> QWidget:
        tr, cap = self.cfg["trigger"], self.cfg["capture"]
        vbox, page = self._page("触发与取词")

        self.ck_hotkey = self._mk_toggle(tr.get("enabled", True))

        self.cb_key = ChevronComboBox()
        self.cb_key.addItem("Ctrl", "ctrl")
        self.cb_key.addItem("Alt", "alt")
        self.cb_key.addItem("Shift", "shift")
        _select_combo(self.cb_key, tr.get("key", "ctrl"))
        double_tap = ShortcutHint(self.cb_key)

        def update_double_tap() -> None:
            double_tap.set_shortcut(self.cb_key.currentText() if self.ck_hotkey.isChecked() else "", doubled=True)

        self.cb_key.currentIndexChanged.connect(update_double_tap)
        self.ck_hotkey.toggled.connect(update_double_tap)
        update_double_tap()

        self.sl_interval = QSlider(Qt.Horizontal)
        self.sl_interval.setRange(150, 600)
        self.sl_interval.setValue(tr.get("interval_ms", 300))
        self.lbl_interval = QLabel(f"{self.sl_interval.value()} ms")
        self.sl_interval.valueChanged.connect(lambda v: self.lbl_interval.setText(f"{v} ms"))

        self.ck_uia = self._mk_toggle(cap.get("prefer_uia", True))

        self.sp_clip_wait = ChevronSpinBox()
        self.sp_clip_wait.setRange(100, 1500)
        self.sp_clip_wait.setSingleStep(50)
        self.sp_clip_wait.setSuffix(" ms")
        self.sp_clip_wait.setValue(cap.get("clipboard_wait_ms", 400))

        self.sp_max_chars = ChevronSpinBox()
        self.sp_max_chars.setRange(100, 20000)
        self.sp_max_chars.setSingleStep(100)
        self.sp_max_chars.setValue(self.cfg["translate"].get("max_chars", 3000))

        # ---- 屏幕截图翻译（OCR） ----
        ocr = self.cfg.get("ocr", {})

        self.ck_ocr = self._mk_toggle(ocr.get("enabled", True))

        self.cb_ocr_model = ChevronComboBox()
        self.cb_ocr_model.setEditable(True)
        self.cb_ocr_model.addItems(["glm-4v-flash", "glm-4v-plus", "gpt-4o-mini", "gemini-2.0-flash"])
        self.cb_ocr_model.setCurrentText(ocr.get("model", "glm-4v-flash"))

        self.ed_ocr_hotkey = QLineEdit(format_hotkey(ocr.get("hotkey", "alt+q")))
        self.ed_ocr_hotkey.setPlaceholderText("留空关闭快捷键")
        lbl_ocr_hint = _hint("识别模型须支持图片输入，地址与密钥沿用「翻译服务」。")

        # ---- 术语解释 ----
        term = self.cfg.get("term", {})
        self.ck_term = self._mk_toggle(term.get("enabled", True))
        self.ed_term_hotkey = QLineEdit(format_hotkey(term.get("hotkey", "alt+e")))
        self.ed_term_hotkey.setPlaceholderText("留空关闭快捷键")
        lbl_term_hint = _hint("选中文字后按热键可解释术语。取词失败时可框选截图。")
        self.ck_auto_terms = self._mk_toggle(term.get("auto_archive", True))
        self.ed_term_prompt = QPlainTextEdit(self.cfg.get("prompts", {}).get("term", ""))
        self.ed_term_prompt.setPlaceholderText("留空使用默认提示词。{text} 代表原文")
        self.ed_term_prompt.setFixedHeight(82)

        sel_card = self._card(vbox, "划词翻译")
        sel_card.addRow("启用", self.ck_hotkey)
        sel_card.addRow("双击触发键", _hbox(self.cb_key, double_tap))
        sel_card.addRow("双击判定间隔", _hbox(self.sl_interval, self.lbl_interval))

        cap_card = self._card(vbox, "取词方式")
        cap_card.addRow("UIA 优先", self.ck_uia)
        lbl_uia_hint = _hint("直接读取选中，不动剪贴板；失败自动改用复制法")
        cap_card.addRow("", lbl_uia_hint)
        cap_card.addRow("复制法等待上限", self.sp_clip_wait)
        cap_card.addRow("单次翻译长度上限（字符）", self.sp_max_chars)

        ocr_card = self._card(vbox, "屏幕截图翻译（OCR）")
        ocr_card.addRow("启用", self.ck_ocr)
        lbl_ocr_enable_hint = _hint("用托盘菜单或热键打开。拖动框选，松手即翻译。")
        ocr_card.addRow("", lbl_ocr_enable_hint)
        ocr_card.addRow("识别模型", self.cb_ocr_model)
        ocr_card.addRow("截图热键", _hbox(self.ed_ocr_hotkey, _shortcut_hint(self.ed_ocr_hotkey, self.ck_ocr)))
        ocr_card.addRow("", lbl_ocr_hint)

        term_card = self._card(vbox, "术语解释")
        term_card.addRow("启用", self.ck_term)
        term_card.addRow("术语解释热键", _hbox(self.ed_term_hotkey, _shortcut_hint(self.ed_term_hotkey, self.ck_term)))
        term_card.addRow("", lbl_term_hint)
        term_card.addRow("自动收入生词本", self.ck_auto_terms)
        term_card.addRow("术语提示词", self.ed_term_prompt)
        vbox.addStretch(1)
        return _scroll(page)

    def _page_popup(self) -> QWidget:
        po = self.cfg["popup"]
        vbox, page = self._page("弹窗外观")

        self.cb_theme = ChevronComboBox()
        self.cb_theme.addItem("深色", "dark")
        self.cb_theme.addItem("浅色", "light")
        _select_combo(self.cb_theme, po.get("theme", "dark"))

        self.sp_font = ChevronSpinBox()
        self.sp_font.setRange(11, 22)
        self.sp_font.setValue(po.get("font_size", 14))
        self.sp_font.setSuffix(" px")
        self.sp_font.setFixedWidth(104)

        self.rb_sans = QRadioButton("无衬线")
        self.rb_serif = QRadioButton("衬线")
        font_choices = QHBoxLayout()
        for choice in (self.rb_sans, self.rb_serif):
            choice.setObjectName("fontChoice")
            font_choices.addWidget(choice)
        font_choices.addStretch()
        font_row = _wrap_h(font_choices)
        (self.rb_serif if po.get("font_style") == "serif" else self.rb_sans).setChecked(True)

        self.reading_preview = QLabel("视觉提示能减轻阅读时的认知负担。\nVisual cues make dense text easier to read.")
        self.reading_preview.setObjectName("readingPreview")
        self.reading_preview.setAccessibleName("中英混排字体预览")
        self.reading_preview.setWordWrap(True)

        def update_preview() -> None:
            colors = palette(self.cb_theme.currentData())
            family = READING_FONTS["serif" if self.rb_serif.isChecked() else "sans"]
            self.reading_preview.setStyleSheet(
                f"QLabel#readingPreview {{ font-family: {family}; font-size: {self.sp_font.value()}px;"
                f" color: {colors['text']}; background: {colors['source_bg']};"
                f" border-radius: {RADIUS['sm']}px; padding: 9px 12px; }}")

        self.rb_serif.toggled.connect(update_preview)
        self.sp_font.valueChanged.connect(update_preview)
        self.cb_theme.currentIndexChanged.connect(update_preview)
        update_preview()

        self.sl_opacity = QSlider(Qt.Horizontal)
        self.sl_opacity.setRange(50, 100)
        self.sl_opacity.setValue(int(po.get("opacity", 0.96) * 100))
        self.lbl_opacity = QLabel(f"{self.sl_opacity.value()}%")
        self.sl_opacity.valueChanged.connect(lambda v: self.lbl_opacity.setText(f"{v}%"))

        self.sp_width = ChevronSpinBox()
        self.sp_width.setRange(320, 900)
        self.sp_width.setSingleStep(20)
        self.sp_width.setValue(po.get("width", 480))

        self.sp_autoclose = ChevronSpinBox()
        self.sp_autoclose.setRange(0, 120)
        self.sp_autoclose.setSpecialValueText("不自动关闭")
        self.sp_autoclose.setSuffix(" 秒")
        self.sp_autoclose.setValue(po.get("auto_close_s", 0))

        reading = self._card(vbox, "阅读")
        reading.addRow("正文字形", font_row)
        reading.addRow("正文字号", self.sp_font)
        reading.addRow(self.reading_preview)
        window = self._card(vbox, "窗口")
        window.addRow("主题", self.cb_theme)
        window.addRow("不透明度", _hbox(self.sl_opacity, self.lbl_opacity))
        window.addRow("弹窗宽度", self.sp_width)
        window.addRow("自动关闭", self.sp_autoclose)
        vbox.addStretch(1)
        return _scroll(page)

    def _page_data(self) -> QWidget:
        g = self.cfg["general"]
        vbox, page = self._page("历史与数据")

        self.ck_history = self._mk_toggle(g.get("history_enabled", True))

        self.btn_open_dir = QPushButton("打开数据目录")
        self.btn_open_dir.clicked.connect(self._open_data_dir)

        self.btn_clear_cache = QPushButton("清空翻译缓存")
        self.btn_clear_cache.clicked.connect(self._clear_cache)

        self.lbl_paths = _hint("配置、数据库与日志均存于 ~/.ctrltrans/")

        card = self._card(vbox)
        card.addRow("保存历史", self.ck_history)
        lbl_history_hint = _hint("关闭后暂停记录历史与翻译缓存。生词仍可收藏。")
        card.addRow("", lbl_history_hint)
        card.addRow("数据位置", self.btn_open_dir)
        card.addRow("翻译缓存", self.btn_clear_cache)
        card.addRow("", self.lbl_paths)
        vbox.addStretch(1)
        return _scroll(page)

    def _clear_cache(self) -> None:
        from app.db import database

        database.clear_translation_cache()
        self.btn_clear_cache.setText("已清空")
        self.btn_clear_cache.setEnabled(False)

    # ---------------------------------------------------------------- WebDAV 备份

    def _page_backup(self) -> QWidget:
        w = self.cfg.get("webdav", {})
        vbox, page = self._page("数据备份（WebDAV）")

        self.ed_wd_url = QLineEdit(w.get("url", ""))
        self.ed_wd_url.setPlaceholderText("如 https://dav.jianguoyun.com/dav/（坚果云）")
        self.ed_wd_user = QLineEdit(w.get("username", ""))
        self.ed_wd_user.setPlaceholderText("坚果云 = 账户邮箱")
        self.ed_wd_password = QLineEdit(w.get("password", ""))
        self.ed_wd_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.btn_wd_eye = QPushButton("显示")
        self.btn_wd_eye.setCheckable(True)
        self.btn_wd_eye.setFixedWidth(52)
        self.btn_wd_eye.toggled.connect(
            lambda on: self.ed_wd_password.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        wd_pw_row = QHBoxLayout()
        wd_pw_row.addWidget(self.ed_wd_password, 1)
        wd_pw_row.addWidget(self.btn_wd_eye)

        self.ed_wd_dir = QLineEdit(w.get("remote_dir", "CtrlTranslate"))
        self.ed_wd_dir.setPlaceholderText("远端目录名，默认 CtrlTranslate")

        self.btn_wd_test = QPushButton("测试连接")
        self.lbl_wd_test = _hint("")
        self.btn_wd_test.clicked.connect(self._test_webdav)
        wd_test_row = QHBoxLayout()
        wd_test_row.addWidget(self.btn_wd_test)
        wd_test_row.addWidget(self.lbl_wd_test, 1)

        self.btn_wd_backup = QPushButton("立即备份")
        self.lbl_wd_backup = _hint("")
        self.btn_wd_backup.clicked.connect(self._backup_now)
        wd_backup_row = QHBoxLayout()
        wd_backup_row.addWidget(self.btn_wd_backup)
        wd_backup_row.addWidget(self.lbl_wd_backup, 1)

        self.btn_wd_restore = QPushButton("从备份恢复…")
        self.btn_wd_restore.clicked.connect(self._restore_now)

        lbl_wd_hint = _hint(
            "备份内容 = 翻译历史 + 生词本（不含翻译缓存），远端为单个 backup.json，"
            "每次备份覆盖（坚果云网页端保留历史版本可回滚）。恢复是合并导入："
            "只增不删，重复条目自动跳过。\n"
            "坚果云：账户信息 → 安全选项 → 添加应用密码，密码栏填它（不是登录密码）。"
            "其他标准 WebDAV（Nextcloud / NAS）同样可用。"
        )

        card = self._card(vbox)
        card.addRow("服务器地址", self.ed_wd_url)
        card.addRow("账号", self.ed_wd_user)
        card.addRow("密码（应用密码）", _wrap_h(wd_pw_row))
        card.addRow("远端目录", self.ed_wd_dir)
        card.addRow("", _wrap_h(wd_test_row))
        card.addRow("", _wrap_h(wd_backup_row))
        card.addRow("恢复", self.btn_wd_restore)
        card.addRow("", lbl_wd_hint)
        vbox.addStretch(1)
        return _scroll(page)

    def _wcfg_from_form(self) -> tuple[str, str, str, str]:
        """用表单当前值组 WebDAV 配置（未保存的账号密码也要能测）。"""
        url = self.ed_wd_url.text().strip()
        user = self.ed_wd_user.text().strip()
        pw = self.ed_wd_password.text()
        remote_dir = self.ed_wd_dir.text().strip() or "CtrlTranslate"
        if not (url and user and pw):
            raise ValueError("服务器地址 / 账号 / 密码还没填完整")
        return (url, user, pw, remote_dir)

    def _test_webdav(self) -> None:
        try:
            wcfg = self._wcfg_from_form()
        except ValueError as e:
            self.lbl_wd_test.setText(str(e))
            return
        self.lbl_wd_test.setText("测试中…")
        self.btn_wd_test.setEnabled(False)
        self._backup.test_now(wcfg, self._proxy_from_cfg())

    def _backup_now(self) -> None:
        try:
            wcfg = self._wcfg_from_form()
        except ValueError as e:
            self.lbl_wd_backup.setText(str(e))
            return
        self.lbl_wd_backup.setText("备份中…")
        self.btn_wd_backup.setEnabled(False)
        self._backup.backup_now(wcfg, self._proxy_from_cfg())

    def _restore_now(self) -> None:
        try:
            wcfg = self._wcfg_from_form()
        except ValueError as e:
            self.lbl_wd_backup.setText(str(e))
            return
        self.btn_wd_restore.setEnabled(False)
        self.btn_wd_restore.setText("读取远端备份…")
        self._backup.fetch_snapshot(wcfg, self._proxy_from_cfg())

    def _proxy_from_cfg(self) -> str:
        return str(self.cfg.get("network", {}).get("proxy") or "").strip()

    def _set_result_label(self, label: QLabel, msg: str, ok: bool) -> None:
        from app.ui.theme import palette as _palette

        label.setText(msg)
        label.setStyleSheet(
            f"color: {_palette(self.cfg['popup']['theme'])['accent' if ok else 'error']}"
        )

    def _on_backup_action(self, action: str, ok: bool, msg: str) -> None:
        if action == "test":
            self.btn_wd_test.setEnabled(True)
            self._set_result_label(self.lbl_wd_test, msg, ok)
        elif action == "backup":
            self.btn_wd_backup.setEnabled(True)
            self._set_result_label(self.lbl_wd_backup, msg, ok)
        elif action in ("restore_fetch", "restore_apply"):
            self.btn_wd_restore.setEnabled(True)
            self.btn_wd_restore.setText("从备份恢复…")
            self._set_result_label(self.lbl_wd_backup, msg, ok)

    def _on_snapshot_ready(self, snap: dict) -> None:
        from PySide6.QtWidgets import QMessageBox

        from app.core.backup import snapshot_summary

        self.btn_wd_restore.setEnabled(True)
        self.btn_wd_restore.setText("从备份恢复…")
        answer = QMessageBox.question(
            self, "从备份恢复",
            f"{snapshot_summary(snap)}\n\n恢复为合并导入：只增不删，重复条目自动跳过。继续？",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.btn_wd_restore.setEnabled(False)
        self.btn_wd_restore.setText("正在恢复…")
        self._backup.restore_snapshot(snap)

    # ---------------------------------------------------------------- 行为

    def _on_preset_changed(self, index: int) -> None:
        key = self.cb_preset.currentData()
        preset = PROVIDER_PRESETS.get(key)
        if not preset:
            return
        # 换服务时清空表单中的旧 Key，避免测试连接时把它发给新服务。
        if self.ed_base_url.text().strip().rstrip("/") != preset["base_url"].rstrip("/"):
            self.ed_api_key.clear()
        self.ed_base_url.setText(preset["base_url"])
        self.cb_model.clear()
        self.cb_model.addItems(preset["models"] or [])
        self.cb_model.setCurrentText(preset["model"])
        self.lbl_test.clear()
        self._sync_key_link()
        if key == "custom":
            self.btn_advanced.setChecked(True)

    def _sync_key_link(self) -> None:
        url = PROVIDER_PRESETS[self.cb_preset.currentData()]["api_key_url"]
        color = palette(self.cfg["popup"]["theme"])["accent"]
        self.key_link.setText(f'<a href="{url}" style="color: {color}">获取 API Key ↗</a>' if url else "")
        self.key_link.setVisible(bool(url))

    def _on_fb_preset_changed(self, index: int) -> None:
        preset = PROVIDER_PRESETS.get(self.cb_fb_preset.currentData())
        if not preset:
            return
        if self.ed_fb_url.text().strip().rstrip("/") != preset["base_url"].rstrip("/"):
            self.ed_fb_key.clear()
        self.ed_fb_url.setText(preset["base_url"])
        self.cb_fb_model.clear()
        self.cb_fb_model.addItems(preset["models"] or [])
        self.cb_fb_model.setCurrentText(preset["model"])

    def _test_fallback(self) -> None:
        endpoint = (
            self.ed_fb_url.text().strip(),
            self.ed_fb_key.text().strip(),
            self.cb_fb_model.currentText().strip(),
        )
        self.lbl_fb_test.setText("测试中…")
        self.btn_fb_test.setEnabled(False)

        def ok(msg):
            if self.lbl_fb_test.text():
                self._set_result_label(self.lbl_fb_test, msg, True)
            self.btn_fb_test.setEnabled(True)

        def fail(msg):
            if self.lbl_fb_test.text():
                self._set_result_label(self.lbl_fb_test, msg, False)
            self.btn_fb_test.setEnabled(True)

        self._translator.test_connection(
            ok, fail, endpoint=endpoint, proxy=self.ed_proxy.text().strip(),
            thinking_enabled=self.ck_thinking.isChecked(), thinking_effort=self.cb_thinking_effort.currentData(),
        )

    def _test_connection(self) -> None:
        # 用表单当前值测试（未保存的 Key/模型也要能测），与备用测试同一通道
        endpoint = (
            self.ed_base_url.text().strip(),
            self.ed_api_key.text().strip(),
            self.cb_model.currentText().strip(),
        )
        self.lbl_test.setStyleSheet("")
        self.lbl_test.setText("测试中…")
        self.btn_test.setEnabled(False)

        def finish(msg, ok: bool) -> None:
            if self.lbl_test.text():
                self._set_result_label(self.lbl_test, msg, ok)
            self.btn_test.setEnabled(True)

        self._translator.test_connection(
            lambda msg: finish(msg, True), lambda msg: finish(msg, False),
            endpoint=endpoint, proxy=self.ed_proxy.text().strip(),
            thinking_enabled=self.ck_thinking.isChecked(), thinking_effort=self.cb_thinking_effort.currentData(),
        )

    def _open_data_dir(self) -> None:
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl

        from app.config import DATA_DIR

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(DATA_DIR)))

    def _collect_into(self, cfg: dict) -> dict:
        p = cfg["provider"]
        p["name"] = self.cb_preset.currentData() or "custom"
        p["base_url"] = self.ed_base_url.text().strip()
        p["model"] = self.cb_model.currentText().strip()
        p["api_key"] = self.ed_api_key.text().strip()
        p["fallback"] = {
            "base_url": self.ed_fb_url.text().strip(),
            "model": self.cb_fb_model.currentText().strip(),
            "api_key": self.ed_fb_key.text().strip(),
        }

        cfg["translate"]["mode"] = "study" if self.rb_study.isChecked() else "concise"
        cfg["translate"]["thinking_enabled"] = self.ck_thinking.isChecked()
        cfg["translate"]["thinking_effort"] = self.cb_thinking_effort.currentData()
        cfg["translate"]["custom_prompt"] = self.ed_prompt.toPlainText().strip()
        cfg["translate"]["max_chars"] = self.sp_max_chars.value()
        cfg["translate"]["timeout_s"] = self.sp_timeout.value()

        t = cfg["tts"]
        t["enabled"] = self.ck_tts.isChecked()
        t["engine"] = self.cb_engine.currentData()
        t["voice_zh"] = self.cb_voice_zh.currentText().strip()
        t["voice_en"] = self.cb_voice_en.currentText().strip()
        t["rate"] = self.cb_rate.currentText()
        t["volume"] = self.cb_volume.currentText()
        t["auto_play"] = self.ck_autoplay.isChecked()
        t["auto_play_what"] = self.cb_autoplay_what.currentData()
        t["custom"] = {
            "base_url": self.ed_tts_url.text().strip(),
            "model": self.ed_tts_model.text().strip(),
            "voice": self.ed_tts_voice.text().strip(),
            "api_key": self.ed_tts_key.text().strip(),
        }

        cfg["trigger"]["enabled"] = self.ck_hotkey.isChecked()
        cfg["trigger"]["key"] = self.cb_key.currentData() or "ctrl"
        cfg["trigger"]["interval_ms"] = self.sl_interval.value()
        cfg["capture"]["prefer_uia"] = self.ck_uia.isChecked()
        cfg["capture"]["clipboard_wait_ms"] = self.sp_clip_wait.value()

        o = cfg.setdefault("ocr", {})
        o["enabled"] = self.ck_ocr.isChecked()
        o["model"] = self.cb_ocr_model.currentText().strip()
        o["hotkey"] = self.ed_ocr_hotkey.text().strip().lower()

        t = cfg.setdefault("term", {})
        t["enabled"] = self.ck_term.isChecked()
        t["hotkey"] = self.ed_term_hotkey.text().strip().lower()

        t["auto_archive"] = self.ck_auto_terms.isChecked()
        cfg.setdefault("prompts", {})["term"] = self.ed_term_prompt.toPlainText().strip()

        po = cfg["popup"]
        po["theme"] = self.cb_theme.currentData()
        po["font_size"] = self.sp_font.value()
        po["font_style"] = "serif" if self.rb_serif.isChecked() else "sans"
        po["opacity"] = self.sl_opacity.value() / 100.0
        po["width"] = self.sp_width.value()
        po["auto_close_s"] = self.sp_autoclose.value()

        cfg["general"]["history_enabled"] = self.ck_history.isChecked()
        cfg.setdefault("network", {})["proxy"] = self.ed_proxy.text().strip()

        w = cfg.setdefault("webdav", {})
        w["url"] = self.ed_wd_url.text().strip()
        w["username"] = self.ed_wd_user.text().strip()
        w["password"] = self.ed_wd_password.text().strip()
        w["remote_dir"] = self.ed_wd_dir.text().strip() or "CtrlTranslate"
        return cfg

    def _save(self) -> None:
        cfg = self._collect_into(copy.deepcopy(self.cfg))
        self.config_saved.emit(cfg)

    def show_saved(self) -> None:
        self.btn_save.setText("✓ 已保存")
        self.btn_save.setEnabled(False)
        QTimer.singleShot(300, self, self.accept)

    def _apply_theme(self) -> None:
        self.setStyleSheet(build_qss(palette(self.cfg["popup"]["theme"])))


# ---------------------------------------------------------------- 小工具

def _hint(text: str) -> QLabel:
    """说明文字统一形态：dim 灰 + 自动换行。

    不开换行的长说明会把表单最小宽度撑过滚动区视口（横向滚动又被禁用），
    右侧内容被整体裁掉——必须每条都换行。"""
    lbl = QLabel(text)
    lbl.setObjectName("dim")
    lbl.setWordWrap(True)
    return lbl


def _wrap_h(layout: QHBoxLayout) -> QWidget:
    w = QWidget()
    w.setObjectName("rowWrap")  # 卡片内行容器透明走 QSS #rowWrap（后代选择器会误伤输入控件）
    layout.setContentsMargins(0, 0, 0, 0)
    w.setLayout(layout)
    return w


def _shortcut_hint(editor: QLineEdit, toggle: ToggleSwitch) -> ShortcutHint:
    hint = ShortcutHint(editor)

    def update() -> None:
        hint.set_shortcut(format_hotkey(editor.text()) if toggle.isChecked() else "")

    editor.textChanged.connect(update)
    toggle.toggled.connect(update)
    update()
    return hint


def _hbox(*widgets) -> QWidget:
    lay = QHBoxLayout()
    lay.setContentsMargins(0, 0, 0, 0)
    for i, w in enumerate(widgets):
        lay.addWidget(w, 1 if i == 0 else 0)
    return _wrap_h(lay)


def _scroll(page: QWidget) -> QWidget:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)  # 表单只允许纵向滚动
    area.setWidget(page)
    return area


def _select_combo(combo: QComboBox, data: str) -> None:
    idx = combo.findData(data)
    if idx >= 0:
        combo.setCurrentIndex(idx)
