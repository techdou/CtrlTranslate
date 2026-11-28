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
    popup.btn_retry.click()
    assert seen == [(42, "")]


def test_dismissed_popup_stays_hidden_on_late_error(popup):
    popup.show_translation("first", 1)
    popup.hide()
    popup.on_error("late error", 1)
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
