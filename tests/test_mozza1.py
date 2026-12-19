"""Suite uji unit & integrasi untuk mozza1 (config, safety, tools, voice, worker_bridge, & PyQt6 widget)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from google.genai import types
from PyQt6.QtWidgets import QApplication

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config.settings import load_settings, load_widget_position, save_widget_position
from core.agent import MozzaAgent
from core.registry import ToolRegistry
from core.safety import SafetyConfig, SecurityError
from tools.media_control import play_track
from ui.floating_widget import FloatingVoiceWidget
from ui.worker_bridge import WorkerBridge
from voice.feedback import WidgetState
from voice.listener import (
    VoiceListener,
    compute_rms,
    format_pynput_hotkey,
    matches_wake_word,
    pcm16_to_wav_bytes,
)

_APP = QApplication.instance() or QApplication(sys.argv)


class FakeModels:
    def __init__(self, responses: list[object]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def generate_content(self, *, model: str, contents: list[object], config: object) -> object:
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        if not self._responses:
            raise RuntimeError("Tidak ada respons mock tersisa.")
        return self._responses.pop(0)


class FakeClient:
    def __init__(self, responses: list[object]) -> None:
        self.models = FakeModels(responses)


def _fc_response(name: str, args: dict[str, object], call_id: str = "fc-1") -> object:
    part = types.Part(function_call=types.FunctionCall(id=call_id, name=name, args=args))
    content = types.Content(role="model", parts=[part])
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=content)],
        function_calls=[part.function_call],
        text=None,
    )


def _text_response(text: str) -> object:
    part = types.Part.from_text(text=text)
    content = types.Content(role="model", parts=[part])
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=content)],
        function_calls=[],
        text=text,
    )


class TestMozza1CoreAndVoice(unittest.TestCase):
    def test_settings_and_widget_position_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "widget_state.json"
            save_widget_position(320, 180, state_file=state_path)
            self.assertEqual(load_widget_position(state_file=state_path), (320, 180))

        settings = load_settings(dry_run=True)
        self.assertTrue(settings.widget_always_on_top)
        self.assertAlmostEqual(settings.widget_opacity, 0.92)
        self.assertEqual(settings.voice_hotkey, "ctrl+space")
        self.assertAlmostEqual(settings.voice_silence_timeout_sec, 1.5)
        self.assertTrue(settings.enable_tts_feedback)

    def test_voice_utilities_wav_vad_and_hotkey(self) -> None:
        self.assertEqual(format_pynput_hotkey("ctrl+space"), "<ctrl>+<space>")
        silence = np.zeros(1600, dtype=np.int16)
        loud = np.full(1600, 16000, dtype=np.int16)
        self.assertAlmostEqual(compute_rms(silence), 0.0, places=4)
        self.assertGreater(compute_rms(loud), 0.4)

        wav = pcm16_to_wav_bytes(loud)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertIn(b"WAVE", wav[:16])

        listener = VoiceListener(hotkey="ctrl+space", silence_timeout_sec=1.5)
        listener.set_paused(True)
        self.assertFalse(listener.start_recording())

        self.assertTrue(matches_wake_word("halo mozza cek ram", "mozza"))
        self.assertTrue(matches_wake_word("hey mosa", "mozza"))
        self.assertFalse(matches_wake_word("selamat pagi", "mozza"))

    def test_media_and_power_dry_run_and_security(self) -> None:
        track = play_track("Mahalini Sial", dry_run=True)
        self.assertEqual(track["status"], "dry_run")
        self.assertIn("youtube.com", track["url"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=False,
            )
            reg = ToolRegistry(cfg)
            # Power action sensitif dibatalkan jika pengguna pilih Batal
            cancelled = reg.execute("power_action", {"action": "shutdown"}, confirm_fn=lambda *_: False)
            self.assertEqual(cancelled["status"], "cancelled")

            # Folder di luar allowlist ditolak
            err = reg.execute("list_folder_contents", {"folder_path": "/etc"})
            self.assertEqual(err["status"], "error")
            self.assertEqual(err["error_type"], "SecurityError")

    def test_multimodal_audio_turn_calls_play_music_track(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)
            client = FakeClient(
                [
                    _fc_response("play_music_track", {"query": "Tulus Hati-Hati di Jalan", "platform_name": "youtube"}),
                    _text_response("Siap, memutar Tulus di YouTube."),
                ]
            )
            log_file = Path(tmp) / "automation.log"
            agent = MozzaAgent(reg, client=client, log_file=log_file)
            wav = pcm16_to_wav_bytes(np.zeros(800, dtype=np.int16))
            res = agent.run_audio_turn(wav)
            self.assertEqual(res.tool_calls[0].name, "play_music_track")
            self.assertEqual(res.tool_calls[0].result["status"], "dry_run")
            self.assertIn("USER_AUDIO_INPUT", log_file.read_text(encoding="utf-8"))

    def test_503_unavailable_triggers_automatic_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)
            client = FakeClient(
                [
                    RuntimeError("503 UNAVAILABLE. high demand"),
                    _text_response("Berhasil dijawab lewat model cadangan!"),
                ]
            )

            # FakeModels raises Exception instances if placed in _responses
            orig_gen = client.models.generate_content

            def smart_gen(*, model: str, contents: list[object], config: object) -> object:
                res = orig_gen(model=model, contents=contents, config=config)
                if isinstance(res, Exception):
                    raise res
                return res

            client.models.generate_content = smart_gen  # type: ignore[method-assign]
            agent = MozzaAgent(reg, model="gemini-4-hydrogen", client=client, log_file=Path(tmp) / "a.log")
            turn = agent.run_turn("Halo cek")
            self.assertEqual(turn.reply, "Berhasil dijawab lewat model cadangan!")
            self.assertEqual(client.models.calls[0]["model"], "gemini-4-hydrogen")
            self.assertEqual(client.models.calls[1]["model"], "gemini-3.5-flash-lite")


class TestFloatingWidgetAndBridge(unittest.TestCase):
    def test_widget_states_sizes_and_non_blocking_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=False,
            )
            reg = ToolRegistry(cfg)
            client = FakeClient(
                [
                    _fc_response("power_action", {"action": "lock"}),
                    _text_response("Aksi lock PC dibatalkan."),
                ]
            )
            agent = MozzaAgent(reg, client=client, log_file=Path(tmp) / "automation.log")
            bridge = WorkerBridge(agent)
            settings = load_settings(dry_run=False)
            settings.enable_tts_feedback = False

            widget = FloatingVoiceWidget(settings=settings, bridge=bridge, log_path=Path(tmp) / "automation.log")
            # Idle: 56x56
            self.assertEqual(widget.size().width(), 56)
            self.assertEqual(widget.size().height(), 56)

            # Listening: melebar jadi bar
            widget.set_visual_state(WidgetState.LISTENING, "Mendengarkan...")
            self.assertEqual(widget.size().width(), 340)
            self.assertFalse(widget.toast_label.isHidden())

            # Confirming: tampilkan tombol mini Setujui / Batal
            widget.set_visual_state(WidgetState.CONFIRMING, "Konfirmasi lock PC?")
            self.assertEqual(widget.size().width(), 370)
            self.assertFalse(widget.btn_approve.isHidden())
            self.assertFalse(widget.btn_cancel.isHidden())

            # Jalankan turn di QThread worker & simulasikan klik Batal
            completed: list[str] = []
            bridge.confirmation_requested.connect(lambda *_: widget._handle_confirmation(False))
            bridge.turn_completed.connect(lambda reply, _: completed.append(reply))

            self.assertTrue(bridge.submit_text("Kunci layar PC"))
            deadline_iters = 0
            while not completed and deadline_iters < 100:
                _APP.processEvents()
                bridge._active_worker.wait(20)  # type: ignore[union-attr]
                deadline_iters += 1

            self.assertEqual(completed, ["Aksi lock PC dibatalkan."])
            widget.listener.stop_wake_word_listener()
            widget.listener.stop_hotkey_listener()
            widget.tts.stop()
            widget.close()

    def test_chat_panel_expand_send_and_collapse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)
            client = FakeClient([_text_response("Halo Bos, sistem aman dan siap!")])
            agent = MozzaAgent(reg, client=client, log_file=Path(tmp) / "automation.log")
            bridge = WorkerBridge(agent)
            settings = load_settings(dry_run=True)
            settings.enable_tts_feedback = False
            settings.enable_wake_word = False

            widget = FloatingVoiceWidget(settings=settings, bridge=bridge, log_path=Path(tmp) / "automation.log")
            self.assertFalse(widget.is_chat_open)
            self.assertEqual(widget.size().width(), 56)

            # Klik orb -> buka panel chat + mic + input
            widget.set_chat_open(True)
            self.assertTrue(widget.is_chat_open)
            self.assertEqual(widget.size().width(), 368)
            self.assertFalse(widget.chat_input.isHidden())
            self.assertFalse(widget.btn_mic.isHidden())
            self.assertFalse(widget.btn_wake_toggle.isHidden())

            # Kirim pesan teks dari chat_input
            completed: list[str] = []
            bridge.turn_completed.connect(lambda reply, _: completed.append(reply))
            widget.chat_input.setText("Cek status PC")
            widget._send_text_from_input()

            iters = 0
            while not completed and iters < 100:
                _APP.processEvents()
                bridge._active_worker.wait(20)  # type: ignore[union-attr]
                iters += 1

            self.assertEqual(completed, ["Halo Bos, sistem aman dan siap!"])
            self.assertIn("Halo Bos, sistem aman dan siap!", widget.chat_view.toPlainText())

            # Perkecil kembali ke orb 56x56
            widget.set_chat_open(False)
            self.assertFalse(widget.is_chat_open)
            self.assertEqual(widget.size().width(), 56)

            widget.listener.stop_wake_word_listener()
            widget.listener.stop_hotkey_listener()
            widget.tts.stop()
            widget.close()

    def test_ollama_qwen_brain_tool_calling_without_gemini_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)
            responses = iter(
                [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": "get_system_status",
                                        "arguments": {},
                                    }
                                }
                            ],
                        }
                    },
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Status PC aman dan siap dipakai dengan otak Qwen lokal.",
                        }
                    },
                ]
            )

            def fake_ollama_client(
                base_url: str,
                model: str,
                messages: list[dict[str, Any]],
                tools: list[dict[str, Any]],
            ) -> dict[str, Any]:
                self.assertEqual(model, "qwen2.5:7b")
                self.assertTrue(len(tools) > 0)
                return next(responses)

            agent = MozzaAgent(
                reg,
                api_key="",
                brain_provider="ollama",
                ollama_model="qwen2.5:7b",
                ollama_client=fake_ollama_client,
                log_file=Path(tmp) / "automation.log",
            )
            result = agent.run_turn("Cek status PC")
            self.assertEqual(result.reply, "Status PC aman dan siap dipakai dengan otak Qwen lokal.")
            self.assertEqual([c.name for c in result.tool_calls], ["get_system_status"])

    def test_widget_brain_combo_switches_to_qwen(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)
            client = FakeClient([_text_response("Siap!")])
            agent = MozzaAgent(reg, client=client, api_key="dummy-key", log_file=Path(tmp) / "automation.log")
            bridge = WorkerBridge(agent)
            settings = load_settings(dry_run=True)
            settings.gemini_api_key = "dummy-key"
            settings.enable_tts_feedback = False
            settings.enable_wake_word = False

            widget = FloatingVoiceWidget(settings=settings, bridge=bridge, log_path=Path(tmp) / "automation.log")
            widget.set_chat_open(True)
            self.assertFalse(widget.brain_combo.isHidden())

            with patch("ui.floating_widget.save_env_value") as mock_save:
                qwen_idx = widget.brain_combo.findText("Qwen 7B")
                self.assertGreaterEqual(qwen_idx, 0)
                widget.brain_combo.setCurrentIndex(qwen_idx)

                self.assertEqual(agent.brain_provider, "ollama")
                self.assertEqual(agent.model, "qwen2.5:7b")
                mock_save.assert_any_call("BRAIN_PROVIDER", "ollama")
                mock_save.assert_any_call("OLLAMA_MODEL", "qwen2.5:7b")

            widget.listener.stop_wake_word_listener()
            widget.listener.stop_hotkey_listener()
            widget.tts.stop()
            widget.close()


if __name__ == "__main__":
    unittest.main()
