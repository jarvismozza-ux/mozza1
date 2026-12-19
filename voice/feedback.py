"""Umpan balik visual (status & warna) serta TTS ringan non-blocking untuk mozza1."""

from __future__ import annotations

import asyncio
import ctypes
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from enum import Enum

try:
    import edge_tts  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    edge_tts = None

try:
    import pyttsx3  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    pyttsx3 = None

DEFAULT_TTS_VOICE = "id-ID-GadisNeural"
_BRACKET_PREFIX_RE = re.compile(r"^\[[^\]]+\]\s*")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s,;]+")
_MD_RE = re.compile(r"[*_`#>~]+")


class WidgetState(str, Enum):
    """Status visual widget melayang sesuai spesifikasi."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    EXECUTING = "executing"
    CONFIRMING = "confirming"


@dataclass(frozen=True, slots=True)
class StateVisualSpec:
    primary_color: str
    border_color: str
    label: str


STATE_VISUALS: dict[WidgetState, StateVisualSpec] = {
    WidgetState.IDLE: StateVisualSpec(
        primary_color="#334155",
        border_color="#475569",
        label="Siap (Ctrl+Space)",
    ),
    WidgetState.LISTENING: StateVisualSpec(
        primary_color="#0ea5e9",
        border_color="#38bdf8",
        label="Mendengarkan...",
    ),
    WidgetState.THINKING: StateVisualSpec(
        primary_color="#eab308",
        border_color="#facc15",
        label="Memikirkan...",
    ),
    WidgetState.EXECUTING: StateVisualSpec(
        primary_color="#16a34a",
        border_color="#4ade80",
        label="Menjalankan...",
    ),
    WidgetState.CONFIRMING: StateVisualSpec(
        primary_color="#ea580c",
        border_color="#fb923c",
        label="Butuh Konfirmasi",
    ),
}


def clean_speech_text(text: str) -> str:
    """Membersihkan teks dari simbol teknis/markdown/URL agar terdengar natural saat diucapkan."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    cleaned = _BRACKET_PREFIX_RE.sub("", cleaned)
    cleaned = _URL_RE.sub("tautan tersebut", cleaned)
    cleaned = _WIN_PATH_RE.sub(lambda m: os.path.basename(m.group(0)) or "folder", cleaned)
    cleaned = _MD_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("\n", ". ")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned[:260]


def _play_mp3_file(mp3_path: str) -> bool:
    """Memutar file MP3 secara sinkron tanpa membuka jendela pemutar eksternal."""
    if sys.platform == "win32":
        try:
            winmm = ctypes.windll.winmm  # type: ignore[attr-defined]
            alias = "mozza_tts_clip"
            winmm.mciSendStringW(f"close {alias}", None, 0, 0)
            rc = winmm.mciSendStringW(f'open "{mp3_path}" type mpegvideo alias {alias}', None, 0, 0)
            if rc != 0:
                return False
            winmm.mciSendStringW(f"play {alias} wait", None, 0, 0)
            winmm.mciSendStringW(f"close {alias}", None, 0, 0)
            return True
        except Exception:
            return False

    for player in ("ffplay", "mpg123", "afplay"):
        found = shutil.which(player)
        if found:
            args = [found, "-nodisp", "-autoexit", "-loglevel", "quiet", mp3_path] if player == "ffplay" else [found, mp3_path]
            subprocess.run(args, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return False


def _speak_edge_neural(text: str, voice: str = DEFAULT_TTS_VOICE) -> bool:
    """Menghasilkan dan memutar suara neural Bahasa Indonesia yang natural lewat edge-tts."""
    if edge_tts is None:
        return False
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="mozza_tts_", suffix=".mp3")
        os.close(fd)

        async def _synth() -> None:
            communicate = edge_tts.Communicate(text, voice=voice, rate="+6%")
            await communicate.save(tmp_path)

        asyncio.run(_synth())
        return _play_mp3_file(tmp_path)
    except Exception:
        return False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _pick_indonesian_pyttsx3_voice(engine: object) -> None:
    """Memilih suara Indonesia (atau suara natural terbaik) pada pyttsx3 bila tersedia."""
    try:
        voices = engine.getProperty("voices") or []  # type: ignore[attr-defined]
        for v in voices:
            vid = str(getattr(v, "id", "") or "").lower()
            vname = str(getattr(v, "name", "") or "").lower()
            langs = " ".join(str(x).lower() for x in (getattr(v, "languages", None) or []))
            if "id-id" in vid or "id_id" in vid or "indonesia" in vname or "gadis" in vname or "ardi" in vname or "id" in langs:
                engine.setProperty("voice", v.id)  # type: ignore[attr-defined]
                return
    except Exception:
        pass


class TtsSpeaker:
    """Pemutar TTS non-blocking: prioritas Edge Neural TTS (natural), fallback pyttsx3 offline."""

    def __init__(self, enabled: bool = True, voice: str = DEFAULT_TTS_VOICE) -> None:
        self.enabled = enabled
        self.voice = voice or DEFAULT_TTS_VOICE
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        if self.enabled and (edge_tts is not None or pyttsx3 is not None):
            self._worker = threading.Thread(target=self._run_loop, daemon=True)
            self._worker.start()

    def _run_loop(self) -> None:
        engine = None
        if pyttsx3 is not None:
            try:
                engine = pyttsx3.init()
                _pick_indonesian_pyttsx3_voice(engine)
                engine.setProperty("rate", 168)
            except Exception:
                engine = None

        while True:
            text = self._queue.get()
            if text is None:
                break
            if not self.enabled:
                continue
            if _speak_edge_neural(text, self.voice):
                continue
            if engine is not None:
                try:
                    engine.say(text)
                    engine.runAndWait()
                except Exception:
                    pass

    def speak(self, text: str) -> None:
        """Menambahkan teks yang sudah dibersihkan ke antrean TTS."""
        if not self.enabled or not text.strip():
            return
        clean = clean_speech_text(text)
        if not clean:
            return
        if self._worker is not None:
            self._queue.put(clean)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled

    def stop(self) -> None:
        if self._worker is not None:
            self._queue.put(None)
