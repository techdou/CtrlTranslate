"""Regression tests for configuring a provider and clearing a history filter."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from app.config import DEFAULT_CONFIG, load_config, save_config
from app.db import database
from app.ui.library import LibraryWindow
from app.ui.popup import TranslatePopup
from app.ui.settings import SettingsDialog


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def test_provider_setup_keeps_fields_on_failure_and_saves(qapp, tmp_path):
    translator = Mock()
    dialog = SettingsDialog(deepcopy(DEFAULT_CONFIG), translator)
    dialog.show()
    assert dialog.key_link.isVisible()
    assert not dialog.ed_base_url.isVisible()

    dialog.ed_api_key.setText("incorrect-key")
    dialog.btn_test.click()
    _, fail = translator.test_connection.call_args.args
    fail("认证失败，请检查 API Key")
    assert dialog.ed_api_key.text() == "incorrect-key"
    assert dialog.btn_test.isEnabled()
    assert "认证失败" in dialog.lbl_test.text()

    dialog.ed_api_key.setText("new-key")
    dialog.btn_test.click()
    ok, _ = translator.test_connection.call_args.args
    dialog.ed_api_key.setText("final-key")
    ok("连接成功")
    assert not dialog.lbl_test.text()
    assert dialog.btn_test.isEnabled()
    dialog.btn_test.click()
    ok, _ = translator.test_connection.call_args.args
    ok("连接成功")
    assert dialog.lbl_test.text() == "连接成功"

    path = tmp_path / "config.json"
    dialog.config_saved.connect(lambda config: save_config(config, path))
    dialog.btn_save.click()
    reopened = SettingsDialog(load_config(path), translator)
    assert reopened.ed_api_key.text() == "final-key"
    dialog.close()
    reopened.close()


def test_custom_provider_expands_endpoint_settings(qapp):
    dialog = SettingsDialog(deepcopy(DEFAULT_CONFIG), Mock())
    dialog.show()
    dialog.cb_preset.setCurrentIndex(dialog.cb_preset.findData("custom"))
    assert dialog.btn_advanced.isChecked()
    assert not dialog.key_link.isVisible()
    assert dialog.ed_base_url.isVisible()
    dialog.close()


def test_thinking_controls_follow_the_model_and_persist(qapp, tmp_path):
    translator = Mock()
    dialog = SettingsDialog(deepcopy(DEFAULT_CONFIG), translator)
    dialog.show()
    assert not dialog.ck_thinking.isEnabled()
    assert not dialog.ck_thinking.isChecked()

    dialog.cb_preset.setCurrentIndex(dialog.cb_preset.findData("deepseek"))
    assert dialog.ck_thinking.isEnabled() and dialog.ck_thinking.isVisible()
    assert not dialog.cb_thinking_effort.isEnabled()
    dialog.ck_thinking.setFocus()
    QTest.keyClick(dialog.ck_thinking, Qt.Key.Key_Space)
    assert dialog.ck_thinking.isChecked()
    assert dialog.cb_thinking_effort.isEnabled()
    dialog.cb_thinking_effort.setCurrentIndex(dialog.cb_thinking_effort.findData("max"))
    dialog.btn_test.click()
    assert translator.test_connection.call_args.kwargs["thinking_enabled"] is True
    assert translator.test_connection.call_args.kwargs["thinking_effort"] == "max"

    path = tmp_path / "config.json"
    dialog.config_saved.connect(lambda config: save_config(config, path))
    dialog.btn_save.click()
    reopened = SettingsDialog(load_config(path), translator)
    try:
        assert reopened.ck_thinking.isChecked()
        assert reopened.cb_thinking_effort.currentData() == "max"
        reopened.cb_preset.setCurrentIndex(reopened.cb_preset.findData("agnes"))
        assert not reopened.ck_thinking.isEnabled()
        reopened.ed_fb_url.setText("https://api.siliconflow.cn/v1")
        reopened.cb_fb_model.setCurrentText("Qwen/Qwen3-8B")
        assert not reopened.ck_thinking.isEnabled()
        reopened.ed_fb_key.setText("fake-key")
        assert reopened.ck_thinking.isEnabled()
        assert reopened.cb_thinking_effort.isHidden()
        assert "仅对备用模型生效" in reopened.lbl_thinking.text()
    finally:
        reopened.close()
        dialog.close()


def test_agnes_preset_uses_its_own_key_and_keeps_zhipu_default(qapp):
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["provider"]["api_key"] = "zhipu-test-key"
    cfg["provider"]["fallback"] = dict(cfg["provider"]["fallback"],
                                      base_url=cfg["provider"]["base_url"], api_key="backup-test-key")
    translator = Mock()
    dialog = SettingsDialog(cfg, translator)
    try:
        assert dialog.cb_preset.currentData() == "zhipu"
        for combo in (dialog.cb_preset, dialog.cb_fb_preset):
            index = combo.findData("agnes")
            assert index >= 0
            assert "免费" in combo.itemText(index)
            combo.setCurrentIndex(index)
        assert dialog.ed_api_key.text() == dialog.ed_fb_key.text() == ""
        assert dialog.ed_base_url.text() == dialog.ed_fb_url.text() == "https://apihub.agnes-ai.com/v1"
        assert dialog.cb_model.currentText() == dialog.cb_fb_model.currentText() == "agnes-3.0-flash"
        dialog.ed_api_key.setText("agnes-test-key")
        dialog.btn_test.click()
        assert translator.test_connection.call_args.kwargs["endpoint"] == (
            "https://apihub.agnes-ai.com/v1", "agnes-test-key", "agnes-3.0-flash"
        )
        assert cfg["provider"]["api_key"] == "zhipu-test-key"
    finally:
        dialog.close()


def test_configuration_shortcut_switches_existing_dialog_to_target_field(qapp):
    dialog = SettingsDialog(deepcopy(DEFAULT_CONFIG), Mock())
    dialog.show()
    dialog.nav.setCurrentRow(1)

    dialog.focus_configuration("trigger")
    assert dialog.cb_ocr_model.isVisible()
    assert dialog.focusWidget() in (dialog.cb_ocr_model, dialog.cb_ocr_model.lineEdit())

    dialog.focus_configuration("provider")
    assert dialog.ed_api_key.isVisible()
    assert dialog.focusWidget() is dialog.ed_api_key
    dialog.close()


def test_popup_font_choice_previews_persists_and_applies_to_result(qapp, tmp_path):
    path = tmp_path / "config.json"
    path.write_text('{"popup": {"font_size": 16}}', encoding="utf-8")
    dialog = SettingsDialog(load_config(path), Mock())
    dialog.show()
    dialog.nav.setCurrentRow(3)
    assert dialog.rb_sans.isChecked()
    assert dialog.reading_preview.font().pixelSize() == 16

    dialog.rb_serif.click()
    dialog.sp_font.setValue(18)
    assert dialog.reading_preview.font().families()[:2] == ["Georgia", "SimSun"]
    assert dialog.reading_preview.font().pixelSize() == 18
    dialog.config_saved.connect(lambda config: save_config(config, path))
    dialog.btn_save.click()

    cfg = load_config(path)
    assert cfg["popup"]["font_style"] == "serif"
    reopened = SettingsDialog(cfg, Mock())
    assert reopened.rb_serif.isChecked()
    popup = TranslatePopup(lambda: cfg, None)
    popup.show_result("Visual cues", "视觉提示")
    assert popup.result_view.document().defaultFont().families()[:2] == ["Georgia", "SimSun"]
    assert popup.result_view.document().defaultFont().pixelSize() == 18
    popup.hide()
    reopened.close()
    dialog.close()


def test_clear_search_restores_rows_without_refresh(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "history.db")
    database.add_history("Prism", "棱镜")
    database.add_history("Light", "光")
    window = LibraryWindow()
    window.show()

    search = window.ed_search
    search.setText("Prism")
    QTest.keyClick(search, Qt.Key.Key_Return)
    assert window.tab_history.rowCount() == 1

    qapp.processEvents()
    clear = next(button for button in search.findChildren(QToolButton) if button.isVisible())
    QTest.mouseClick(clear, Qt.MouseButton.LeftButton)
    assert search.text() == ""
    assert window.tab_history.rowCount() == 2
    assert window.tab_history.columnWidth(3) < window.tab_history.columnWidth(1)
    window.close()
