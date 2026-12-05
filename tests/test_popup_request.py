"""Regression tests for rendering, screenshot retry and request ownership."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QObject, QRect
from PySide6.QtWidgets import QApplication

import main
from app.config import DEFAULT_CONFIG
from app.ui.popup import TranslatePopup


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def popup(qapp):
    p = TranslatePopup(lambda: DEFAULT_CONFIG, tts=None)
    yield p
    p.hide()
    p.deleteLater()


def test_current_task_only_updates_translation(popup):
    popup.show_translation("first", 1)
    popup.show_translation("second", 2)
    popup.on_done("stale", 1)
    assert not popup._translated
    popup.on_done("line 1\nline 2", 2)
    assert popup.result_view.toPlainText() == "line 1\nline 2"


def test_screenshot_has_distinct_recognizing_and_translating_states(popup):
    popup.show_translation("", 42, method="ocr", selection_area=QRect(100, 100, 50, 25), recognizing=True)
    assert popup.source_label.isHidden()
    assert "识别" in popup._loading_hint.text()
    popup.show_recognized_text("Recognized text", 42, kind="translate")
    assert not popup.source_label.isHidden()
    assert popup._source == "Recognized text"
    assert "翻译" in popup._loading_hint.text()


def test_failed_screenshot_has_retry_even_without_text(popup):
    seen = []
    popup.retry_requested.connect(lambda tid, source: seen.append((tid, source)))
    popup.show_translation("", 42, recognizing=True)
    popup.on_error("识别失败", 42)
    assert not popup.btn_recover.isHidden()
    popup.btn_recover.click()
    assert seen == [(42, "")]


def test_first_message_fits_content_and_goes_to_service_settings(popup):
    seen = []
    popup.settings_requested.connect(seen.append)
    popup.show_message("请填写 API Key。", settings_page="provider")

    assert popup.width() == DEFAULT_CONFIG["popup"]["width"]
    assert popup.height() == popup.sizeHint().height() < 180
    assert popup.result_view.verticalScrollBar().maximum() == 0
    assert not popup.btn_settings.isHidden()
    popup.btn_settings.click()
    assert seen == ["provider"]

    popup.show_translation("A prism splits light.", 43)
    popup.on_error("请求超时。", 43)
    assert "A prism splits light." in popup.source_label.toPlainText()
    assert not popup.btn_speak_source.isHidden()
    assert popup.btn_settings.isHidden()
    assert not popup.btn_recover.isHidden()
    popup.show_translation("A prism splits light.", 44)
    assert popup.btn_recover.isHidden()


def test_first_message_is_readable_in_narrow_large_font_popup(qapp):
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["popup"].update({"width": 320, "font_size": 22})
    popup = TranslatePopup(lambda: cfg, tts=None)
    popup.show_message("请在设置的「翻译服务」中填写 API Key。", settings_page="provider")
    qapp.processEvents()
    assert popup.width() == 320
    assert popup.result_view.document().size().height() <= popup.result_view.viewport().height()
    assert popup.result_view.verticalScrollBar().maximum() == 0
    popup.hide()


def test_source_preview_marks_truncation_and_can_show_full_text(popup):
    source = "The algorithm updates its parameters. " * 8 + "This is the end."
    popup.show_translation(source, 45)
    assert popup.source_label.toPlainText().endswith("…")
    assert not popup.btn_expand.isHidden()
    popup.btn_expand.click()
    assert popup.source_label.toPlainText().endswith("This is the end.")


def test_dismissed_popup_stays_hidden_on_late_error(popup):
    popup.show_translation("first", 1)
    popup.hide()
    popup.on_error("late error", 1)
    assert not popup.isVisible()


def test_outside_dismissal_wins_over_error_during_fade(popup):
    popup.show_translation("first", 1)
    popup.setWindowOpacity(1.0)
    popup._dismiss_outside(popup._dismiss_generation)
    closing = popup._close_anim
    assert closing is not None

    popup.on_error("late error", 1)
    assert popup._close_anim is closing
    closing.setCurrentTime(closing.duration())

    assert not popup.isVisible()


@pytest.fixture()
def controller(qapp):
    app = main.CtrlApp.__new__(main.CtrlApp)
    QObject.__init__(app)
    app.cfg = deepcopy(DEFAULT_CONFIG)
    app.cfg["provider"]["api_key"] = "offline-test"
    app._overlay = None
    app._pending_capture = None
    app.capture = Mock()
    app.popup = Mock()
    app.tts = Mock()
    app.translator = Mock()
    app.translator.translate.return_value = 100
    app.translator.translate_image.return_value = 101
    return app


def test_configuration_hint_routes_to_the_setting_that_needs_attention(controller):
    controller.cfg["ocr"]["model"] = ""
    assert not controller._check_configuration(image=True)
    assert controller.popup.show_message.call_args.kwargs["settings_page"] == "trigger"

    controller.cfg["provider"]["api_key"] = ""
    assert not controller._check_configuration(image=True)
    assert controller.popup.show_message.call_args.kwargs["settings_page"] == "provider"


def test_selected_text_can_be_read_without_translation_key(controller, qapp, monkeypatch):
    controller.cfg["provider"]["api_key"] = ""
    controller.capture.capture.return_value = 1
    monkeypatch.setattr(main, "get_foreground_app", lambda: "Reader")
    popup = TranslatePopup(lambda: controller.cfg, tts=controller.tts)
    controller.popup = popup
    text = "The selected text is available offline."
    try:
        controller.on_hotkey()
        controller.capture.capture.assert_called_once()
        controller.on_captured(1, text, "uia")

        assert not popup.btn_speak_source.isHidden()
        assert not popup.btn_settings.isHidden()
        assert popup.btn_speak_trans.isHidden()
        popup.btn_speak_source.click()
        controller.tts.speak.assert_called_once_with(text, "en")
        controller.translator.translate.assert_not_called()
    finally:
        popup.hide()
        popup.deleteLater()


def test_busy_capture_cannot_overwrite_source_app_or_intent(controller, monkeypatch):
    monkeypatch.setattr(main, "get_foreground_app", Mock(side_effect=["Reader A", "Reader B"]))
    controller.capture.capture.side_effect = [1, None]
    controller.on_hotkey()
    controller.on_term()
    controller.on_captured(1, "text from Reader A", "uia")

    assert controller._request.source_app == "Reader A"
    controller.translator.translate.assert_called_once_with("text from Reader A", use_cache=True, raw=False)


def test_retry_after_recognition_reuses_ocr_text_and_tracks_archive(controller, monkeypatch):
    archive = Mock()
    monkeypatch.setattr(main, "record_history", archive)
    controller._submit(main.TranslationRequest("", "ocr", "OCR", png=b"image"))
    controller.on_ocr_text("Recognized text", 101)
    controller.on_retry(101, "Recognized text")

    assert controller.translator.translate_image.call_count == 1
    controller.translator.translate.assert_called_once_with("Recognized text", use_cache=False, raw=False)
    controller.on_translated("late response", 101)
    controller.on_translated("translated text", 100)
    controller.on_translated("duplicate", 100)
    archive.assert_called_once_with(controller.cfg, "Recognized text", "translated text", "OCR")
