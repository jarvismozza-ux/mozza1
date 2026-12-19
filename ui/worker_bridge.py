"""Jembatan QThread non-blocking antara UI PyQt6 dan MozzaAgent (Gemini + Tools)."""

from __future__ import annotations

import threading
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from core.agent import AgentTurnResult, MozzaAgent


class _AgentWorkerThread(QThread):
    """Thread pekerja latar belakang agar pemanggilan Gemini API & tool tidak membekukan GUI."""

    status_changed = pyqtSignal(str, str)
    confirmation_requested = pyqtSignal(str, dict)
    turn_completed = pyqtSignal(str, list)
    turn_failed = pyqtSignal(str)

    def __init__(
        self,
        agent: MozzaAgent,
        *,
        text_prompt: str | None = None,
        audio_bytes: bytes | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.agent = agent
        self.text_prompt = text_prompt
        self.audio_bytes = audio_bytes
        self._confirm_event = threading.Event()
        self._confirm_result = False

    def resolve_confirmation(self, approved: bool) -> None:
        """Dipanggil dari UI thread saat pengguna menekan Setujui atau Batal."""
        self._confirm_result = bool(approved)
        self._confirm_event.set()

    def _confirm_gate(self, title: str, details: dict[str, Any]) -> bool:
        self._confirm_event.clear()
        self._confirm_result = False
        self.status_changed.emit("confirming", title)
        self.confirmation_requested.emit(title, details)
        # Tunggu respons pengguna dari dialog mini widget (maks 120 detik)
        answered = self._confirm_event.wait(timeout=120.0)
        return self._confirm_result if answered else False

    def _on_status(self, state: str, toast: str) -> None:
        self.status_changed.emit(state, toast)

    def run(self) -> None:
        try:
            result: AgentTurnResult
            if self.audio_bytes is not None:
                result = self.agent.run_audio_turn(
                    self.audio_bytes,
                    confirm_fn=self._confirm_gate,
                    on_status=self._on_status,
                )
            elif self.text_prompt is not None:
                result = self.agent.run_turn(
                    self.text_prompt,
                    confirm_fn=self._confirm_gate,
                    on_status=self._on_status,
                )
            else:
                self.turn_failed.emit("Tidak ada input suara atau teks.")
                return

            calls_summary = [
                {"name": c.name, "args": c.args, "status": c.result.get("status")}
                for c in result.tool_calls
            ]
            self.turn_completed.emit(result.reply, calls_summary)
        except Exception as exc:
            self.turn_failed.emit(str(exc))


class WorkerBridge(QObject):
    """Koordinator non-blocking untuk mengirim tugas suara/teks ke MozzaAgent."""

    status_changed = pyqtSignal(str, str)
    confirmation_requested = pyqtSignal(str, dict)
    turn_completed = pyqtSignal(str, list)
    turn_failed = pyqtSignal(str)

    def __init__(self, agent: MozzaAgent, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.agent = agent
        self._active_worker: _AgentWorkerThread | None = None

    @property
    def is_busy(self) -> bool:
        return self._active_worker is not None and self._active_worker.isRunning()

    def submit_text(self, text: str) -> bool:
        if self.is_busy:
            return False
        worker = _AgentWorkerThread(self.agent, text_prompt=text, parent=self)
        self._wire_and_start(worker)
        return True

    def submit_audio(self, wav_bytes: bytes) -> bool:
        if self.is_busy:
            return False
        worker = _AgentWorkerThread(self.agent, audio_bytes=wav_bytes, parent=self)
        self._wire_and_start(worker)
        return True

    def resolve_confirmation(self, approved: bool) -> None:
        if self._active_worker is not None:
            self._active_worker.resolve_confirmation(approved)

    def _wire_and_start(self, worker: _AgentWorkerThread) -> None:
        self._active_worker = worker
        worker.status_changed.connect(self.status_changed.emit)
        worker.confirmation_requested.connect(self.confirmation_requested.emit)
        worker.turn_completed.connect(self._on_done)
        worker.turn_failed.connect(self._on_fail)
        worker.start()

    def _on_done(self, reply: str, calls: list[Any]) -> None:
        self.turn_completed.emit(reply, calls)

    def _on_fail(self, message: str) -> None:
        self.turn_failed.emit(message)
