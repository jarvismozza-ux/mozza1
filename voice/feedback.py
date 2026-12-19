"""Umpan balik visual (status & warna) serta TTS ringan non-blocking untuk mozza1."""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from enum import Enum

try:
    import pyttsx3  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    pyttsx3 = None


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


class TtsSpeaker:
    """Pemutar TTS ringan di background thread agar tidak memblokir GUI."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        if self.enabled and pyttsx3 is not None:
            self._worker = threading.Thread(target=self._run_loop, daemon=True)
            self._worker.start()

    def _run_loop(self) -> None:
        engine = None
        try:
            engine = pyttsx3.init()
            engine.setProperty("rate", 175)
        except Exception:
            engine = None

        while True:
            text = self._queue.get()
            if text is None:
                break
            if engine is not None and self.enabled:
                try:
                    engine.say(text)
                    engine.runAndWait()
                except Exception:
                    pass

    def speak(self, text: str) -> None:
        """Menambahkan teks ringkas ke antrean TTS."""
        if not self.enabled or not text.strip():
            return
        if self._worker is not None:
            clean = text.strip()[:260]
            self._queue.put(clean)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled

    def stop(self) -> None:
        if self._worker is not None:
            self._queue.put(None)
