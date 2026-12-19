"""Pengaturan global mozza1 termasuk posisi widget melayang, suara, hotkey, dan TTS."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATE_FILE = BASE_DIR / "config" / "widget_state.json"

# Konstanta default yang diminta spesifikasi
WIDGET_ALWAYS_ON_TOP: bool = True
WIDGET_OPACITY: float = 0.92
WIDGET_LAST_POS: tuple[int, int] = (40, 40)
VOICE_HOTKEY: str = "ctrl+space"
VOICE_SILENCE_TIMEOUT_SEC: float = 1.5
ENABLE_TTS_FEEDBACK: bool = True
ENABLE_WAKE_WORD: bool = True
DEFAULT_WAKE_WORD: str = "mozza"
DEFAULT_GEMINI_MODEL: str = "gemini-4-hydrogen"


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "ya", "on"}


def _parse_float(raw: str | None, default: float, min_val: float, max_val: float) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
    except ValueError:
        return default
    return max(min_val, min(max_val, val))


def load_widget_position(state_file: Path = STATE_FILE) -> tuple[int, int]:
    """Memuat koordinat terakhir widget (x, y) dari file state JSON."""
    try:
        if state_file.exists():
            data = json.loads(state_file.read_text(encoding="utf-8"))
            x = int(data.get("x", WIDGET_LAST_POS[0]))
            y = int(data.get("y", WIDGET_LAST_POS[1]))
            return (x, y)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        pass
    return WIDGET_LAST_POS


def save_widget_position(x: int, y: int, state_file: Path = STATE_FILE) -> tuple[int, int]:
    """Menyimpan koordinat terakhir widget (x, y) agar posisi bertahan setelah restart."""
    pos = (int(x), int(y))
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"x": pos[0], "y": pos[1]}
        state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError:
        pass
    return pos


@dataclass(slots=True)
class MozzaSettings:
    """Konfigurasi runtime lengkap untuk mozza1."""

    gemini_api_key: str
    gemini_model: str
    widget_always_on_top: bool
    widget_opacity: float
    widget_last_pos: tuple[int, int]
    voice_hotkey: str
    voice_silence_timeout_sec: float
    voice_stt_mode: str  # "gemini_audio" | "faster_whisper"
    enable_tts_feedback: bool
    enable_wake_word: bool
    wake_word: str
    dry_run: bool = False


def load_settings(*, dry_run: bool = False, model_override: str | None = None) -> MozzaSettings:
    """Memuat seluruh pengaturan mozza1 dari environment variable dan state tersimpan."""
    return MozzaSettings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=(model_override or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip()
        or DEFAULT_GEMINI_MODEL,
        widget_always_on_top=_parse_bool(
            os.getenv("WIDGET_ALWAYS_ON_TOP"), WIDGET_ALWAYS_ON_TOP
        ),
        widget_opacity=_parse_float(os.getenv("WIDGET_OPACITY"), WIDGET_OPACITY, 0.25, 1.0),
        widget_last_pos=load_widget_position(),
        voice_hotkey=os.getenv("VOICE_HOTKEY", VOICE_HOTKEY).strip() or VOICE_HOTKEY,
        voice_silence_timeout_sec=_parse_float(
            os.getenv("VOICE_SILENCE_TIMEOUT_SEC"), VOICE_SILENCE_TIMEOUT_SEC, 0.5, 5.0
        ),
        voice_stt_mode=os.getenv("VOICE_STT_MODE", "gemini_audio").strip() or "gemini_audio",
        enable_tts_feedback=_parse_bool(
            os.getenv("ENABLE_TTS_FEEDBACK"), ENABLE_TTS_FEEDBACK
        ),
        enable_wake_word=_parse_bool(os.getenv("ENABLE_WAKE_WORD"), ENABLE_WAKE_WORD),
        wake_word=os.getenv("WAKE_WORD", DEFAULT_WAKE_WORD).strip() or DEFAULT_WAKE_WORD,
        dry_run=dry_run,
    )
