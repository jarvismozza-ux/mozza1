"""Widget melayang always-on-top PyQt6 untuk input suara & kontrol PC langsung untuk mozza1."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from config.settings import MozzaSettings, save_widget_position
from ui.worker_bridge import WorkerBridge
from voice.feedback import STATE_VISUALS, TtsSpeaker, WidgetState
from voice.listener import VoiceCaptureResult, VoiceListener


def _create_orb_icon(color_hex: str = "#38bdf8") -> QIcon:
    """Membuat ikon tray dan tombol lingkaran secara programatik tanpa aset gambar eksternal."""
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#0f172a"))
    painter.setPen(QPen(QColor(color_hex), 4))
    painter.drawEllipse(6, 6, 52, 52)
    painter.setBrush(QColor(color_hex))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawEllipse(22, 22, 20, 20)
    painter.end()
    return QIcon(pix)


class MainStatusDialog(QDialog):
    """Jendela utama ringan untuk melihat daftar tool dan log aktivitas terbaru."""

    def __init__(self, bridge: WorkerBridge, log_path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.bridge = bridge
        self.log_path = log_path
        self.setWindowTitle("mozza1 — Pusat Kontrol & Log")
        self.resize(540, 420)
        self.setStyleSheet(
            "QDialog { background-color: #0b101b; color: #e2e8f0; }"
            "QTextEdit { background-color: #111827; color: #cbd5e1; border: 1px solid #1f2937; border-radius: 8px; padding: 8px; }"
            "QPushButton { background-color: #0ea5e9; color: #082f49; font-weight: 600; border-radius: 6px; padding: 6px 12px; }"
        )
        layout = QVBoxLayout(self)
        header = QLabel(
            f"<b>mozza1</b> • Model: {bridge.agent.model} • "
            f"Mode: {'DRY-RUN' if bridge.agent.registry.config.dry_run else 'LIVE'}"
        )
        layout.addWidget(header)

        tools_box = QTextEdit()
        tools_box.setReadOnly(True)
        tools_box.setMaximumHeight(140)
        lines = [
            f"• {t['name']} {'[SENSITIF]' if t['sensitive'] else '[AMAN]'} — {t['description']}"
            for t in bridge.agent.registry.list_tools_summary()
        ]
        tools_box.setPlainText("\n".join(lines))
        layout.addWidget(QLabel("Tool Tersedia:"))
        layout.addWidget(tools_box)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        layout.addWidget(QLabel("Log Terbaru (logs/automation.log):"))
        layout.addWidget(self.log_box)

        btn_row = QHBoxLayout()
        refresh_btn = QPushButton("Muat Ulang Log")
        refresh_btn.clicked.connect(self.refresh_logs)
        btn_row.addStretch()
        btn_row.addWidget(refresh_btn)
        layout.addLayout(btn_row)
        self.refresh_logs()

    def refresh_logs(self) -> None:
        if self.log_path.exists():
            lines = self.log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-40:]
            self.log_box.setPlainText("\n".join(lines))
        else:
            self.log_box.setPlainText("(Belum ada log aktivitas)")


class FloatingVoiceWidget(QWidget):
    """Widget melayang frameless, transparan, always-on-top untuk perintah suara langsung."""

    _hotkey_signal = pyqtSignal()
    _audio_level_signal = pyqtSignal(float)
    _audio_captured_signal = pyqtSignal(object)
    _audio_error_signal = pyqtSignal(str)

    IDLE_SIZE = QSize(56, 56)
    ACTIVE_SIZE = QSize(340, 74)
    CONFIRM_SIZE = QSize(370, 128)

    def __init__(
        self,
        settings: MozzaSettings,
        bridge: WorkerBridge,
        *,
        log_path: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.bridge = bridge
        self.log_path = log_path or (Path(__file__).resolve().parent.parent / "logs" / "automation.log")
        self.tts = TtsSpeaker(enabled=settings.enable_tts_feedback)

        self._state = WidgetState.IDLE
        self._toast_text = STATE_VISUALS[WidgetState.IDLE].label
        self._audio_level = 0.0
        self._pulse_phase = 0
        self._drag_origin: QPoint | None = None
        self._drag_moved = False
        self._main_dialog: MainStatusDialog | None = None

        self.listener = VoiceListener(
            hotkey=settings.voice_hotkey,
            silence_timeout_sec=settings.voice_silence_timeout_sec,
            stt_mode=settings.voice_stt_mode,
            wake_word=settings.wake_word,
            on_hotkey=lambda: self._hotkey_signal.emit(),
            on_level=lambda lvl: self._audio_level_signal.emit(lvl),
            on_captured=lambda res: self._audio_captured_signal.emit(res),
            on_error=lambda err: self._audio_error_signal.emit(err),
        )

        self._setup_window_flags()
        self._setup_ui()
        self._setup_tray()
        self._connect_signals()

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(90)
        self._anim_timer.timeout.connect(self._on_anim_tick)

        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(self._return_to_idle)

        pos_x, pos_y = settings.widget_last_pos
        screen = QApplication.primaryScreen()
        if screen is not None:
            geom = screen.availableGeometry()
            pos_x = max(geom.left() + 8, min(pos_x, geom.right() - self.IDLE_SIZE.width() - 8))
            pos_y = max(geom.top() + 8, min(pos_y, geom.bottom() - self.IDLE_SIZE.height() - 8))
        self.move(pos_x, pos_y)
        self.set_visual_state(WidgetState.IDLE)
        self.listener.start_hotkey_listener()

    def _setup_window_flags(self) -> None:
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        if self.settings.widget_always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        self.setWindowTitle("mozza1")

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(10)

        self.orb_label = QLabel("M")
        self.orb_label.setFixedSize(36, 36)
        self.orb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(self.orb_label)

        self.toast_label = QLabel("")
        self.toast_label.setWordWrap(True)
        self.toast_label.setStyleSheet("color: #f8fafc; font-size: 12px; font-weight: 600;")
        self.toast_label.hide()
        top_row.addWidget(self.toast_label, 1)
        root.addLayout(top_row)

        # Mini dialog konfirmasi (oranye) untuk aksi sensitif
        self.confirm_row = QHBoxLayout()
        self.confirm_row.setContentsMargins(46, 0, 0, 0)
        self.confirm_row.setSpacing(8)

        self.btn_approve = QPushButton("Setujui")
        self.btn_approve.setStyleSheet(
            "QPushButton { background-color: #22c55e; color: #052e16; border: none; "
            "border-radius: 6px; padding: 4px 12px; font-size: 11px; font-weight: 700; }"
        )
        self.btn_approve.clicked.connect(lambda: self._handle_confirmation(True))

        self.btn_cancel = QPushButton("Batal")
        self.btn_cancel.setStyleSheet(
            "QPushButton { background-color: #ef4444; color: #ffffff; border: none; "
            "border-radius: 6px; padding: 4px 12px; font-size: 11px; font-weight: 700; }"
        )
        self.btn_cancel.clicked.connect(lambda: self._handle_confirmation(False))

        self.confirm_row.addWidget(self.btn_approve)
        self.confirm_row.addWidget(self.btn_cancel)
        self.confirm_row.addStretch()
        self.btn_approve.hide()
        self.btn_cancel.hide()
        root.addLayout(self.confirm_row)

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_create_orb_icon(), self)
        self.tray.setToolTip("mozza1 — Asisten Suara Gemini")
        self.tray.setContextMenu(self._build_context_menu())
        self.tray.activated.connect(self._on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _build_context_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.setStyleSheet(
            "QMenu { background-color: #0f172a; color: #e2e8f0; border: 1px solid #334155; padding: 4px; }"
            "QMenu::item:selected { background-color: #0284c7; }"
        )

        self.pause_action = QAction("Pause Listener", self)
        self.pause_action.setCheckable(True)
        self.pause_action.setChecked(self.listener.paused)
        self.pause_action.triggered.connect(self._toggle_pause_listener)
        menu.addAction(self.pause_action)

        type_cmd_action = QAction("Ketik Perintah Cepat...", self)
        type_cmd_action.triggered.connect(self._prompt_text_command)
        menu.addAction(type_cmd_action)

        open_main_action = QAction("Buka Aplikasi Utama", self)
        open_main_action.triggered.connect(self._open_main_window)
        menu.addAction(open_main_action)

        settings_menu = menu.addMenu("Pengaturan")
        self.aot_action = QAction("Always on Top", self)
        self.aot_action.setCheckable(True)
        self.aot_action.setChecked(self.settings.widget_always_on_top)
        self.aot_action.triggered.connect(self._toggle_always_on_top)
        settings_menu.addAction(self.aot_action)

        self.tts_action = QAction("Suara TTS", self)
        self.tts_action.setCheckable(True)
        self.tts_action.setChecked(self.settings.enable_tts_feedback)
        self.tts_action.triggered.connect(self._toggle_tts)
        settings_menu.addAction(self.tts_action)

        menu.addSeparator()
        quit_action = QAction("Keluar", self)
        quit_action.triggered.connect(self._quit_app)
        menu.addAction(quit_action)
        return menu

    def _connect_signals(self) -> None:
        self._hotkey_signal.connect(self.toggle_voice_capture)
        self._audio_level_signal.connect(self._on_audio_level)
        self._audio_captured_signal.connect(self._on_audio_captured)
        self._audio_error_signal.connect(self._on_audio_error)

        self.bridge.status_changed.connect(self._on_bridge_status)
        self.bridge.confirmation_requested.connect(self._on_confirmation_requested)
        self.bridge.turn_completed.connect(self._on_turn_completed)
        self.bridge.turn_failed.connect(self._on_turn_failed)

    def set_visual_state(self, state: WidgetState, message: str | None = None) -> None:
        """Mengubah tampilan warna, ukuran (56x56 idle -> bar aktif), dan toast widget."""
        self._state = state
        spec = STATE_VISUALS[state]
        self._toast_text = message or spec.label

        if state == WidgetState.IDLE:
            self.setFixedSize(self.IDLE_SIZE)
            self.toast_label.hide()
            self.btn_approve.hide()
            self.btn_cancel.hide()
            self._anim_timer.stop()
        elif state == WidgetState.CONFIRMING:
            self.setFixedSize(self.CONFIRM_SIZE)
            self.toast_label.setText(self._toast_text)
            self.toast_label.show()
            self.btn_approve.show()
            self.btn_cancel.show()
            self._anim_timer.stop()
        else:
            self.setFixedSize(self.ACTIVE_SIZE)
            self.toast_label.setText(self._toast_text)
            self.toast_label.show()
            self.btn_approve.hide()
            self.btn_cancel.hide()
            if state in {WidgetState.LISTENING, WidgetState.THINKING}:
                self._anim_timer.start()
            else:
                self._anim_timer.stop()

        self.orb_label.setStyleSheet(
            f"background-color: {spec.primary_color}; color: #ffffff; "
            f"border: 2px solid {spec.border_color}; border-radius: 18px; "
            "font-weight: 800; font-size: 14px;"
        )
        self._apply_window_mask()
        self.update()

    def _apply_window_mask(self) -> None:
        if self._state == WidgetState.IDLE:
            self.setMask(QRegion(self.rect(), QRegion.RegionType.Ellipse))
        else:
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()), 18.0, 18.0)
            self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def paintEvent(self, event: Any) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        spec = STATE_VISUALS[self._state]
        bg = QColor("#0b101b")
        painter.setBrush(bg)
        painter.setPen(QPen(QColor(spec.border_color), 2))
        radius = 28 if self._state == WidgetState.IDLE else 18
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), radius, radius)

        # Waveform mini saat Listening
        if self._state == WidgetState.LISTENING:
            bar_x = self.width() - 48
            mid_y = self.height() // 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#38bdf8"))
            for i in range(4):
                amp = 6 + int((self._audio_level * 22 + (self._pulse_phase + i * 3) % 8))
                amp = min(28, max(6, amp))
                painter.drawRoundedRect(bar_x + i * 9, mid_y - amp // 2, 5, amp, 2, 2)

    def _on_anim_tick(self) -> None:
        self._pulse_phase = (self._pulse_phase + 1) % 12
        if self._state == WidgetState.THINKING:
            dots = "." * ((self._pulse_phase % 3) + 1)
            self.orb_label.setText(dots)
        elif self._state == WidgetState.LISTENING:
            self.orb_label.setText("●" if self._pulse_phase % 2 == 0 else "○")
        else:
            self.orb_label.setText("M")
        self.update()

    def _return_to_idle(self) -> None:
        if not self.listener.is_recording and not self.bridge.is_busy:
            self.orb_label.setText("M")
            self.set_visual_state(WidgetState.IDLE)

    def toggle_voice_capture(self) -> None:
        self._reset_timer.stop()
        if self.bridge.is_busy:
            return
        if self.listener.paused:
            self.set_visual_state(WidgetState.EXECUTING, "Listener sedang di-pause.")
            self._reset_timer.start(2000)
            return
        if self.listener.is_recording:
            self.listener.stop_recording()
            self.set_visual_state(WidgetState.THINKING, "Memproses suara...")
        else:
            started = self.listener.start_recording()
            if started:
                self.set_visual_state(WidgetState.LISTENING, "Mendengarkan... (bicara sekarang)")

    def _on_audio_level(self, level: float) -> None:
        self._audio_level = level

    def _on_audio_captured(self, result: VoiceCaptureResult) -> None:
        if result.transcript:
            self.set_visual_state(WidgetState.THINKING, f"\"{result.transcript[:45]}\"")
            self.bridge.submit_text(result.transcript)
        else:
            self.set_visual_state(WidgetState.THINKING, "Mengirim suara ke Gemini...")
            self.bridge.submit_audio(result.wav_bytes)

    def _on_audio_error(self, msg: str) -> None:
        self.set_visual_state(WidgetState.EXECUTING, msg[:80])
        self._reset_timer.start(3000)

    def _on_bridge_status(self, state_str: str, toast: str) -> None:
        try:
            st = WidgetState(state_str)
        except ValueError:
            st = WidgetState.THINKING
        self.set_visual_state(st, toast)

    def _on_confirmation_requested(self, title: str, details: dict[str, Any]) -> None:
        summary = details.get("folder") or details.get("script_path") or details.get("action") or ""
        msg = f"{title}" + (f" ({summary})" if summary else "")
        self.set_visual_state(WidgetState.CONFIRMING, msg[:95])

    def _handle_confirmation(self, approved: bool) -> None:
        self.set_visual_state(
            WidgetState.EXECUTING if approved else WidgetState.IDLE,
            "Disetujui, menjalankan..." if approved else None,
        )
        self.bridge.resolve_confirmation(approved)

    def _on_turn_completed(self, reply: str, calls: list[Any]) -> None:
        del calls
        self.orb_label.setText("M")
        self.set_visual_state(WidgetState.EXECUTING, reply[:110])
        self.tts.speak(reply)
        self._reset_timer.start(4500)

    def _on_turn_failed(self, err: str) -> None:
        self.orb_label.setText("!")
        self.set_visual_state(WidgetState.EXECUTING, f"Error: {err[:90]}")
        self._reset_timer.start(4500)

    def _toggle_pause_listener(self, checked: bool) -> None:
        self.listener.set_paused(checked)
        self.set_visual_state(
            WidgetState.IDLE if not checked else WidgetState.EXECUTING,
            "Listener di-pause" if checked else None,
        )
        if checked:
            self._reset_timer.start(1800)

    def _prompt_text_command(self) -> None:
        text, ok = QInputDialog.getText(
            self,
            "mozza1 — Perintah Cepat",
            "Ketik perintah untuk Gemini:",
        )
        if ok and text.strip():
            self._reset_timer.stop()
            self.set_visual_state(WidgetState.THINKING, "Memproses perintah...")
            self.bridge.submit_text(text.strip())

    def _open_main_window(self) -> None:
        if self._main_dialog is None:
            self._main_dialog = MainStatusDialog(self.bridge, self.log_path, self)
        self._main_dialog.refresh_logs()
        self._main_dialog.show()
        self._main_dialog.raise_()

    def _toggle_always_on_top(self, checked: bool) -> None:
        self.settings.widget_always_on_top = checked
        self._setup_window_flags()
        self.show()

    def _toggle_tts(self, checked: bool) -> None:
        self.settings.enable_tts_feedback = checked
        self.tts.set_enabled(checked)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.isVisible():
                self.hide()
            else:
                self.show()
                self.raise_()

    def _quit_app(self) -> None:
        self.listener.stop_hotkey_listener()
        self.tts.stop()
        QApplication.quit()

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_moved = False
        elif event.button() == Qt.MouseButton.RightButton:
            self._build_context_menu().exec(event.globalPosition().toPoint())

    def mouseMoveEvent(self, event: Any) -> None:
        if self._drag_origin is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            new_pos = event.globalPosition().toPoint() - self._drag_origin
            if (new_pos - self.pos()).manhattanLength() > 4:
                self._drag_moved = True
            self.move(new_pos)

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            if self._drag_moved:
                pos = self.pos()
                save_widget_position(pos.x(), pos.y())
                self.settings.widget_last_pos = (pos.x(), pos.y())
            else:
                self.toggle_voice_capture()
            self._drag_origin = None
            self._drag_moved = False
