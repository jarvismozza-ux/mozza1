"""Penangkap audio mikrofon, VAD (silence timeout 1.5s), global hotkey, wake word opsional, dan STT."""

from __future__ import annotations

import io
import subprocess
import sys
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

try:
    import speech_recognition as sr  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    sr = None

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


def matches_wake_word(text: str, wake_word: str = "mozza") -> bool:
    """Memeriksa apakah teks mengandung kata pemicu (misal 'mozza', 'halo mozza', 'mosa')."""
    clean_text = text.strip().lower()
    clean_wake = wake_word.strip().lower()
    if not clean_text or not clean_wake:
        return False
    aliases = {clean_wake, f"halo {clean_wake}", f"hei {clean_wake}", f"hey {clean_wake}", f"ok {clean_wake}"}
    if clean_wake == "mozza":
        aliases.update({"mosa", "moza", "mozza1"})
    return any(alias in clean_text for alias in aliases)


def transcribe_wav_bytes(
    wav_bytes: bytes,
    *,
    stt_mode: str = "auto",
    gemini_client: object | None = None,
    gemini_model: str = "gemini-3.5-flash-lite",
    whisper_transcriber: Callable[[bytes], str | None] | None = None,
) -> tuple[str | None, str | None]:
    """Mengubah audio WAV menjadi teks Bahasa Indonesia (whisper / SpeechRecognition / Gemini fallback)."""
    if not wav_bytes:
        return (None, "Audio kosong.")

    last_error: str | None = None
    tried_whisper = False

    def _run_whisper() -> str | None:
        nonlocal tried_whisper
        tried_whisper = True
        if whisper_transcriber is not None:
            return whisper_transcriber(wav_bytes)
        if WhisperModel is None:
            return None
        try:
            model = WhisperModel("small", device="cpu", compute_type="int8")
            segments, _ = model.transcribe(io.BytesIO(wav_bytes), language="id")
            text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
            return text or None
        except Exception:
            return None

    # 1) Jika user memilih faster_whisper secara eksplisit, prioritaskan lokal
    if stt_mode == "faster_whisper" and (whisper_transcriber is not None or WhisperModel is not None):
        text = _run_whisper()
        if text:
            return (text, None)

    # 2) SpeechRecognition (Google Web Speech API gratis, cepat untuk id-ID)
    if sr is not None:
        try:
            recognizer = sr.Recognizer()
            with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
                audio_data = recognizer.record(source)
            text = str(recognizer.recognize_google(audio_data, language="id-ID")).strip()
            if text:
                return (text, None)
        except sr.UnknownValueError:
            last_error = "Suara tidak terdengar jelas."
        except Exception as exc:
            last_error = f"STT SpeechRecognition gagal: {exc}"

    # 3) Fallback faster-whisper lokal jika terpasang dan belum dicoba
    if not tried_whisper and (whisper_transcriber is not None or WhisperModel is not None):
        text = _run_whisper()
        if text:
            return (text, None)

    # 4) Fallback transkripsi lewat Gemini bila client tersedia
    if gemini_client is not None:
        try:
            from google.genai import types

            resp = gemini_client.models.generate_content(  # type: ignore[attr-defined]
                model=gemini_model,
                contents=[
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                            types.Part.from_text(
                                text="Transkripsikan ucapan pada audio ini secara tepat dalam Bahasa Indonesia. Jawab hanya teks transkripsinya saja tanpa komentar."
                            ),
                        ],
                    )
                ],
            )
            text = str(getattr(resp, "text", "") or "").strip()
            if text:
                return (text, None)
        except Exception as exc:
            last_error = f"STT Gemini fallback gagal: {exc}"

    return (
        None,
        last_error
        or "Transkripsi suara gagal. Pastikan SpeechRecognition terpasang atau ketik perintah di chat.",
    )


