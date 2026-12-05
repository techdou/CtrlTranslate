"""TTS 播报：edge-tts 在线合成（音质好）→ Windows SAPI 离线兜底，自动降级。

引擎三种：edge-tts（免费在线）、custom（OpenAI 兼容 /audio/speech，自定义
API 地址 + 模型 + 音色）、SAPI（Windows 系统语音）。auto = edge 失败转 SAPI；
custom 失败同样转 SAPI。

线程模型：合成在后台线程（asyncio.run 独立事件循环）；首次需要播放
音频文件时，在 Qt 主线程创建 QMediaPlayer，后续复用。合成结果按内容哈希缓存。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import uuid

from PySide6.QtCore import QObject, QUrl, Signal, Slot

from app.config import DATA_DIR, get_proxy

logger = logging.getLogger("ctrltrans.tts")

TTS_CACHE_DIR = DATA_DIR / "tts_cache"
SAPI_TEXT_LIMIT = 800
SAPI_ASYNC = 1
SAPI_PURGE_BEFORE_SPEAK = 2
SAPI_PLAIN_TEXT = 16
TTS_CACHE_MAX_BYTES = 200 * 1024 * 1024  # 合成缓存目录上限，超限删最旧


def cleanup_tts_cache(max_bytes: int = TTS_CACHE_MAX_BYTES) -> int:
    """按 mtime 从旧到新删除合成缓存，目录总量压回 max_bytes 内。返回释放字节数。

    每条唯一文本一个 mp3，OCR 长译文日积月累无上限——长年使用磁盘膨胀。
    """
    try:
        entries = []
        total = 0
        for p in TTS_CACHE_DIR.glob("*.mp3"):
            try:
                st = p.stat()
            except OSError:
                continue
            entries.append((st.st_mtime, st.st_size, p))
            total += st.st_size
        if total <= max_bytes:
            return 0
        freed = 0
        for _mtime, size, p in sorted(entries):  # 最旧先删
            if total <= max_bytes:
                break
            try:
                p.unlink()
                total -= size
                freed += size
            except OSError:
                pass
        if freed:
            logger.info("tts cache cleanup: freed %.1f MB", freed / 1024 / 1024)
        return freed
    except OSError:
        return 0


class TTSService(QObject):
    play_requested = Signal(str, float, object)
    worker_state = Signal(str, object)
    state_changed = Signal(str)

    def __init__(self, cfg_getter, parent: QObject | None = None):
        super().__init__(parent)
        self._cfg_getter = cfg_getter
        self._player = None
        self._file_job: threading.Event | None = None
        self.play_requested.connect(self._play_file)
        self.worker_state.connect(self._report_worker_state)
        self._job: threading.Event | None = None
        # 启动即后台清一次缓存目录（LRU 上限）——目录扫描别卡主线程
        threading.Thread(target=cleanup_tts_cache, daemon=True).start()

    # ---------------------------------------------------------------- API

    def speak(self, text: str, lang: str = "auto") -> bool:
        """播报文本。lang 仅保留兼容旧调用；音色由 _detect_lang 按内容自选。"""
        text = (text or "").strip()
        if not text:
            return False
        self.stop()
        cfg = self._cfg_getter()
        voice_cfg = cfg.get("tts", {})
        if not voice_cfg.get("enabled", True):
            return False
        self._job = threading.Event()
        threading.Thread(target=self._run, args=(text, voice_cfg, get_proxy(cfg), self._job), daemon=True).start()
        return True

    def stop(self) -> None:
        job, self._job = self._job, None
        self._file_job = None
        if job is not None:
            job.set()
        if self._player is not None:
            self._player.stop()
            self._player.setSource(QUrl())
        if job is not None:
            self.state_changed.emit("idle")

    @Slot(str, object)
    def _report_worker_state(self, state: str, job: threading.Event) -> None:
        if job is self._job and not job.is_set():
            self.state_changed.emit(state)

    # ---------------------------------------------------------------- 合成与播放

    def _run(self, text: str, cfg: dict, proxy: str, job: threading.Event) -> None:
        if job.is_set():
            return
        engine = cfg.get("engine", "auto")
        detected = _detect_lang(text)
        if engine == "custom" and self._custom_synth(text, cfg, proxy, job):
            return
        if engine in ("auto", "edge"):
            voice = cfg.get("voice_zh" if detected == "zh" else "voice_en", "")
            rate = cfg.get("rate", "+0%")
            volume = cfg.get("volume", "+0%")
            if voice and self._edge_synth(text, voice, rate, volume, proxy, job):
                return
            if engine == "edge":
                self.worker_state.emit("error:语音合成失败，可在设置切换为系统语音", job)
                return
        if not job.is_set():
            self._sapi_speak(text, detected, job)

    def _custom_synth(self, text: str, cfg: dict, proxy: str, job: threading.Event) -> bool:
        """OpenAI 兼容 /audio/speech 合成 mp3；失败返回 False（调用方降级 SAPI）。"""
        req = _custom_request(cfg.get("custom", {}), cfg.get("rate", "+0%"), text)
        if req is None:
            logger.warning("自定义 TTS 未配置完整（地址/模型/Key），降级 SAPI")
            return False
        (base_url, api_key, kwargs), cache = req
        tmp = cache.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            if not cache.exists():
                from openai import OpenAI

                kw: dict = {"base_url": base_url, "api_key": api_key,
                            "timeout": 60, "max_retries": 1}
                if proxy:
                    import httpx2

                    kw["http_client"] = httpx2.Client(proxy=proxy)
                with OpenAI(**kw) as client:
                    resp = client.audio.speech.create(**kwargs)
                cache.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_bytes(resp.content)
                tmp.replace(cache)
            vol = _parse_volume(cfg.get("volume", "+0%"))
            self.play_requested.emit(str(cache), vol, job)
            return True
        except Exception as e:
            logger.warning("自定义 TTS 合成失败，降级 SAPI：%s", e)
            return False
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                logger.debug("could not clean up temporary TTS file")

    def _edge_synth(self, text: str, voice: str, rate: str, volume: str,
                    proxy: str, job: threading.Event) -> bool:
        cache_key = hashlib.md5(f"{text}|{voice}|{rate}|{volume}".encode()).hexdigest()
        cache = TTS_CACHE_DIR / f"{cache_key}.mp3"
        tmp = cache.with_suffix(f".{uuid.uuid4().hex}.tmp")
        try:
            if not cache.exists():
                import edge_tts

                TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)

                async def _save() -> None:
                    # aiohttp 仅支持 http(s) 代理；socks 代理会抛错走 SAPI 降级
                    kw = {"proxy": proxy} if proxy else {}
                    await edge_tts.Communicate(
                        text, voice, rate=rate, volume=volume, **kw
                    ).save(str(tmp))

                asyncio.run(_save())
                tmp.replace(cache)
            vol = _parse_volume(volume)
            self.play_requested.emit(str(cache), vol, job)
            return True
        except Exception as e:
            logger.warning("edge-tts 失败，降级 SAPI：%s", e)
            return False
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                logger.debug("could not clean up temporary TTS file")

    def _create_player(self):
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

        player = QMediaPlayer()
        player.setAudioOutput(QAudioOutput(player))
        player.playbackStateChanged.connect(self._on_playback_state)
        player.mediaStatusChanged.connect(self._on_media_status)
        player.errorOccurred.connect(lambda _error, message: self._fail_file(message))
        player.setParent(self)
        return player

    @Slot(str, float, object)
    def _play_file(self, path: str, volume: float, job: threading.Event) -> None:
        if job is not self._job or job.is_set():
            return
        self._file_job = job
        try:
            if self._player is None:
                self._player = self._create_player()
            self._player.audioOutput().setVolume(volume)
            self._player.setSource(QUrl.fromLocalFile(path))
            if self._file_job is job:
                self._player.play()
        except Exception as exc:
            self._fail_file(str(exc))

    def _on_playback_state(self, state) -> None:
        if self._file_job is not None and state == self._player.PlaybackState.PlayingState:
            self._report_worker_state("playing", self._file_job)

    def _on_media_status(self, status) -> None:
        if self._file_job is not None and status == self._player.MediaStatus.EndOfMedia:
            self._finish_file("idle")

    def _fail_file(self, message: str) -> None:
        if self._file_job is not None:
            logger.warning("语音播放失败：%s", message)
            self._finish_file("error:语音播放失败，请检查音频输出设备")

    def _finish_file(self, state: str) -> None:
        job, self._file_job = self._file_job, None
        if job is not None:
            self._report_worker_state(state, job)

    # ---------------------------------------------------------------- SAPI 兜底

    def _sapi_speak(self, text: str, lang: str, job: threading.Event) -> None:
        """在同一个工作线程中提交、等待和取消 Windows 离线朗读。"""
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            voice = None
            try:
                voice = win32com.client.Dispatch("SAPI.SpVoice")
                _select_sapi_voice(voice, lang)
                if job.is_set():
                    return
                self.worker_state.emit("playing", job)
                flags = SAPI_ASYNC | SAPI_PLAIN_TEXT
                voice.Speak(text[:SAPI_TEXT_LIMIT], flags)
                # Speak 返回时任务可能仍在排队，RunningState 此时还未进入朗读。
                while not job.is_set() and not voice.WaitUntilDone(50):
                    pass
                if job.is_set():
                    voice.Speak("", flags | SAPI_PURGE_BEFORE_SPEAK)
                    return
                self.worker_state.emit("idle", job)
            finally:
                voice = None
                pythoncom.CoUninitialize()
        except Exception as e:
            logger.warning("SAPI 播报失败：%s", e)
            self.worker_state.emit("error:系统语音朗读失败，请检查 Windows 语音和音频输出设置", job)


def _parse_volume(spec: str) -> float:
    """'+0%'/'-50%' → 0..1"""
    try:
        return max(0.0, min(1.0, 1.0 + int(spec.replace("%", "")) / 100.0))
    except (ValueError, TypeError):
        return 1.0


def _detect_lang(text: str) -> str:
    """含任何汉字即按中文选音色——中文音色读英文单词可接受，反向很怪。"""
    text = text or ""
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return "zh" if cjk else "en"


def _rate_to_speed(rate: str) -> float:
    """edge-tts 语速 '+15%' → OpenAI speech speed 1.15（0.25–4.0 截断）。"""
    try:
        speed = 1.0 + int(str(rate).replace("%", "")) / 100.0
    except (ValueError, TypeError):
        return 1.0
    return max(0.25, min(4.0, speed))


def _custom_request(c: dict, rate: str, text: str):
    """组装自定义 TTS 请求；配置不完整返回 None。

    返回 ((base_url, api_key, kwargs), cache_path)。voice / speed 留默认时
    不传，保持最素请求以兼容各类 OpenAI 兼容服务。
    """
    base_url = c.get("base_url", "")
    model = c.get("model", "")
    api_key = c.get("api_key", "")
    if not (base_url and model and api_key):
        return None
    voice = c.get("voice", "")
    speed = _rate_to_speed(rate)
    kwargs: dict = {"model": model, "input": text, "response_format": "mp3"}
    if voice:
        kwargs["voice"] = voice
    if speed != 1.0:
        kwargs["speed"] = speed
    cache_key = hashlib.md5(f"custom|{base_url}|{model}|{voice}|{speed}|{text}".encode()).hexdigest()
    return (base_url, api_key, kwargs), TTS_CACHE_DIR / f"{cache_key}.mp3"


def _select_sapi_voice(voice, lang: str) -> None:
    """按 Windows 语言 ID 选择音色。找不到时保留系统默认音色。"""
    try:
        wanted = 0x04 if lang == "zh" else 0x09  # 中文和英文的主语言 ID
        voices = voice.GetVoices()  # late-binding 下必须显式调用
        for i in range(voices.Count):
            token = voices.Item(i)
            try:
                languages = token.GetAttribute("Language").split(";")
                if any((int(value, 16) & 0x3FF) == wanted for value in languages):
                    voice.Voice = token
                    return
            except Exception:
                continue  # 有些语音未提供 Language 属性
    except Exception:
        pass
