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