class VoiceListener:
    """Manajer perekaman suara mikrofon dengan VAD silence timeout, global hotkey, & wake word."""

    def __init__(
        self,
        *,
        hotkey: str = "ctrl+space",
        silence_timeout_sec: float = 1.5,
        stt_mode: str = "gemini_audio",
        rms_threshold: float = DEFAULT_RMS_THRESHOLD,
        wake_word: str = "mozza",
        enable_wake_word: bool = False,
        on_hotkey: Callable[[], None] | None = None,
        on_wake_word: Callable[[], None] | None = None,
        on_level: Callable[[float], None] | None = None,
        on_captured: Callable[[VoiceCaptureResult], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self.hotkey = hotkey
        self.silence_timeout_sec = silence_timeout_sec
        self.stt_mode = stt_mode
        self.rms_threshold = rms_threshold
        self.wake_word = wake_word.strip().lower()
        self.enable_wake_word = enable_wake_word
        self.on_hotkey = on_hotkey
        self.on_wake_word = on_wake_word
        self.on_level = on_level
        self.on_captured = on_captured
        self.on_error = on_error

        self.paused = False
        self._recording = False
        self._stop_event = threading.Event()
        self._rec_thread: threading.Thread | None = None
        self._hotkey_listener: object | None = None
        self._whisper_model: object | None = None
        self._wake_stop_event = threading.Event()
        self._wake_thread: threading.Thread | None = None
        self._wake_proc: subprocess.Popen[str] | None = None

    @property
    def is_recording(self) -> bool:
        return self._recording

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        if paused and self._recording:
            self.stop_recording()

    def set_wake_word_enabled(self, enabled: bool) -> None:
        self.enable_wake_word = enabled
        if enabled:
            self.start_wake_word_listener()
        else:
            self.stop_wake_word_listener()

    def start_wake_word_listener(self) -> bool:
        """Menjalankan pendengar kata pemicu (wake word) di latar belakang tanpa memicu Gemini sebelum dipanggil."""
        if not self.enable_wake_word or not self.wake_word or self.on_wake_word is None:
            return False
        if self._wake_thread is not None and self._wake_thread.is_alive():
            return True
        if sys.platform != "win32" and WhisperModel is None:
            return False

        self._wake_stop_event.clear()
        self._wake_thread = threading.Thread(target=self._wake_word_loop, daemon=True)
        self._wake_thread.start()
        return True

    def stop_wake_word_listener(self) -> None:
        self._wake_stop_event.set()
        if self._wake_proc is not None:
            try:
                self._wake_proc.terminate()
            except Exception:
                pass
            self._wake_proc = None

    def _wake_word_loop(self) -> None:
        if sys.platform == "win32":
            self._windows_wake_word_loop()
        elif WhisperModel is not None and sd is not None:
            self._whisper_wake_word_loop()

    def _windows_wake_word_loop(self) -> None:
        safe_word = self.wake_word.replace('"', "").replace("'", "")
        phrases = f'"{safe_word}", "halo {safe_word}", "hei {safe_word}", "hey {safe_word}", "ok {safe_word}"'
        ps_script = f"""
Add-Type -AssemblyName System.Speech
$rec = New-Object System.Speech.Recognition.SpeechRecognitionEngine
$rec.SetInputToDefaultAudioDevice()
$choices = New-Object System.Speech.Recognition.Choices(@({phrases}))
$gb = New-Object System.Speech.Recognition.GrammarBuilder($choices)
$grammar = New-Object System.Speech.Recognition.Grammar($gb)
$rec.LoadGrammar($grammar)
while ($true) {{
  $res = $rec.Recognize()
  if ($res -and $res.Confidence -ge 0.45) {{
    Write-Output "WAKE:$($res.Text)"
    [Console]::Out.Flush()
  }}
}}
"""
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self._wake_proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                creationflags=creation_flags,
            )
            assert self._wake_proc.stdout is not None
            for line in self._wake_proc.stdout:
                if self._wake_stop_event.is_set():
                    break
                if line.strip().startswith("WAKE:") and not self.paused and not self._recording:
                    if self.on_wake_word is not None:
                        self.on_wake_word()
                    time.sleep(2.0)
        except Exception:
            pass
        finally:
            self.stop_wake_word_listener()

    def _whisper_wake_word_loop(self) -> None:
        while not self._wake_stop_event.is_set():
            if self.paused or self._recording:
                time.sleep(0.3)
                continue
            try:
                frames = int(SAMPLE_RATE * 2.0)
                rec = sd.rec(frames, samplerate=SAMPLE_RATE, channels=CHANNELS, dtype="int16")
                sd.wait()
                if self._wake_stop_event.is_set() or self.paused or self._recording:
                    continue
                if compute_rms(rec) < self.rms_threshold:
                    continue
                wav_bytes = pcm16_to_wav_bytes(rec, SAMPLE_RATE)
                transcript = self.transcribe_locally(wav_bytes)
                if transcript and matches_wake_word(transcript, self.wake_word):
                    if self.on_wake_word is not None:
                        self.on_wake_word()
                    time.sleep(2.0)
            except Exception:
                time.sleep(1.0)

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
