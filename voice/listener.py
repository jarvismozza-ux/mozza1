"""Penangkap audio mikrofon, VAD (silence timeout 1.5s), global hotkey, wake word opsional, dan STT."""

from __future__ import annotations

import io
import threading
import time
import wave
from dataclasses import dataclass
from typing import Callable

import numpy as np

try:
    import sounddevice as sd  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    sd = None

try:
    from pynput import keyboard  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    keyboard = None

try:
    from faster_whisper import WhisperModel  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    WhisperModel = None

SAMPLE_RATE = 16000
CHANNELS = 1
BLOCK_SIZE = 1024
DEFAULT_RMS_THRESHOLD = 0.015


@dataclass(slots=True)
class VoiceCaptureResult:
    """Hasil tangkapan suara: audio WAV siap kirim ke Gemini dan/atau teks transkripsi."""

    wav_bytes: bytes
    transcript: str | None = None
    duration_sec: float = 0.0


def pcm16_to_wav_bytes(pcm_int16: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Mengonversi array numpy int16 menjadi bytes format WAV standar."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_int16.tobytes())
    return buf.getvalue()


def compute_rms(chunk: np.ndarray) -> float:
    """Menghitung level energi RMS (0.0 - 1.0) dari frame audio float32/int16."""
    if chunk.size == 0:
        return 0.0
    arr = chunk.astype(np.float32)
    if np.issubdtype(chunk.dtype, np.integer):
        arr = arr / 32768.0
    return float(np.sqrt(np.mean(np.square(arr))))


def format_pynput_hotkey(hotkey: str) -> str:
    """Mengubah format 'ctrl+space' menjadi format pynput '<ctrl>+<space>'."""
    parts = [p.strip().lower() for p in hotkey.split("+") if p.strip()]
    mapped: list[str] = []
    for p in parts:
        if p in {"ctrl", "control", "alt", "shift", "cmd", "super", "win", "space", "enter", "esc", "tab"}:
            mapped.append(f"<{p}>")
        elif len(p) > 1 and p.startswith("f") and p[1:].isdigit():
            mapped.append(f"<{p}>")
        else:
            mapped.append(p)
    return "+".join(mapped)


class VoiceListener:
    """Manajer perekaman suara mikrofon dengan VAD silence timeout & global hotkey."""

    def __init__(
        self,
        *,
        hotkey: str = "ctrl+space",
        silence_timeout_sec: float = 1.5,
        stt_mode: str = "gemini_audio",
        rms_threshold: float = DEFAULT_RMS_THRESHOLD,
        wake_word: str = "",
        on_hotkey: Callable[[], None] | None = None,
        on_level: Callable[[float], None] | None = None,
        on_captured: Callable[[VoiceCaptureResult], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.hotkey = hotkey
        self.silence_timeout_sec = silence_timeout_sec
        self.stt_mode = stt_mode
        self.rms_threshold = rms_threshold
        self.wake_word = wake_word.strip().lower()
        self.on_hotkey = on_hotkey
        self.on_level = on_level
        self.on_captured = on_captured
        self.on_error = on_error

        self.paused = False
        self._recording = False
        self._stop_event = threading.Event()
        self._rec_thread: threading.Thread | None = None
        self._hotkey_listener: object | None = None
        self._whisper_model: object | None = None

    @property
    def is_recording(self) -> bool:
        return self._recording

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if paused and self._recording:
            self.stop_recording()

    def start_hotkey_listener(self) -> bool:
        """Memulai global hotkey listener (misal Ctrl+Space) di background."""
        if keyboard is None or self.on_hotkey is None:
            return False
        if self._hotkey_listener is not None:
            return True
        try:
            combo = format_pynput_hotkey(self.hotkey)

            def _trigger() -> None:
                if not self.paused and self.on_hotkey is not None:
                    self.on_hotkey()

            listener = keyboard.GlobalHotKeys({combo: _trigger})
            listener.daemon = True
            listener.start()
            self._hotkey_listener = listener
            return True
        except Exception:
            return False

    def stop_hotkey_listener(self) -> None:
        if self._hotkey_listener is not None:
            try:
                self._hotkey_listener.stop()  # type: ignore[attr-defined]
            except Exception:
                pass
            self._hotkey_listener = None

    def toggle_recording(self) -> bool:
        """Memulai rekaman jika idle, atau menghentikannya jika sedang merekam."""
        if self.paused:
            return False
        if self._recording:
            self.stop_recording()
            return False
        return self.start_recording()

    def start_recording(self) -> bool:
        if self._recording or self.paused:
            return False
        if sd is None:
            if self.on_error:
                self.on_error("Library sounddevice/PortAudio tidak tersedia di perangkat ini.")
            return False

        self._stop_event.clear()
        self._recording = True
        self._rec_thread = threading.Thread(target=self._record_loop, daemon=True)
        self._rec_thread.start()
        return True

    def stop_recording(self) -> None:
        self._stop_event.set()

    def transcribe_locally(self, wav_bytes: bytes) -> str | None:
        """Transkripsi lokal opsional memakai faster-whisper bila stt_mode='faster_whisper'."""
        if WhisperModel is None:
            return None
        try:
            if self._whisper_model is None:
                self._whisper_model = WhisperModel("small", device="cpu", compute_type="int8")
            segments, _ = self._whisper_model.transcribe(io.BytesIO(wav_bytes), language="id")  # type: ignore[attr-defined]
            text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
            return text or None
        except Exception:
            return None

    def _record_loop(self) -> None:
        chunks: list[np.ndarray] = []
        started_at = time.monotonic()
        last_speech_at = started_at
        heard_speech = False
        max_duration_sec = 25.0

        try:
            with sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=BLOCK_SIZE,
            ) as stream:
                while not self._stop_event.is_set():
                    data, _ = stream.read(BLOCK_SIZE)
                    chunks.append(data.copy())
                    rms = compute_rms(data)
                    if self.on_level:
                        self.on_level(min(1.0, rms * 10.0))

                    now = time.monotonic()
                    if rms >= self.rms_threshold:
                        heard_speech = True
                        last_speech_at = now

                    # Deteksi akhir bicara otomatis setelah silence timeout
                    if heard_speech and (now - last_speech_at) >= self.silence_timeout_sec:
                        break
                    if (now - started_at) >= max_duration_sec:
                        break
        except Exception as exc:
            self._recording = False
            if self.on_error:
                self.on_error(f"Gagal mengakses mikrofon: {exc}")
            return

        self._recording = False
        if not chunks:
            if self.on_error:
                self.on_error("Tidak ada audio yang terekam.")
            return

        pcm = np.concatenate(chunks, axis=0)
        duration = round(len(pcm) / float(SAMPLE_RATE), 2)
        wav_bytes = pcm16_to_wav_bytes(pcm, SAMPLE_RATE)

        transcript: str | None = None
        if self.stt_mode == "faster_whisper":
            transcript = self.transcribe_locally(wav_bytes)
            if self.wake_word and transcript:
                low = transcript.lower()
                if self.wake_word not in low:
                    if self.on_error:
                        self.on_error(f"Wake word '{self.wake_word}' tidak terdeteksi.")
                    return

        if self.on_captured:
            self.on_captured(
                VoiceCaptureResult(wav_bytes=wav_bytes, transcript=transcript, duration_sec=duration)
            )
