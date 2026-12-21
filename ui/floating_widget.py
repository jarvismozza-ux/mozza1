"""Widget melayang always-on-top PyQt6 dengan panel chat & pemicu suara untuk mozza1."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QRegion
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from config.settings import MozzaSettings, save_env_value, save_widget_position
from ui.worker_bridge import WorkerBridge
from voice.feedback import STATE_VISUALS, TtsSpeaker, WidgetState
from voice.listener import VoiceCaptureResult, VoiceListener


def _create_orb_icon(color_hex: str = "#38bdf8") -> QIcon:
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
    """Jendela info tool & log aktivitas terbaru (logs/automation.log)."""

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
    """Widget melayang always-on-top: klik untuk buka Chat & Mic, atau panggil 'Mozza' / Ctrl+Space."""

    _hotkey_signal = pyqtSignal()
    _wake_signal = pyqtSignal()
    _audio_level_signal = pyqtSignal(float)
    _audio_captured_signal = pyqtSignal(object)
    _audio_error_signal = pyqtSignal(str)

    IDLE_SIZE = QSize(56, 56)
    ACTIVE_SIZE = QSize(340, 74)
    CONFIRM_SIZE = QSize(370, 128)
    CHAT_SIZE = QSize(368, 450)
    BRAIN_PRESETS: tuple[tuple[str, str, str, str], ...] = (
        ("Gemini Cepat", "Gemini Cepat (3.5 Lite)", "gemini", "gemini-3.5-flash-lite"),
        ("Gemini 3.8", "Gemini Pintar (3.8 Flash)", "gemini", "gemini-3.8-flash"),
        ("Qwen 7B", "Qwen 7B Lokal (Ollama)", "ollama", "qwen2.5:7b"),
        ("Qwen 3B", "Qwen 3B Lokal (Ollama)", "ollama", "qwen2.5:3b"),
    )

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
        self._chat_open = False
        self._chat_entries: list[tuple[str, str]] = []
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
            enable_wake_word=settings.enable_wake_word,
            on_hotkey=lambda: self._hotkey_signal.emit(),
            on_wake_word=lambda: self._wake_signal.emit(),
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
        self.listener.start_wake_word_listener()

        self._append_chat(
            "mozza1",
            f"Siap Bos! Ketik di bawah, klik Mic, tekan {settings.voice_hotkey}, "
            f"atau panggil \"{settings.wake_word}\" untuk mulai.",
        )

    @property
    def is_chat_open(self) -> bool:
        return self._chat_open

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
        root.setSpacing(8)

        # Header / Orb row
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.orb_label = QLabel("M")
        self.orb_label.setFixedSize(36, 36)
        self.orb_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_row.addWidget(self.orb_label)

        self.toast_label = QLabel("")
        self.toast_label.setWordWrap(True)
        self.toast_label.setStyleSheet("color: #f8fafc; font-size: 12px; font-weight: 600;")
        self.toast_label.hide()
        top_row.addWidget(self.toast_label, 1)

        self.brain_combo = QComboBox()
        self.brain_combo.setToolTip("Pilih Otak AI (Gemini Cloud atau Qwen Lokal via Ollama)")
        for short_label, _long_label, provider, model_name in self._brain_presets_with_custom():
            self.brain_combo.addItem(short_label, (provider, model_name))
        self.brain_combo.setStyleSheet(
            "QComboBox { background-color: #1e293b; color: #e2e8f0; border: 1px solid #334155; "
            "border-radius: 6px; padding: 2px 6px; font-size: 10px; font-weight: 600; }"
            "QComboBox::drop-down { border: none; width: 14px; }"
            "QComboBox QAbstractItemView { background-color: #0f172a; color: #e2e8f0; "
            "selection-background-color: #0369a1; border: 1px solid #334155; }"
        )
        self._sync_brain_combo_selection()
        self.brain_combo.currentIndexChanged.connect(self._on_brain_combo_changed)
        self.brain_combo.hide()
        top_row.addWidget(self.brain_combo)

        self.btn_wake_toggle = QPushButton(f"Panggil: {self.settings.wake_word}")
        self.btn_wake_toggle.setCheckable(True)
        self.btn_wake_toggle.setChecked(self.settings.enable_wake_word)
        self.btn_wake_toggle.setToolTip("Aktifkan/matikan pemicu suara tanpa sentuh")
        self.btn_wake_toggle.setStyleSheet(
            "QPushButton { background-color: #1e293b; color: #94a3b8; border: 1px solid #334155; "
            "border-radius: 6px; padding: 3px 7px; font-size: 10px; font-weight: 600; }"
            "QPushButton:checked { background-color: #0369a1; color: #e0f2fe; border-color: #38bdf8; }"
        )
        self.btn_wake_toggle.toggled.connect(self._toggle_wake_word)
        self.btn_wake_toggle.hide()
        top_row.addWidget(self.btn_wake_toggle)

        self.btn_collapse = QPushButton("—")
        self.btn_collapse.setFixedSize(24, 24)
        self.btn_collapse.setToolTip("Perkecil ke ikon melayang")
        self.btn_collapse.setStyleSheet(
            "QPushButton { background-color: #1e293b; color: #cbd5e1; border: 1px solid #334155; "
            "border-radius: 6px; font-weight: 700; }"
            "QPushButton:hover { background-color: #334155; }"
        )
        self.btn_collapse.clicked.connect(lambda: self.set_chat_open(False))
        self.btn_collapse.hide()
        top_row.addWidget(self.btn_collapse)

        root.addLayout(top_row)

        # Area riwayat chat
        self.chat_view = QTextBrowser()
        self.chat_view.setOpenExternalLinks(True)
        self.chat_view.setStyleSheet(
            "QTextBrowser { background-color: #0f172a; color: #e2e8f0; border: 1px solid #1e293b; "
            "border-radius: 10px; padding: 8px; font-size: 12px; }"
        )
        self.chat_view.hide()
        root.addWidget(self.chat_view, 1)

        # Mini dialog konfirmasi (oranye) untuk aksi sensitif
        self.confirm_row = QHBoxLayout()
        self.confirm_row.setContentsMargins(0, 0, 0, 0)
        self.confirm_row.setSpacing(8)

        self.btn_approve = QPushButton("Setujui")
        self.btn_approve.setStyleSheet(
            "QPushButton { background-color: #22c55e; color: #052e16; border: none; "
            "border-radius: 6px; padding: 5px 12px; font-size: 11px; font-weight: 700; }"
        )
        self.btn_approve.clicked.connect(lambda: self._handle_confirmation(True))

        self.btn_cancel = QPushButton("Batal")
        self.btn_cancel.setStyleSheet(
            "QPushButton { background-color: #ef4444; color: #ffffff; border: none; "
            "border-radius: 6px; padding: 5px 12px; font-size: 11px; font-weight: 700; }"
        )
        self.btn_cancel.clicked.connect(lambda: self._handle_confirmation(False))

        self.confirm_row.addWidget(self.btn_approve)
        self.confirm_row.addWidget(self.btn_cancel)
        self.confirm_row.addStretch()
        self.btn_approve.hide()
        self.btn_cancel.hide()
        root.addLayout(self.confirm_row)

        # Bar input teks + tombol Mic + Kirim (saat mode Chat terbuka)
        self.input_row = QHBoxLayout()
        self.input_row.setContentsMargins(0, 0, 0, 0)
        self.input_row.setSpacing(6)

        self.btn_mic = QPushButton("Mic")
        self.btn_mic.setFixedHeight(32)
        self.btn_mic.setToolTip(f"Rekam suara ({self.settings.voice_hotkey})")
        self.btn_mic.setStyleSheet(
            "QPushButton { background-color: #1e293b; color: #e2e8f0; border: 1px solid #334155; "
            "border-radius: 8px; padding: 0 10px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { border-color: #38bdf8; }"
        )
        self.btn_mic.clicked.connect(self.toggle_voice_capture)

        self.chat_input = QLineEdit()
        self.chat_input.setFixedHeight(32)
        self.chat_input.setPlaceholderText("Ketik perintah untuk mozza1...")
        self.chat_input.setStyleSheet(
            "QLineEdit { background-color: #0f172a; color: #f8fafc; border: 1px solid #334155; "
            "border-radius: 8px; padding: 0 10px; font-size: 12px; }"
            "QLineEdit:focus { border-color: #38bdf8; }"
        )
        self.chat_input.returnPressed.connect(self._send_text_from_input)

        self.btn_send = QPushButton("Kirim")
        self.btn_send.setFixedHeight(32)
        self.btn_send.setStyleSheet(
            "QPushButton { background-color: #0ea5e9; color: #082f49; border: none; "
            "border-radius: 8px; padding: 0 12px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background-color: #38bdf8; }"
        )
        self.btn_send.clicked.connect(self._send_text_from_input)

        self.input_row.addWidget(self.btn_mic)
        self.input_row.addWidget(self.chat_input, 1)
        self.input_row.addWidget(self.btn_send)
        self.btn_mic.hide()
        self.chat_input.hide()
        self.btn_send.hide()
        root.addLayout(self.input_row)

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

        toggle_chat_action = QAction("Tutup Chat" if self._chat_open else "Buka Chat & Test", self)
        toggle_chat_action.triggered.connect(lambda: self.set_chat_open(not self._chat_open))
        menu.addAction(toggle_chat_action)

        voice_action = QAction(f"Rekam Suara ({self.settings.voice_hotkey})", self)
        voice_action.triggered.connect(self.toggle_voice_capture)
        menu.addAction(voice_action)

        self.wake_action = QAction(f"Pemicu Suara ('{self.settings.wake_word}')", self)
        self.wake_action.setCheckable(True)
        self.wake_action.setChecked(self.listener.enable_wake_word)
        self.wake_action.triggered.connect(self._toggle_wake_word)
        menu.addAction(self.wake_action)

        self.pause_action = QAction("Pause Listener", self)
        self.pause_action.setCheckable(True)
        self.pause_action.setChecked(self.listener.paused)
        self.pause_action.triggered.connect(self._toggle_pause_listener)
        menu.addAction(self.pause_action)

        open_main_action = QAction("Buka Log & Tool", self)
        open_main_action.triggered.connect(self._open_main_window)
        menu.addAction(open_main_action)

        brain_menu = menu.addMenu("Otak AI")
        self._brain_actions: list[tuple[QAction, str, str]] = []
        for _short_label, long_label, provider, model_name in self._brain_presets_with_custom():
            act = QAction(long_label, self)
            act.setCheckable(True)
            act.triggered.connect(
                lambda _checked=False, p=provider, m=model_name: self._switch_brain(p, m)
            )
            brain_menu.addAction(act)
            self._brain_actions.append((act, provider, model_name))
        self._sync_brain_menu_checks()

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
        self._wake_signal.connect(self._on_wake_word_triggered)
        self._audio_level_signal.connect(self._on_audio_level)
        self._audio_captured_signal.connect(self._on_audio_captured)
        self._audio_error_signal.connect(self._on_audio_error)

        self.bridge.status_changed.connect(self._on_bridge_status)
        self.bridge.confirmation_requested.connect(self._on_confirmation_requested)
        self.bridge.turn_completed.connect(self._on_turn_completed)
        self.bridge.turn_failed.connect(self._on_turn_failed)

    def set_chat_open(self, open_flag: bool) -> None:
        """Membuka atau menutup panel chat + input suara langsung dari widget melayang."""
        self._chat_open = open_flag
        if open_flag:
            self._reset_timer.stop()
            self.set_visual_state(self._state, self._toast_text)
            self.chat_input.setFocus()
        else:
            next_state = (
                self._state
                if (self.listener.is_recording or self.bridge.is_busy)
                else WidgetState.IDLE
            )
            self.set_visual_state(next_state, None)

    def _append_chat(self, sender: str, text: str) -> None:
        self._chat_entries.append((sender, text))
        if len(self._chat_entries) > 60:
            self._chat_entries = self._chat_entries[-60:]
        blocks: list[str] = []
        for role, msg in self._chat_entries:
            safe = html.escape(msg).replace("\n", "<br>")
            if role == "user":
                blocks.append(
                    f'<div style="margin:6px 0; text-align:right;">'
                    f'<span style="background:#0284c7; color:#ffffff; padding:6px 10px; '
                    f'border-radius:10px; display:inline-block;">{safe}</span></div>'
                )
            else:
                blocks.append(
                    f'<div style="margin:6px 0; text-align:left;">'
                    f'<span style="background:#1e293b; color:#e2e8f0; padding:6px 10px; '
                    f'border-radius:10px; display:inline-block;"><b>mozza1:</b> {safe}</span></div>'
                )
        self.chat_view.setHtml("".join(blocks))
        sb = self.chat_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def set_visual_state(self, state: WidgetState, message: str | None = None) -> None:
        """Mengubah warna, ukuran (56x56 idle -> bar/chat panel), dan tombol aksi widget."""
        self._state = state
        spec = STATE_VISUALS[state]
        self._toast_text = message or spec.label

        if self._chat_open:
            self.setFixedSize(self.CHAT_SIZE)
            self.toast_label.setText(self._toast_text)
            self.toast_label.show()
            self.brain_combo.show()
            self.btn_wake_toggle.show()
            self.btn_collapse.show()
            self.chat_view.show()
            self.btn_mic.show()
            self.chat_input.show()
            self.btn_send.show()
            if state == WidgetState.CONFIRMING:
                self.btn_approve.show()
                self.btn_cancel.show()
            else:
                self.btn_approve.hide()
                self.btn_cancel.hide()
            if state in {WidgetState.LISTENING, WidgetState.THINKING}:
                self._anim_timer.start()
            else:
                self._anim_timer.stop()
        elif state == WidgetState.IDLE:
            self.setFixedSize(self.IDLE_SIZE)
            self.toast_label.hide()
            self.brain_combo.hide()
            self.btn_wake_toggle.hide()
            self.btn_collapse.hide()
            self.chat_view.hide()
            self.btn_mic.hide()
            self.chat_input.hide()
            self.btn_send.hide()
            self.btn_approve.hide()
            self.btn_cancel.hide()
            self._anim_timer.stop()
        elif state == WidgetState.CONFIRMING:
            self.setFixedSize(self.CONFIRM_SIZE)
            self.toast_label.setText(self._toast_text)
            self.toast_label.show()
            self.brain_combo.hide()
            self.btn_wake_toggle.hide()
            self.btn_collapse.hide()
            self.chat_view.hide()
            self.btn_mic.hide()
            self.chat_input.hide()
            self.btn_send.hide()
            self.btn_approve.show()
            self.btn_cancel.show()
            self._anim_timer.stop()
        else:
            self.setFixedSize(self.ACTIVE_SIZE)
            self.toast_label.setText(self._toast_text)
            self.toast_label.show()
            self.brain_combo.hide()
            self.btn_wake_toggle.hide()
            self.btn_collapse.hide()
            self.chat_view.hide()
            self.btn_mic.hide()
            self.chat_input.hide()
            self.btn_send.hide()
            self.btn_approve.hide()
            self.btn_cancel.hide()
            if state in {WidgetState.LISTENING, WidgetState.THINKING}:
                self._anim_timer.start()
            else:
                self._anim_timer.stop()

        self.btn_mic.setText("Stop" if state == WidgetState.LISTENING else "Mic")
        self.orb_label.setStyleSheet(
            f"background-color: {spec.primary_color}; color: #ffffff; "
            f"border: 2px solid {spec.border_color}; border-radius: 18px; "
            "font-weight: 800; font-size: 14px;"
        )
        self._apply_window_mask()
        self.update()

    def _apply_window_mask(self) -> None:
        if not self._chat_open and self._state == WidgetState.IDLE:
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
        radius = 28 if (not self._chat_open and self._state == WidgetState.IDLE) else 18
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), radius, radius)

        if self._state == WidgetState.LISTENING and not self._chat_open:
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

    def _send_text_from_input(self) -> None:
        text = self.chat_input.text().strip()
        if not text or self.bridge.is_busy:
            return
        self.chat_input.clear()
        self._reset_timer.stop()
        self._append_chat("user", text)
        self.set_visual_state(WidgetState.THINKING, f"{self._active_brain_label()} sedang berpikir...")
        self.bridge.submit_text(text)

    def _on_wake_word_triggered(self) -> None:
        """Dipanggil saat kata pemicu (misal 'Mozza') terdeteksi di latar belakang."""
        if self.bridge.is_busy or self.listener.is_recording or self.listener.paused:
            return
        self._reset_timer.stop()
        started = self.listener.start_recording()
        if started:
            self.set_visual_state(WidgetState.LISTENING, "Ya Bos? Silakan bicara...")

    def toggle_voice_capture(self) -> None:
        self._reset_timer.stop()
        if self.bridge.is_busy:
            return
        if self.listener.paused:
            self.set_visual_state(WidgetState.EXECUTING, "Listener sedang di-pause.")
            if not self._chat_open:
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
            self._append_chat("user", result.transcript)
            self.set_visual_state(WidgetState.THINKING, f"\"{result.transcript[:45]}\"")
            self.bridge.submit_text(result.transcript)
        else:
            self._append_chat("user", f"[Perintah suara {result.duration_sec}s]")
            self.set_visual_state(
                WidgetState.THINKING,
                f"Memproses suara dengan {self._active_brain_label()}...",
            )
            self.bridge.submit_audio(result.wav_bytes)

    def _on_audio_error(self, msg: str) -> None:
        self._append_chat("mozza1", f"Info suara: {msg}")
        self.set_visual_state(WidgetState.EXECUTING, msg[:80])
        if not self._chat_open:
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
        self._append_chat("mozza1", f"Konfirmasi diperlukan: {msg}")
        self.set_visual_state(WidgetState.CONFIRMING, msg[:95])

    def _handle_confirmation(self, approved: bool) -> None:
        self.set_visual_state(
            WidgetState.EXECUTING if approved else WidgetState.IDLE,
            "Disetujui, menjalankan..." if approved else None,
        )
        self.bridge.resolve_confirmation(approved)

    def _on_turn_completed(self, reply: str, calls: list[Any]) -> None:
        tool_note = ""
        if calls:
            names = ", ".join(str(c.get("name", "")) for c in calls if c.get("name"))
            if names:
                tool_note = f"[{names}] "
        self._append_chat("mozza1", f"{tool_note}{reply}")
        self.orb_label.setText("M")
        self.set_visual_state(WidgetState.EXECUTING, reply[:110])
        self.tts.speak(reply)
        if not self._chat_open:
            self._reset_timer.start(4500)

    def _on_turn_failed(self, err: str) -> None:
        self._append_chat("mozza1", f"Error: {err}")
        self.orb_label.setText("!")
        self.set_visual_state(WidgetState.EXECUTING, f"Error: {err[:90]}")
        if not self._chat_open:
            self._reset_timer.start(4500)

    def _toggle_wake_word(self, checked: bool) -> None:
        self.settings.enable_wake_word = checked
        self.listener.set_wake_word_enabled(checked)
        if hasattr(self, "btn_wake_toggle") and self.btn_wake_toggle.isChecked() != checked:
            self.btn_wake_toggle.setChecked(checked)

    def _toggle_pause_listener(self, checked: bool) -> None:
        self.listener.set_paused(checked)
        self.set_visual_state(
            WidgetState.IDLE if not checked else WidgetState.EXECUTING,
            "Listener di-pause" if checked else None,
        )
        if checked and not self._chat_open:
            self._reset_timer.start(1800)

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
        save_env_value("ENABLE_TTS_FEEDBACK", "true" if checked else "false")
        if checked:
            self.tts.speak("Suara mozza1 aktif.")

    def _brain_presets_with_custom(self) -> list[tuple[str, str, str, str]]:
        items = list(self.BRAIN_PRESETS)
        known = {(p, m) for _s, _l, p, m in items}
        custom_gemini = (self.settings.gemini_model or "").strip()
        if custom_gemini and ("gemini", custom_gemini) not in known:
            items.append((custom_gemini[:14], f"{custom_gemini} (Cloud)", "gemini", custom_gemini))
            known.add(("gemini", custom_gemini))
        custom_ollama = (self.settings.ollama_model or "").strip()
        if custom_ollama and ("ollama", custom_ollama) not in known:
            items.append((custom_ollama[:14], f"{custom_ollama} (Lokal)", "ollama", custom_ollama))
        return items

    def _active_brain_label(self) -> str:
        provider = getattr(self.bridge.agent, "brain_provider", self.settings.brain_provider)
        return "Qwen" if provider == "ollama" else "Gemini"

    def _sync_brain_combo_selection(self) -> None:
        if not hasattr(self, "brain_combo"):
            return
        agent = self.bridge.agent
        provider = getattr(agent, "brain_provider", self.settings.brain_provider)
        model = getattr(agent, "model", "")
        target_idx = 0
        fallback_idx: int | None = None
        for idx in range(self.brain_combo.count()):
            p, m = self.brain_combo.itemData(idx)
            if p == provider and m == model:
                target_idx = idx
                fallback_idx = None
                break
            if p == provider and fallback_idx is None:
                fallback_idx = idx
        if fallback_idx is not None:
            target_idx = fallback_idx
        self.brain_combo.blockSignals(True)
        self.brain_combo.setCurrentIndex(target_idx)
        self.brain_combo.blockSignals(False)

    def _sync_brain_menu_checks(self) -> None:
        if not hasattr(self, "_brain_actions"):
            return
        agent = self.bridge.agent
        provider = getattr(agent, "brain_provider", self.settings.brain_provider)
        model = getattr(agent, "model", "")
        has_exact = any(p == provider and m == model for _act, p, m in self._brain_actions)
        matched_fallback = False
        for act, p, m in self._brain_actions:
            if has_exact:
                act.setChecked(p == provider and m == model)
            elif p == provider and not matched_fallback:
                act.setChecked(True)
                matched_fallback = True
            else:
                act.setChecked(False)

    def _on_brain_combo_changed(self, index: int) -> None:
        data = self.brain_combo.itemData(index)
        if not data:
            return
        provider, model = data
        self._switch_brain(provider, model)

    def _switch_brain(self, provider: str, model: str) -> None:
        api_key: str | None = None
        if provider == "gemini":
            existing_key = getattr(self.bridge.agent, "api_key", "") or self.settings.gemini_api_key
            if not existing_key:
                entered, ok = QInputDialog.getText(
                    self,
                    "GEMINI_API_KEY Diperlukan",
                    "Masukkan GEMINI_API_KEY untuk memakai otak Gemini:",
                    QLineEdit.EchoMode.Password,
                )
                if not ok or not entered.strip():
                    self._sync_brain_combo_selection()
                    self._sync_brain_menu_checks()
                    return
                api_key = entered.strip()
                self.settings.gemini_api_key = api_key
                save_env_value("GEMINI_API_KEY", api_key)

        try:
            active = self.bridge.agent.set_brain(provider, model=model, api_key=api_key)
        except Exception as exc:
            self._append_chat("mozza1", f"Gagal ganti otak AI: {exc}")
            self._sync_brain_combo_selection()
            self._sync_brain_menu_checks()
            return

        self.settings.brain_provider = provider
        save_env_value("BRAIN_PROVIDER", provider)
        if provider == "ollama":
            self.settings.ollama_model = model
            save_env_value("OLLAMA_MODEL", model)
        else:
            self.settings.gemini_model = model
            save_env_value("GEMINI_MODEL", model)

        self._sync_brain_combo_selection()
        self._sync_brain_menu_checks()
        self._append_chat("mozza1", f"Otak AI diganti ke: {active}")
        self.set_visual_state(self._state, f"Otak: {active}")

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.isVisible():
                self.set_chat_open(not self._chat_open)
            else:
                self.show()
                self.raise_()

    def _quit_app(self) -> None:
        self.listener.stop_wake_word_listener()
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
                # Klik kiri pada orb/header membuka atau menutup panel Chat + Mic
                self.set_chat_open(not self._chat_open)
            self._drag_origin = None
            self._drag_moved = False
