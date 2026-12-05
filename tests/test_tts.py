"""TTS 纯函数单测：语速换算 + 自定义引擎请求组装 + 语言检测。"""

import pytest

from app.core.tts import _custom_request, _detect_lang, _rate_to_speed
from app.config import DATA_DIR

CUSTOM = {
    "base_url": "https://tts.example/v1",
    "model": "some-tts-model",
    "voice": "alloy",
    "api_key": "sk-tts",
}


# ---------------------------------------------------------------- 语速换算

def test_rate_to_speed_basic():
    assert _rate_to_speed("+0%") == 1.0
    assert _rate_to_speed("+15%") == 1.15
    assert _rate_to_speed("-50%") == 0.5


def test_rate_to_speed_clamped_and_invalid():
    assert _rate_to_speed("+1000%") == 4.0   # 上限截断
    assert _rate_to_speed("-100%") == 0.25   # 下限截断
    assert _rate_to_speed("bad") == 1.0
    assert _rate_to_speed(None) == 1.0


# ---------------------------------------------------------------- 语言检测

def test_detect_lang():
    assert _detect_lang("你好，今天天气不错") == "zh"
    assert _detect_lang("Hello, how are you today") == "en"
    assert _detect_lang("神经网络 neural network 的训练") == "zh"   # 混排含汉字即中文
    assert _detect_lang("attention is all you need") == "en"
    assert _detect_lang("") == "en"  # 空文本按英文，调用方已挡掉空串


# ---------------------------------------------------------------- 请求组装

def test_custom_request_full_config():
    req = _custom_request(CUSTOM, "+0%", "hello")
    assert req is not None
    (base_url, api_key, kwargs), cache = req
    assert base_url == CUSTOM["base_url"]
    assert api_key == CUSTOM["api_key"]
    assert kwargs == {
        "model": CUSTOM["model"], "input": "hello",
        "response_format": "mp3", "voice": "alloy",
    }  # speed==1.0 不传
    assert cache.parent == DATA_DIR / "tts_cache" and cache.suffix == ".mp3"


def test_custom_request_speed_and_voice_optional():
    req = _custom_request(dict(CUSTOM, voice=""), "+30%", "hi")
    (base_url, _key, kwargs), _cache = req
    assert "voice" not in kwargs        # 音色留空不传，走服务端默认
    assert kwargs["speed"] == 1.3      # 语速非默认才传


def test_custom_request_incomplete_returns_none():
    for missing in ("base_url", "model", "api_key"):
        c = dict(CUSTOM)
        c[missing] = ""
        assert _custom_request(c, "+0%", "hi") is None
    assert _custom_request({}, "+0%", "hi") is None


def test_custom_request_cache_key_separates_inputs():
    r1 = _custom_request(CUSTOM, "+0%", "a")
    r2 = _custom_request(CUSTOM, "+0%", "b")
    r3 = _custom_request(dict(CUSTOM, model="other"), "+0%", "a")
    assert r1[1] != r2[1]   # 文本不同
    assert r1[1] != r3[1]   # 模型不同


# ---------------------------------------------------------------- SAPI 中断旗标

@pytest.fixture()
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_stop_invalidates_queued_playback(qapp):
    import threading
    from app.core.tts import TTSService

    svc = TTSService(lambda: {})
    job = svc._job = threading.Event()
    assert svc._player is None
    worker = threading.Thread(target=svc.play_requested.emit, args=("any.mp3", 1.0, job))
    worker.start()
    worker.join()
    svc.stop()
    qapp.processEvents()
    assert job.is_set()
    assert svc._player is None


def test_file_playback_initializes_once_on_gui_thread(qapp, monkeypatch):
    import threading
    from unittest.mock import Mock
    from app.core.tts import TTSService

    svc = TTSService(lambda: {})
    player = Mock()
    creation_threads = []

    def create_player():
        creation_threads.append(threading.get_ident())
        return player

    monkeypatch.setattr(svc, "_create_player", create_player)
    for path in ("first.mp3", "second.mp3"):
        job = svc._job = threading.Event()
        worker = threading.Thread(target=svc.play_requested.emit, args=(path, 0.7, job))
        worker.start()
        worker.join()
        qapp.processEvents()
        assert player.setSource.call_args.args[0].fileName() == path
        svc.stop()

    assert creation_threads == [threading.get_ident()]
    assert player.play.call_count == 2
    player.audioOutput().setVolume.assert_called_with(0.7)


