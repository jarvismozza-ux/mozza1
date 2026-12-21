"""Widget melayang always-on-top PyQt6 dengan panel chat & pemicu suara untuk mozza1."""

from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QPoint, QPointF, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QAction,
    QColor,
    QConicalGradient,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QRegion,
)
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

_ORB_PALETTES: dict[WidgetState, tuple[str, str, str]] = {
    # (primary_glow, secondary_accent, core_tint)
    WidgetState.IDLE: ("#38bdf8", "#6366f1", "#0c1933"),
    WidgetState.LISTENING: ("#00e5ff", "#0ea5e9", "#052538"),
    WidgetState.THINKING: ("#facc15", "#f59e0b", "#291c04"),
    WidgetState.EXECUTING: ("#4ade80", "#16a34a", "#072617"),
    WidgetState.CONFIRMING: ("#fb923c", "#ea580c", "#2d1305"),
}


def _create_orb_icon(color_hex: str = "#38bdf8") -> QIcon:
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    primary = QColor(color_hex)
    outer = QRadialGradient(QPointF(32.0, 32.0), 30.0)
    outer.setColorAt(0.0, QColor(primary.red(), primary.green(), primary.blue(), 110))
    outer.setColorAt(0.7, QColor("#0c1933"))
    outer.setColorAt(1.0, QColor("#040812"))
    painter.setPen(QPen(primary, 3.0))
    painter.setBrush(outer)
    painter.drawEllipse(QRectF(4.0, 4.0, 56.0, 56.0))

    sphere = QRadialGradient(QPointF(24.0, 20.0), 26.0)
    sphere.setColorAt(0.0, QColor(255, 255, 255, 190))
    sphere.setColorAt(0.35, primary)
    sphere.setColorAt(1.0, QColor("#0a1428"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(sphere)
    painter.drawEllipse(QRectF(17.0, 17.0, 30.0, 30.0))

    painter.setBrush(QColor(255, 255, 255, 150))
    painter.drawEllipse(QRectF(20.0, 16.0, 13.0, 6.0))
    painter.end()
    return QIcon(pix)


class AnimatedOrbWidget(QWidget):
    """Orb AI 3D bercahaya dengan cincin energi berputar, gelombang suara, dan reaksi hover."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = WidgetState.IDLE
        self._phase = 0.0
        self._audio_level = 0.0
        self._hovered = False
        self._text = "M"
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    def setText(self, text: str) -> None:
        self._text = text
        self.update()

    def text(self) -> str:
        return self._text

    def setAlignment(self, _align: Any) -> None:
        """No-op compatibility shim untuk kode lama."""

    def set_state(self, state: WidgetState) -> None:
        self._state = state
        self.update()

    def set_phase(self, phase: float) -> None:
        self._phase = phase
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._audio_level = max(0.0, min(1.0, float(level)))
        self.update()

    def enterEvent(self, event: Any) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: Any) -> None:
        del event
        painter = QPainter(self)
        self.paint_on_rect(painter, QRectF(self.rect()))

    def paint_on_rect(self, painter: QPainter, rect: QRectF, *, hovered: bool | None = None) -> None:
        """Menggambar Orb AI 3D lengkap ke dalam QRectF target (aman dipakai di widget utama saat minimized)."""
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(rect.width())
        h = float(rect.height())
        size = min(w, h)
        if size <= 4.0:
            return
        cx = float(rect.left()) + w * 0.5
        cy = float(rect.top()) + h * 0.5
        r = size * 0.5
        is_hovered = self._hovered if hovered is None else hovered

        c1_hex, c2_hex, core_hex = _ORB_PALETTES[self._state]
        c1 = QColor(c1_hex)
        c2 = QColor(c2_hex)
        core_tint = QColor(core_hex)

        breath = 0.5 + 0.5 * math.sin(self._phase * 2.2)
        hover_boost = 0.14 if is_hovered else 0.0

        # 0) Latar lingkaran gelap solid agar tidak ada artefak abu-abu DWM saat di-minimize
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#040812"))
        painter.drawEllipse(QRectF(cx - r, cy - r, r * 2.0, r * 2.0))

        # 1) Halo luar bercahaya lembut
        halo = QRadialGradient(QPointF(cx, cy), r)
        halo_alpha = int(min(255, (125 + 55 * breath + hover_boost * 180)))
        halo.setColorAt(0.0, QColor(c1.red(), c1.green(), c1.blue(), 0))
        halo.setColorAt(0.68, QColor(c1.red(), c1.green(), c1.blue(), halo_alpha))
        halo.setColorAt(0.90, QColor(c2.red(), c2.green(), c2.blue(), int(halo_alpha * 0.65)))
        halo.setColorAt(1.0, QColor(c2.red(), c2.green(), c2.blue(), 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QRectF(cx - r, cy - r, r * 2.0, r * 2.0))

        # 2) Bola kaca gelap 3D (lighting kiri-atas)
        ball_r = r * 0.90
        glass = QRadialGradient(QPointF(cx - ball_r * 0.34, cy - ball_r * 0.38), ball_r * 1.48)
        glass.setColorAt(0.0, QColor(min(255, core_tint.red() + 65), min(255, core_tint.green() + 85), min(255, core_tint.blue() + 120)))
        glass.setColorAt(0.45, core_tint)
        glass.setColorAt(0.85, QColor("#060b18"))
        glass.setColorAt(1.0, QColor("#02050d"))
        painter.setBrush(glass)
        painter.setPen(QPen(QColor(c1.red(), c1.green(), c1.blue(), 195 if is_hovered else 155), max(1.2, size * 0.032)))
        painter.drawEllipse(QRectF(cx - ball_r, cy - ball_r, ball_r * 2.0, ball_r * 2.0))

        # 3) Dual rotating neon energy arcs
        speed = 2.6 if self._state in {WidgetState.THINKING, WidgetState.LISTENING} else (1.5 if is_hovered else 0.9)
        angle_deg = (self._phase * speed * 57.2958) % 360.0
        arc_r = ball_r * 0.86
        arc_rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2.0, arc_r * 2.0)

        conic = QConicalGradient(QPointF(cx, cy), -angle_deg)
        conic.setColorAt(0.0, c1)
        conic.setColorAt(0.35, c2)
        conic.setColorAt(0.65, QColor(255, 255, 255, 210))
        conic.setColorAt(1.0, c1)

        arc_pen = QPen(conic, max(1.8, size * 0.055))
        arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arc_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(arc_rect, int(angle_deg * 16), int(115 * 16))

        arc_pen2 = QPen(QColor(c2.red(), c2.green(), c2.blue(), 175), max(1.4, size * 0.04))
        arc_pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arc_pen2)
        painter.drawArc(arc_rect, int((angle_deg + 195.0) * 16), int(85 * 16))

        # 4) Inti animasi sesuai status (tanpa huruf M statis)
        inner_r = ball_r * 0.42
        if self._state == WidgetState.LISTENING:
            bar_count = 5
            bar_w = max(2.0, size * 0.06)
            gap = max(1.6, size * 0.04)
            total_w = bar_count * bar_w + (bar_count - 1) * gap
            start_x = cx - total_w * 0.5
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(bar_count):
                wave = 0.5 + 0.5 * math.sin(self._phase * 6.5 + i * 1.1)
                bh = size * (0.14 + 0.30 * (self._audio_level * 0.75 + wave * 0.55))
                bh = max(size * 0.12, min(size * 0.50, bh))
                bar_color = QColor(c1.red(), c1.green(), c1.blue(), 235) if i % 2 == 0 else QColor(224, 247, 255, 240)
                painter.setBrush(bar_color)
                painter.drawRoundedRect(QRectF(start_x + i * (bar_w + gap), cy - bh * 0.5, bar_w, bh), bar_w * 0.5, bar_w * 0.5)
        elif self._state == WidgetState.THINKING:
            painter.setPen(Qt.PenStyle.NoPen)
            orbit_r = inner_r * 0.95
            for i in range(3):
                a = self._phase * 4.2 + i * (2.0 * math.pi / 3.0)
                nx = cx + math.cos(a) * orbit_r
                ny = cy + math.sin(a) * orbit_r
                nr = size * (0.065 + 0.02 * math.sin(self._phase * 5.0 + i))
                node_col = QColor(255, 255, 230, 245) if i == 0 else c1
                painter.setBrush(node_col)
                painter.drawEllipse(QRectF(nx - nr, ny - nr, nr * 2.0, nr * 2.0))
            core_glow = QRadialGradient(QPointF(cx, cy), inner_r * 0.65)
            core_glow.setColorAt(0.0, QColor(255, 248, 196, 175))
            core_glow.setColorAt(1.0, QColor(c1.red(), c1.green(), c1.blue(), 0))
            painter.setBrush(core_glow)
            painter.drawEllipse(QRectF(cx - inner_r * 0.65, cy - inner_r * 0.65, inner_r * 1.3, inner_r * 1.3))
        elif self._state == WidgetState.EXECUTING:
            pulse_r = inner_r * (0.85 + 0.25 * breath)
            pulse_grad = QRadialGradient(QPointF(cx, cy), pulse_r)
            pulse_grad.setColorAt(0.0, QColor(187, 247, 208, 220))
            pulse_grad.setColorAt(0.6, QColor(c1.red(), c1.green(), c1.blue(), 120))
            pulse_grad.setColorAt(1.0, QColor(c1.red(), c1.green(), c1.blue(), 0))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pulse_grad)
            painter.drawEllipse(QRectF(cx - pulse_r, cy - pulse_r, pulse_r * 2.0, pulse_r * 2.0))
            check_pen = QPen(QColor("#ecfdf5"), max(2.0, size * 0.068))
            check_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            check_pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(check_pen)
            p1 = QPointF(cx - size * 0.14, cy + size * 0.01)
            p2 = QPointF(cx - size * 0.03, cy + size * 0.11)
            p3 = QPointF(cx + size * 0.15, cy - size * 0.10)
            painter.drawLine(p1, p2)
            painter.drawLine(p2, p3)
        elif self._state == WidgetState.CONFIRMING:
            pulse_r = inner_r * (0.9 + 0.25 * breath)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(c1.red(), c1.green(), c1.blue(), int(90 + 70 * breath)))
            painter.drawEllipse(QRectF(cx - pulse_r, cy - pulse_r, pulse_r * 2.0, pulse_r * 2.0))
            exc_pen = QPen(QColor("#fff7ed"), max(2.2, size * 0.075))
            exc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(exc_pen)
            painter.drawLine(QPointF(cx, cy - size * 0.14), QPointF(cx, cy + size * 0.03))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#fff7ed"))
            dot_r = max(1.6, size * 0.042)
            painter.drawEllipse(QRectF(cx - dot_r, cy + size * 0.10 - dot_r, dot_r * 2.0, dot_r * 2.0))
        else:
            # IDLE: neural glowing iris + breathing ring + orbiting micro-spark
            iris_r = inner_r * (0.88 + 0.16 * breath)
            iris = QRadialGradient(QPointF(cx - iris_r * 0.25, cy - iris_r * 0.25), iris_r * 1.35)
            iris.setColorAt(0.0, QColor(224, 247, 255, 245))
            iris.setColorAt(0.45, c1)
            iris.setColorAt(0.88, c2)
            iris.setColorAt(1.0, QColor(c2.red(), c2.green(), c2.blue(), 10))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(iris)
            painter.drawEllipse(QRectF(cx - iris_r, cy - iris_r, iris_r * 2.0, iris_r * 2.0))

            ring_r = inner_r * (1.28 + 0.14 * breath)
            painter.setPen(QPen(QColor(224, 242, 254, int(110 + 95 * breath)), max(1.0, size * 0.025)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(cx - ring_r, cy - ring_r, ring_r * 2.0, ring_r * 2.0))

            sa = self._phase * 2.1
            sx = cx + math.cos(sa) * ring_r
            sy = cy + math.sin(sa) * ring_r
            sr = max(1.6, size * 0.042)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 240))
            painter.drawEllipse(QRectF(sx - sr, sy - sr, sr * 2.0, sr * 2.0))

        # 5) Kilau specular kaca di kiri-atas untuk efek 3D glossy
        spec_rect = QRectF(cx - ball_r * 0.54, cy - ball_r * 0.72, ball_r * 0.90, ball_r * 0.36)
        spec_grad = QLinearGradient(spec_rect.topLeft(), spec_rect.bottomLeft())
        spec_grad.setColorAt(0.0, QColor(255, 255, 255, 135))
        spec_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(spec_grad)
        painter.drawEllipse(spec_rect)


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

        self._anim_phase = 0.0
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(40)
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
        self._anim_timer.start()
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
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        self._root_layout = root

        # Header / Orb row
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(8)

        self.orb_label = AnimatedOrbWidget(self)
        self.orb_label.setFixedSize(self.IDLE_SIZE)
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
            "QTextBrowser { background-color: #070e1d; color: #e2e8f0; border: 1px solid #1e2c48; "
            "border-radius: 12px; padding: 8px; font-size: 12px; }"
            "QScrollBar:vertical { background: #070e1d; width: 6px; margin: 2px; }"
            "QScrollBar::handle:vertical { background: #26395c; border-radius: 3px; min-height: 20px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }"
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
            "border-radius: 7px; padding: 5px 12px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background-color: #4ade80; }"
        )
        self.btn_approve.clicked.connect(lambda: self._handle_confirmation(True))

        self.btn_cancel = QPushButton("Batal")
        self.btn_cancel.setStyleSheet(
            "QPushButton { background-color: #ef4444; color: #ffffff; border: none; "
            "border-radius: 7px; padding: 5px 12px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background-color: #f87171; }"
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
        self.btn_mic.setFixedHeight(34)
        self.btn_mic.setToolTip(f"Rekam suara ({self.settings.voice_hotkey})")
        self.btn_mic.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1d2b49, stop:1 #111b30); "
            "color: #e0f2fe; border: 1px solid #334e7d; border-radius: 10px; padding: 0 11px; "
            "font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { border-color: #38bdf8; color: #ffffff; }"
        )
        self.btn_mic.clicked.connect(self.toggle_voice_capture)

        self.chat_input = QLineEdit()
        self.chat_input.setFixedHeight(34)
        self.chat_input.setPlaceholderText("Ketik perintah untuk mozza1...")
        self.chat_input.setStyleSheet(
            "QLineEdit { background-color: #0b1426; color: #f8fafc; border: 1px solid #26395c; "
            "border-radius: 10px; padding: 0 11px; font-size: 12px; }"
            "QLineEdit:focus { border-color: #38bdf8; background-color: #0d182e; }"
        )
        self.chat_input.returnPressed.connect(self._send_text_from_input)

        self.btn_send = QPushButton("Kirim")
        self.btn_send.setFixedHeight(34)
        self.btn_send.setStyleSheet(
            "QPushButton { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #0ea5e9, stop:1 #6366f1); "
            "color: #ffffff; border: none; border-radius: 10px; padding: 0 14px; font-size: 11px; font-weight: 700; }"
            "QPushButton:hover { background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #38bdf8, stop:1 #818cf8); }"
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
                    f'<span style="background-color:#0369a1; color:#f0f9ff; padding:7px 11px; '
                    f'border-radius:11px; display:inline-block; border:1px solid #38bdf8;">{safe}</span></div>'
                )
            else:
                blocks.append(
                    f'<div style="margin:6px 0; text-align:left;">'
                    f'<span style="background-color:#131f37; color:#e2e8f0; padding:7px 11px; '
                    f'border-radius:11px; display:inline-block; border:1px solid #26395c;">'
                    f'<b style="color:#38bdf8;">mozza1:</b> {safe}</span></div>'
                )
        self.chat_view.setHtml("".join(blocks))
        sb = self.chat_view.verticalScrollBar()
        if sb is not None:
            sb.setValue(sb.maximum())

    def set_visual_state(self, state: WidgetState, message: str | None = None) -> None:
        """Mengubah warna, ukuran (56x56 orb animasi idle -> bar/chat panel), dan tombol aksi widget."""
        self._state = state
        spec = STATE_VISUALS[state]
        self._toast_text = message or spec.label
        self.orb_label.set_state(state)

        if self._chat_open:
            self._root_layout.setContentsMargins(10, 10, 10, 10)
            self._root_layout.setSpacing(8)
            self.orb_label.setFixedSize(38, 38)
            self.orb_label.show()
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
        elif state == WidgetState.IDLE:
            self._root_layout.setContentsMargins(0, 0, 0, 0)
            self._root_layout.setSpacing(0)
            self.orb_label.hide()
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
        elif state == WidgetState.CONFIRMING:
            self._root_layout.setContentsMargins(10, 10, 10, 10)
            self._root_layout.setSpacing(8)
            self.orb_label.setFixedSize(38, 38)
            self.orb_label.show()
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
        else:
            self._root_layout.setContentsMargins(10, 10, 10, 10)
            self._root_layout.setSpacing(8)
            self.orb_label.setFixedSize(38, 38)
            self.orb_label.show()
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

        self.btn_mic.setText("Stop" if state == WidgetState.LISTENING else "Mic")
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self._apply_window_mask()
        self.update()

    def _apply_window_mask(self) -> None:
        if not self._chat_open and self._state == WidgetState.IDLE:
            self.setMask(QRegion(self.rect(), QRegion.RegionType.Ellipse))
        else:
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()), 18.0, 18.0)
            self.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def enterEvent(self, event: Any) -> None:
        self._widget_hovered = True
        if not self._chat_open and self._state == WidgetState.IDLE:
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: Any) -> None:
        self._widget_hovered = False
        if not self._chat_open and self._state == WidgetState.IDLE:
            self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: Any) -> None:
        del event
        painter = QPainter(self)
        if not self._chat_open and self._state == WidgetState.IDLE:
            # Gambar Orb 3D langsung ke kanvas 56x56 agar tidak pernah terpotong layout saat minimized
            self.orb_label.paint_on_rect(
                painter,
                QRectF(self.rect()),
                hovered=getattr(self, "_widget_hovered", False),
            )
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        spec = STATE_VISUALS[self._state]
        c1_hex, c2_hex, _core_hex = _ORB_PALETTES[self._state]

        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        bg = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        bg.setColorAt(0.0, QColor("#081021"))
        bg.setColorAt(0.55, QColor("#0d172c"))
        bg.setColorAt(1.0, QColor("#09101f"))

        border = QLinearGradient(rect.topLeft(), rect.bottomRight())
        border.setColorAt(0.0, QColor(c1_hex))
        border.setColorAt(0.5, QColor(spec.border_color))
        border.setColorAt(1.0, QColor(c2_hex))

        painter.setBrush(bg)
        painter.setPen(QPen(border, 2.0))
        painter.drawRoundedRect(rect, 18.0, 18.0)

        # Garis kilau tipis di tepi atas panel
        painter.setPen(QPen(QColor(255, 255, 255, 38), 1.0))
        painter.drawLine(QPointF(rect.left() + 20.0, rect.top() + 1.5), QPointF(rect.right() - 20.0, rect.top() + 1.5))

        if self._state == WidgetState.LISTENING and not self._chat_open:
            bar_x = self.width() - 52
            mid_y = self.height() // 2
            painter.setPen(Qt.PenStyle.NoPen)
            for i in range(4):
                wave = 0.5 + 0.5 * math.sin(self._anim_phase * 7.0 + i * 1.1)
                amp = 6 + int(self._audio_level * 22 + wave * 12)
                amp = min(30, max(6, amp))
                painter.setBrush(QColor(c1_hex) if i % 2 == 0 else QColor("#bae6fd"))
                painter.drawRoundedRect(bar_x + i * 9, mid_y - amp // 2, 5, amp, 2, 2)

    def _on_anim_tick(self) -> None:
        self._anim_phase = (self._anim_phase + 0.09) % (20.0 * math.pi)
        self._pulse_phase = (self._pulse_phase + 1) % 12
        self.orb_label.set_phase(self._anim_phase)
        if not self._chat_open and self._state in {WidgetState.IDLE, WidgetState.LISTENING}:
            self.update()

    def _return_to_idle(self) -> None:
        if not self.listener.is_recording and not self.bridge.is_busy:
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
        self.orb_label.set_audio_level(level)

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
        self._anim_timer.stop()
        self._reset_timer.stop()
        self.listener.stop_wake_word_listener()
        self.listener.stop_hotkey_listener()
        self.tts.stop()
        QApplication.quit()

    def closeEvent(self, event: Any) -> None:
        self._anim_timer.stop()
        self._reset_timer.stop()
        super().closeEvent(event)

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
