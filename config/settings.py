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
DEFAULT_TTS_VOICE: str = "id-ID-GadisNeural"
ENABLE_WAKE_WORD: bool = True
DEFAULT_WAKE_WORD: str = "mozza"
DEFAULT_GEMINI_MODEL: str = "gemini-3.5-flash-lite"
DEFAULT_BRAIN_PROVIDER: str = "gemini"
DEFAULT_OLLAMA_URL: str = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL: str = "qwen2.5:7b"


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


def save_env_value(key: str, value: str, env_path: Path | None = None) -> None:
    """Menyimpan atau memperbarui satu pasangan KEY=VALUE di file .env."""
    target = env_path or (BASE_DIR / ".env")
    lines: list[str] = []
    if target.exists():
        lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
    updated = False
    new_lines: list[str] = []
    prefix = f"{key}="
    for line in lines:
        if line.strip().startswith(prefix):
            new_lines.append(f"{key}={value}")
            updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(f"{key}={value}")
    target.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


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

    brain_provider: str  # "gemini" | "ollama"
    gemini_api_key: str
    gemini_model: str
    ollama_base_url: str
    ollama_model: str
    widget_always_on_top: bool
    widget_opacity: float
    widget_last_pos: tuple[int, int]
    voice_hotkey: str
    voice_silence_timeout_sec: float
    voice_stt_mode: str  # "auto" | "gemini_audio" | "faster_whisper"
    enable_tts_feedback: bool
    enable_wake_word: bool
    wake_word: str
    tts_voice: str = DEFAULT_TTS_VOICE
    dry_run: bool = False


def load_settings(
    *,
    dry_run: bool = False,
    model_override: str | None = None,
    brain_override: str | None = None,
) -> MozzaSettings:
    """Memuat seluruh pengaturan mozza1 dari environment variable dan state tersimpan."""
    raw_brain = (brain_override or os.getenv("BRAIN_PROVIDER", DEFAULT_BRAIN_PROVIDER)).strip().lower()
    brain_provider = "ollama" if raw_brain in {"ollama", "qwen", "local"} else "gemini"

    gemini_model = DEFAULT_GEMINI_MODEL
    ollama_model = os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL).strip() or DEFAULT_OLLAMA_MODEL
    if brain_provider == "ollama":
        if model_override:
            ollama_model = model_override.strip()
        gemini_model = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    else:
        gemini_model = (model_override or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip() or DEFAULT_GEMINI_MODEL

    return MozzaSettings(
        brain_provider=brain_provider,
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=gemini_model,
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", DEFAULT_OLLAMA_URL).strip() or DEFAULT_OLLAMA_URL,
        ollama_model=ollama_model,
        widget_always_on_top=_parse_bool(
            os.getenv("WIDGET_ALWAYS_ON_TOP"), WIDGET_ALWAYS_ON_TOP
        ),
        widget_opacity=_parse_float(os.getenv("WIDGET_OPACITY"), WIDGET_OPACITY, 0.25, 1.0),
        widget_last_pos=load_widget_position(),
        voice_hotkey=os.getenv("VOICE_HOTKEY", VOICE_HOTKEY).strip() or VOICE_HOTKEY,
        voice_silence_timeout_sec=_parse_float(
            os.getenv("VOICE_SILENCE_TIMEOUT_SEC"), VOICE_SILENCE_TIMEOUT_SEC, 0.5, 5.0
        ),
        voice_stt_mode=os.getenv("VOICE_STT_MODE", "auto").strip() or "auto",
        enable_tts_feedback=_parse_bool(
            os.getenv("ENABLE_TTS_FEEDBACK"), ENABLE_TTS_FEEDBACK
        ),
        enable_wake_word=_parse_bool(os.getenv("ENABLE_WAKE_WORD"), ENABLE_WAKE_WORD),
        wake_word=os.getenv("WAKE_WORD", DEFAULT_WAKE_WORD).strip() or DEFAULT_WAKE_WORD,
        tts_voice=os.getenv("TTS_VOICE", DEFAULT_TTS_VOICE).strip() or DEFAULT_TTS_VOICE,
        dry_run=dry_run,
    )