def test_failed_player_initialization_reports_error_and_can_retry(qapp, monkeypatch):
    import threading
    from unittest.mock import Mock
    from app.core.tts import TTSService

    svc = TTSService(lambda: {})
    player = Mock()
    monkeypatch.setattr(svc, "_create_player", Mock(side_effect=[RuntimeError("no audio backend"), player]))
    states = []
    svc.state_changed.connect(states.append)

    first_job = svc._job = threading.Event()
    svc._play_file("first.mp3", 1.0, first_job)
    assert svc._player is None
    assert states[-1].startswith("error:")

    svc.stop()
    next_job = svc._job = threading.Event()
    svc._play_file("second.mp3", 1.0, next_job)
    assert svc._player is player
    player.play.assert_called_once()


def test_speak_passes_global_proxy(qapp, monkeypatch):
    from unittest.mock import Mock
    from app.core import tts

    cfg = {"network": {"proxy": "http://proxy.invalid:8080"}, "tts": {"engine": "edge"}}
    svc = tts.TTSService(lambda: cfg)
    constructor = Mock()
    monkeypatch.setattr(tts.threading, "Thread", constructor)
    assert svc.speak("example")
    assert constructor.call_args.kwargs["args"][2] == cfg["network"]["proxy"]
    svc.stop()


@pytest.mark.parametrize("cancel", [False, True])
def test_online_failure_waits_for_queued_sapi_speech(qapp, monkeypatch, cancel):
    import threading
    from types import SimpleNamespace
    from unittest.mock import Mock, call

    import win32com.client
    from app.core import tts

    svc = tts.TTSService(lambda: {})
    job = svc._job = threading.Event()
    voice = Mock(Status=SimpleNamespace(RunningState=0))
    english = Mock()
    english.GetDescription.return_value = "Microsoft Zira Desktop"
    english.GetAttribute.return_value = "409;9"
    chinese = Mock()
    chinese.GetDescription.return_value = "Microsoft Huihui Desktop"
    chinese.GetAttribute.return_value = "804"
    voice.GetVoices.return_value = SimpleNamespace(Count=2, Item=[chinese, english].__getitem__)
    monkeypatch.setattr(win32com.client, "Dispatch", Mock(return_value=voice))
    monkeypatch.setattr(svc, "_edge_synth", Mock(return_value=False))
    states = []
    svc.state_changed.connect(states.append)

    def wait_until_done(_timeout):
        if cancel:
            job.set()
        return voice.WaitUntilDone.call_count == 2

    voice.WaitUntilDone.side_effect = wait_until_done
    svc._run("Hello.", {"engine": "auto", "voice_en": "en-US-AriaNeural"}, "", job)

    svc._edge_synth.assert_called_once()
    assert svc._player is None
    assert voice.Voice is english
    assert voice.Speak.call_args_list == ([call("Hello.", 17), call("", 19)] if cancel else [call("Hello.", 17)])
    assert voice.WaitUntilDone.call_args_list == [call(50)] * (1 if cancel else 2)
    assert states == (["playing"] if cancel else ["playing", "idle"])


def test_cleanup_tts_cache_deletes_oldest_beyond_cap(monkeypatch, tmp_path):
    """目录总量超上限时按 mtime 从旧到新删，最新文件保留。"""
    from app.core import tts as tts_mod

    monkeypatch.setattr(tts_mod, "TTS_CACHE_DIR", tmp_path)
    cap = 10 * 1024
    # 三个 4KB 文件共 12KB > 10KB：最旧的应被删（mtime 逐个 +100s）
    for i in range(3):
        p = tmp_path / f"a{i}.mp3"
        p.write_bytes(b"x" * 4096)
        stamp = 1_000_000_000 + i * 100
        import os

        os.utime(p, (stamp, stamp))

    freed = tts_mod.cleanup_tts_cache(max_bytes=cap)
    remaining = sorted(p.name for p in tmp_path.glob("*.mp3"))
    assert remaining == ["a1.mp3", "a2.mp3"]     # 最旧的 a0 被删
    assert freed == 4096
    # 未超限时零动作
    assert tts_mod.cleanup_tts_cache(max_bytes=cap) == 0


def test_cleanup_tts_cache_under_cap_noop(monkeypatch, tmp_path):
    from app.core import tts as tts_mod

    monkeypatch.setattr(tts_mod, "TTS_CACHE_DIR", tmp_path)
    (tmp_path / "only.mp3").write_bytes(b"x" * 100)
    assert tts_mod.cleanup_tts_cache(max_bytes=1024) == 0
    assert (tmp_path / "only.mp3").exists()
    # 目录不存在也不炸（glob 空目录）
    monkeypatch.setattr(tts_mod, "TTS_CACHE_DIR", tmp_path / "nope")
    assert tts_mod.cleanup_tts_cache(max_bytes=1024) == 0
