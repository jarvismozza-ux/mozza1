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


class TestGeminiSpeedAndQwenParity(unittest.TestCase):
    def test_gemini_thinking_level_and_audio_history_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)
            client = FakeClient([_text_response("Oke siap!")])
            agent = MozzaAgent(
                reg,
                model="gemini-3.5-flash-lite",
                client=client,
                log_file=Path(tmp) / "automation.log",
            )
            lite_cfg = agent._build_config("gemini-3.5-flash-lite")
            self.assertEqual(lite_cfg.thinking_config.thinking_level, types.ThinkingLevel.MINIMAL)
            self.assertIsNone(lite_cfg.thinking_config.thinking_budget)
            self.assertIsNone(lite_cfg.temperature)

            flash38_cfg = agent._build_config("gemini-3.8-flash")
            self.assertEqual(flash38_cfg.thinking_config.thinking_level, types.ThinkingLevel.LOW)
            self.assertIsNone(flash38_cfg.thinking_config.thinking_budget)
            self.assertIsNone(flash38_cfg.temperature)

            wav = pcm16_to_wav_bytes(np.zeros(800, dtype=np.int16))
            agent.run_audio_turn(wav)
            first_parts = agent.history[0].parts or []
            self.assertFalse(any(getattr(p, "inline_data", None) is not None for p in first_parts))
            self.assertIn("suara sebelumnya", str(first_parts[0].text).lower())

    def test_direct_action_one_shot_fast_path(self) -> None:
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=False,
            )
            reg = ToolRegistry(cfg)

            # Gemini: play_music_track sukses -> cukup 1 LLM call
            g_client = FakeClient([_fc_response("play_music_track", {"query": "Nadin Amizah", "platform_name": "youtube"})])
            g_agent = MozzaAgent(reg, client=g_client, log_file=Path(tmp) / "g.log")
            with (
                patch("tools.media_control._resolve_youtube_watch_url", return_value=("https://www.youtube.com/watch?v=test123&autoplay=1", "Nadin Amizah - Bertaut")),
                patch("tools.media_control.webbrowser.open", return_value=True),
            ):
                g_res = g_agent.run_turn("Putar lagu Nadin Amizah")
            self.assertEqual(len(g_client.models.calls), 1)
            self.assertIn("Nadin Amizah", g_res.reply)

            # Qwen: play_music_track sukses -> cukup 1 Ollama call
            o_calls: list[int] = []

            def fake_ollama(base_url: str, model: str, messages: list[dict[str, object]], tools: object = None) -> dict[str, object]:
                o_calls.append(1)
                if len(o_calls) == 1:
                    return {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"function": {"name": "play_music_track", "arguments": {"query": "Tulus", "platform_name": "youtube"}}}
                            ],
                        }
                    }
                return {"message": {"role": "assistant", "content": "Jangan dipanggil dua kali."}}

            o_agent = MozzaAgent(
                reg,
                api_key="",
                brain_provider="ollama",
                ollama_client=fake_ollama,
                log_file=Path(tmp) / "o.log",
            )
            with (
                patch("tools.media_control._resolve_youtube_watch_url", return_value=("https://www.youtube.com/watch?v=test456&autoplay=1", "Tulus - Hati-Hati di Jalan")),
                patch("tools.media_control.webbrowser.open", return_value=True),
            ):
                o_res = o_agent.run_turn("Putar lagu Tulus")
            self.assertEqual(len(o_calls), 1)
            self.assertIn("Tulus", o_res.reply)

            # Info tool (get_system_status) tetap memakai 2 putaran
            g_info = FakeClient(
                [
                    _fc_response("get_system_status", {}),
                    _text_response("CPU dan RAM aman."),
                ]
            )
            g_info_agent = MozzaAgent(reg, client=g_info, log_file=Path(tmp) / "gi.log")
            g_info_res = g_info_agent.run_turn("Cek RAM")
            self.assertEqual(len(g_info.models.calls), 2)
            self.assertEqual(g_info_res.reply, "CPU dan RAM aman.")

    def test_qwen_voice_audio_turn_uses_stt_and_executes_tool(self) -> None:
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
                            "tool_calls": [{"function": {"name": "get_system_status", "arguments": {}}}],
                        }
                    },
                    {"message": {"role": "assistant", "content": "RAM aman Bos!"}},
                ]
            )

            agent = MozzaAgent(
                reg,
                api_key="",
                brain_provider="ollama",
                ollama_client=lambda *args, **kwargs: next(responses),
                stt_fn=lambda _wav: ("cek ram sekarang", None),
                log_file=Path(tmp) / "stt.log",
            )
            wav = pcm16_to_wav_bytes(np.zeros(800, dtype=np.int16))
            res = agent.run_audio_turn(wav)
            self.assertEqual(res.transcript, "cek ram sekarang")
            self.assertEqual([c.name for c in res.tool_calls], ["get_system_status"])
            self.assertEqual(res.reply, "RAM aman Bos!")

    def test_qwen_text_tool_call_think_tags_and_400_fallback(self) -> None:
        from core.ollama_brain import extract_text_tool_calls, strip_think_tags

        self.assertEqual(strip_think_tags("<think>mikir panjang</think>\nHalo Bos!"), "Halo Bos!")
        parsed = extract_text_tool_calls(
            '<think>ok</think><tool_call>{"name": "open_app", "arguments": {"app_name": "chrome"}}</tool_call>',
            {"open_app", "close_app"},
        )
        self.assertEqual(parsed, [{"function": {"name": "open_app", "arguments": {"app_name": "chrome"}}}])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)
            attempts: list[object] = []

            def fallback_ollama(
                base_url: str,
                model: str,
                messages: list[dict[str, object]],
                tools: object = None,
            ) -> dict[str, object]:
                attempts.append(tools)
                if len(attempts) == 1:
                    raise RuntimeError("Ollama HTTP 400: model does not support tools")
                if len(attempts) == 2:
                    self.assertIsNone(tools)
                    return {
                        "message": {
                            "role": "assistant",
                            "content": '<think>panggil tool</think><tool_call>{"name": "close_app", "arguments": {"app_name": "notepad"}}</tool_call>',
                        }
                    }
                return {"message": {"role": "assistant", "content": "<think>selesai</think>Simulasi tutup notepad selesai."}}

            agent = MozzaAgent(
                reg,
                api_key="",
                brain_provider="ollama",
                ollama_client=fallback_ollama,
                log_file=Path(tmp) / "fb.log",
            )
            res = agent.run_turn("Tutup notepad")
            self.assertEqual(len(attempts), 3)
            self.assertEqual([c.name for c in res.tool_calls], ["close_app"])
            self.assertEqual(res.reply, "Simulasi tutup notepad selesai.")
            self.assertNotIn("<think>", res.reply)

    def test_ollama_schema_includes_arg_descriptions_and_enums(self) -> None:
        from core.ollama_brain import build_ollama_tools_schema

        cfg = SafetyConfig(
            allowed_folders=[PROJECT_ROOT],
            allowed_scripts_dir=PROJECT_ROOT / "scripts",
            dry_run=True,
        )
        reg = ToolRegistry(cfg)
        schemas = build_ollama_tools_schema(reg.get_gemini_tools())
        by_name = {s["function"]["name"]: s["function"] for s in schemas}

        self.assertIn("control_media", by_name)
        cm_action = by_name["control_media"]["parameters"]["properties"]["action"]
        self.assertIn("enum", cm_action)
        self.assertIn("volume_up", cm_action["enum"])
        self.assertNotEqual(cm_action["description"], "action")

        self.assertIn("open_file", by_name)
        self.assertIn("close_app", by_name)
        of_path = by_name["open_file"]["parameters"]["properties"]["file_path"]
        self.assertNotEqual(of_path["description"], "file_path")

    def test_close_app_and_open_file_tools(self) -> None:
        from tools.pc_control import close_app_impl

        blocked = close_app_impl("explorer.exe", dry_run=True)
        self.assertEqual(blocked["status"], "error")
        self.assertIn("keamanan", blocked["message"].lower())

        closed = close_app_impl("chrome", dry_run=True)
        self.assertEqual(closed["status"], "dry_run")
        self.assertEqual(closed["process"], "chrome.exe")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "Laporan_Q4.xlsx"
            sample.write_text("dummy", encoding="utf-8")
            cfg = SafetyConfig(
                allowed_folders=[root],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)

            # Plain filename resolution inside allowlist (case-insensitive)
            ok = reg.execute("open_file", {"file_path": "laporan_q4.xlsx"})
            self.assertEqual(ok["status"], "dry_run")
            self.assertEqual(Path(ok["path"]).resolve(), sample.resolve())

            # Outside allowlist rejected with SecurityError
            denied = reg.execute("open_file", {"file_path": "/etc/passwd"})
            self.assertEqual(denied["status"], "error")
            self.assertEqual(denied["error_type"], "SecurityError")

    def test_search_files_across_allowed_folders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub = root / "Belanja"
            sub.mkdir()
            target = sub / "Nota_12rb_Toko.xlsx"
            target.write_text("dummy", encoding="utf-8")

            cfg = SafetyConfig(
                allowed_folders=[root],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)

            res = reg.execute("search_files", {"query": "12rb", "folder_path": "pc"})
            self.assertEqual(res["status"], "success")
            self.assertEqual(res["match_count"], 1)
            self.assertEqual(res["matches"][0]["name"], "Nota_12rb_Toko.xlsx")

    def test_tts_clean_text_lazy_enable_and_windows_ps_pipe(self) -> None:
        import base64
        import io
        import time

        from voice.feedback import TtsSpeaker, _WindowsPowerShellTts, clean_speech_text

        self.assertEqual(
            clean_speech_text("[open_app] Membuka **Chrome** di https://google.com C:\\Users\\A\\doc.txt"),
            "Membuka Chrome di",
        )

        spoken: list[str] = []
        tts = TtsSpeaker(enabled=False, speak_fn=lambda txt: (spoken.append(txt), True)[1])
        tts.speak("Tidak boleh bunyi")
        time.sleep(0.05)
        self.assertEqual(spoken, [])

        tts.set_enabled(True)
        tts.speak("[open_app] Halo **Bos**!")
        for _ in range(50):
            if spoken:
                break
            time.sleep(0.02)
        tts.stop()
        self.assertEqual(spoken, ["Halo Bos !"])

        class FakeStdin(io.StringIO):
            def __init__(self) -> None:
                super().__init__()
                self.flushed = False
                self.was_closed = False

            def flush(self) -> None:
                self.flushed = True

            def close(self) -> None:
                self.was_closed = True

        class FakeProc:
            def __init__(self) -> None:
                self.stdin = FakeStdin()
                self.terminated = False

            def poll(self) -> int | None:
                return 0 if self.terminated else None

            def terminate(self) -> None:
                self.terminated = True

        fake_proc = FakeProc()
        win_tts = _WindowsPowerShellTts(popen_fn=lambda *a, **kw: fake_proc)
        self.assertTrue(win_tts.speak("Halo dari Windows!"))
        raw_line = fake_proc.stdin.getvalue().strip()
        self.assertEqual(base64.b64decode(raw_line).decode("utf-8"), "Halo dari Windows!")
        self.assertTrue(fake_proc.stdin.flushed)
        win_tts.close()
        self.assertTrue(fake_proc.stdin.was_closed)
        self.assertTrue(fake_proc.terminated)

    def test_youtube_direct_autoplay_resolution(self) -> None:
        import io
        from unittest.mock import patch

        from tools.media_control import _resolve_youtube_watch_url

        # Uji HTML besar (>750 KB seperti halaman YouTube asli) + field lain sebelum videoId
        fake_html = (
            (" " * 750_000)
            + '{"adSlotRenderer":{"videoId":"ADVIDEO1111"}}'
            + '{"videoRenderer":{"trackingParams":"ABC","videoId":"dQw4w9WgXcQ","title":{"runs":[{"text":"Tulus - Hati-Hati di Jalan"}]}}}'
        ).encode("utf-8")

        class FakeResp(io.BytesIO):
            def __enter__(self) -> "FakeResp":
                return self

            def __exit__(self, *args: object) -> None:
                self.close()

        with patch("tools.media_control.urllib.request.urlopen", return_value=FakeResp(fake_html)):
            url, title = _resolve_youtube_watch_url("https://www.youtube.com/results?search_query=tulus")
        self.assertEqual(url, "https://www.youtube.com/watch?v=dQw4w9WgXcQ&autoplay=1")
        self.assertEqual(title, "Tulus - Hati-Hati di Jalan")

        opened_urls: list[str] = []
        with (
            patch("tools.media_control.urllib.request.urlopen", return_value=FakeResp(fake_html)),
            patch("tools.media_control.webbrowser.open", side_effect=lambda u: (opened_urls.append(u), True)[1]),
            patch("tools.media_control._ensure_youtube_playing_windows") as mock_ensure,
        ):
            res = play_track("Tulus Hati-Hati di Jalan", dry_run=False)
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["autoplay"])
        self.assertEqual(res["url"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ&autoplay=1")
        self.assertEqual(opened_urls, ["https://www.youtube.com/watch?v=dQw4w9WgXcQ&autoplay=1"])
        self.assertIn("Tulus - Hati-Hati di Jalan", res["message"])
        mock_ensure.assert_called_once()

    def test_edge_tts_female_voice_subprocess(self) -> None:
        from unittest.mock import patch

        from voice.feedback import DEFAULT_TTS_VOICE, TtsSpeaker

        self.assertEqual(DEFAULT_TTS_VOICE, "id-ID-GadisNeural")
        cmds: list[list[str]] = []

        class FakeEdgeProc:
            def __init__(self, cmd: list[str]) -> None:
                cmds.append(cmd)
                if "--write-media" in cmd:
                    out_path = cmd[cmd.index("--write-media") + 1]
                    Path(out_path).write_bytes(b"ID3fake-mp3-data")

            def poll(self) -> int:
                return 0

            def wait(self, timeout: float | None = None) -> int:
                return 0

            def terminate(self) -> None:
                pass

            def kill(self) -> None:
                pass

        tts = TtsSpeaker(enabled=False, popen_fn=lambda cmd, **kw: FakeEdgeProc(cmd))
        with patch.object(tts, "_play_mp3_file", return_value=True) as mock_play:
            ok = tts._speak_edge_neural("Halo Bos, lagunya sudah diputar.")
        tts.stop()

        self.assertTrue(ok)
        self.assertEqual(len(cmds), 1)
        self.assertIn("edge_tts", cmds[0])
        self.assertIn("id-ID-GadisNeural", cmds[0])
        mock_play.assert_called_once()

    def test_interrupted_tts_never_triggers_fallback_voice(self) -> None:
        import threading
        import time
        from unittest.mock import patch

        from voice.feedback import TtsSpeaker

        started = threading.Event()
        release = threading.Event()
        fallback_calls: list[str] = []

        class BlockingProc:
            def poll(self) -> int | None:
                return None if not release.is_set() else 0

            def wait(self, timeout: float | None = None) -> int:
                started.set()
                release.wait(timeout=1.0)
                return -1

            def terminate(self) -> None:
                release.set()

            def kill(self) -> None:
                release.set()

        call_num = 0

        def fake_popen(cmd: list[str], **kw: object) -> object:
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                return BlockingProc()
            if "--write-media" in cmd:
                Path(cmd[cmd.index("--write-media") + 1]).write_bytes(b"ID3ok")

            class DoneProc:
                def poll(self) -> int:
                    return 0

                def wait(self, timeout: float | None = None) -> int:
                    return 0

                def terminate(self) -> None:
                    pass

                def kill(self) -> None:
                    pass

            return DoneProc()

        tts = TtsSpeaker(enabled=True, popen_fn=fake_popen)
        with (
            patch.object(tts, "_play_mp3_file", return_value=True),
            patch("voice.feedback._speak_pyttsx3_once", side_effect=lambda t: (fallback_calls.append(t), True)[1]),
        ):
            tts.speak("Suara pertama")
            self.assertTrue(started.wait(timeout=1.5))
            tts.speak("Suara kedua")
            time.sleep(0.15)
            tts.stop()

        self.assertEqual(fallback_calls, [])

    def test_browser_vision_html_ddg_inspect_and_control(self) -> None:
        from core.ollama_brain import build_ollama_tools_schema
        from tools.browser_vision import (
            browser_control_impl,
            inspect_screen_impl,
            parse_ddg_search_results,
            parse_html_page,
            read_webpage_impl,
        )

        page_html = (
            "<html><head><title>Daftar Hotel Jepang</title><style>.x{}</style></head>"
            "<body><script>bad()</script><h1>Hotel Sakura Tokyo</h1>"
            '<a href="/hotel-sakura">Hotel Sakura</a>'
            '<a href="https://ads.doubleclick.net/x">Iklan</a></body></html>'
        )
        parsed = parse_html_page(page_html, base_url="https://example.com")
        self.assertEqual(parsed["title"], "Daftar Hotel Jepang")
        self.assertIn("Hotel Sakura Tokyo", parsed["content"])
        self.assertNotIn("bad()", parsed["content"])
        self.assertEqual(parsed["links"], [{"text": "Hotel Sakura", "url": "https://example.com/hotel-sakura"}])

        ddg_html = (
            '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fhotel.example%2Fsakura">Hotel Sakura</a>'
            '<a class="result__snippet">Hotel nyaman di Tokyo</a>'
            '<a class="result__a" href="https://duckduckgo.com/y.js?ad_domain=spam">Iklan Spam</a>'
        )
        ddg_results = parse_ddg_search_results(ddg_html, max_results=5)
        self.assertEqual(len(ddg_results), 1)
        self.assertEqual(ddg_results[0]["url"], "https://hotel.example/sakura")
        self.assertEqual(ddg_results[0]["snippet"], "Hotel nyaman di Tokyo")

        wp = read_webpage_impl("https://example.com", fetch_fn=lambda _u: page_html)
        self.assertEqual(wp["status"], "success")
        self.assertEqual(wp["title"], "Daftar Hotel Jepang")

        insp = inspect_screen_impl(
            question="Apa yang terlihat?",
            uia_fn=lambda: {
                "window_title": "Hotel Sakura - Chrome",
                "process_name": "chrome",
                "browser_url": "https://example.com",
                "visible_elements": [{"type": "link", "text": "Hotel Sakura"}],
            },
            capture_fn=lambda: b"fakejpeg",
            vision_fn=lambda _b, _q: "Terlihat daftar Hotel Sakura di Tokyo.",
        )
        self.assertEqual(insp["status"], "success")
        self.assertEqual(insp["vision_summary"], "Terlihat daftar Hotel Sakura di Tokyo.")
        self.assertEqual(insp["browser_url"], "https://example.com")

        dry = browser_control_impl("click_text", target="Hotel Sakura", dry_run=True)
        self.assertEqual(dry["status"], "dry_run")
        bad = browser_control_impl("fly_away", dry_run=True)
        self.assertEqual(bad["status"], "error")
        miss = browser_control_impl("click_text", target="", dry_run=True)
        self.assertEqual(miss["status"], "error")

        cfg = SafetyConfig(
            allowed_folders=[PROJECT_ROOT],
            allowed_scripts_dir=PROJECT_ROOT / "scripts",
            dry_run=True,
        )
        reg = ToolRegistry(cfg)
        schemas = build_ollama_tools_schema(reg.get_gemini_tools())
        by_name = {s["function"]["name"]: s["function"] for s in schemas}
        self.assertIn("inspect_screen", by_name)
        self.assertIn("read_webpage", by_name)
        self.assertIn("browser_control", by_name)
        bc_enum = by_name["browser_control"]["parameters"]["properties"]["action"]["enum"]
        self.assertIn("scroll_down", bc_enum)
        self.assertIn("click_text", bc_enum)

    def test_animated_orb_widget_idle_animation_and_sizing(self) -> None:
        from ui.floating_widget import AnimatedOrbWidget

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
            settings.enable_tts_feedback = False
            settings.enable_wake_word = False

            widget = FloatingVoiceWidget(settings=settings, bridge=bridge, log_path=Path(tmp) / "automation.log")
            self.assertIsInstance(widget.orb_label, AnimatedOrbWidget)
            self.assertEqual(widget.size().width(), 56)
            self.assertEqual(widget.size().height(), 56)
            self.assertEqual(widget._root_layout.getContentsMargins(), (0, 0, 0, 0))
            self.assertTrue(widget._anim_timer.isActive())

            # Pastikan render paintEvent berjalan tanpa error di IDLE, LISTENING, THINKING, EXECUTING, CONFIRMING
            for st in (
                WidgetState.IDLE,
                WidgetState.LISTENING,
                WidgetState.THINKING,
                WidgetState.EXECUTING,
                WidgetState.CONFIRMING,
            ):
                widget.set_visual_state(st, "Tes")
                widget._on_anim_tick()
                widget.grab()

            # Buka chat lalu minimize kembali -> Orb 3D harus tergambar penuh di tengah 56x56
            widget.set_chat_open(True)
            widget.set_chat_open(False)
            widget._on_anim_tick()
            img = widget.grab().toImage()
            center = img.pixelColor(28, 28)
            self.assertGreater(center.blue(), 120)

            widget.listener.stop_wake_word_listener()
            widget.listener.stop_hotkey_listener()
            widget.tts.stop()
            widget.close()
            self.assertFalse(widget._anim_timer.isActive())

    def test_same_tab_reuse_and_natural_media_control(self) -> None:
        from unittest.mock import patch

        from tools.media_control import _clean_song_title, control_media_playback
        from tools.pc_control import open_url_impl

        self.assertEqual(_clean_song_title("TULUS - Jatuh Suka (Official Lyric Video)"), "TULUS - Jatuh Suka")

        # Saat open_url_in_same_tab mengembalikan True, webbrowser.open tidak dipanggil (tidak buat tab baru)
        with (
            patch("tools.browser_vision.open_url_in_same_tab", return_value=True) as mock_same,
            patch("tools.pc_control.webbrowser.open") as mock_new_tab,
        ):
            res = open_url_impl("https://example.com", dry_run=False)
        self.assertEqual(res["status"], "success")
        self.assertTrue(res["reused_tab"])
        mock_same.assert_called_once_with("https://example.com")
        mock_new_tab.assert_not_called()

        # Kontrol media mengembalikan kalimat natural Indonesia
        media_res = control_media_playback("play_pause", dry_run=False)
        self.assertEqual(media_res["status"], "success")
        self.assertIn("lagu", media_res["message"].lower())

    def test_non_music_search_rerouted_from_play_music_track_to_search_web(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = SafetyConfig(
                allowed_folders=[Path(tmp)],
                allowed_scripts_dir=PROJECT_ROOT / "scripts",
                dry_run=True,
            )
            reg = ToolRegistry(cfg)

            # Qwen salah panggil play_music_track untuk "cari mobil bekas" -> otomatis dibelokkan ke search_web
            o_responses = iter(
                [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {"function": {"name": "play_music_track", "arguments": {"query": "mobil bekas"}}}
                            ],
                        }
                    },
                    {"message": {"role": "assistant", "content": "Sip, sudah kucarikan mobil bekas di Google."}},
                ]
            )
            o_agent = MozzaAgent(
                reg,
                api_key="",
                brain_provider="ollama",
                ollama_client=lambda *a, **kw: next(o_responses),
                log_file=Path(tmp) / "o.log",
            )
            o_res = o_agent.run_turn("cari mobil bekas")
            self.assertEqual([c.name for c in o_res.tool_calls], ["search_web"])
            self.assertEqual(o_res.tool_calls[0].args, {"query": "mobil bekas"})

            # Gemini salah panggil play_music_track untuk "cari mobil bekas" -> otomatis dibelokkan ke search_web
            g_client = FakeClient(
                [
                    _fc_response("play_music_track", {"query": "mobil bekas"}),
                    _text_response("Sip, ini hasil pencarian mobil bekas."),
                ]
            )
            g_agent = MozzaAgent(reg, client=g_client, log_file=Path(tmp) / "g.log")
            g_res = g_agent.run_turn("cari mobil bekas")
            self.assertEqual([c.name for c in g_res.tool_calls], ["search_web"])
            self.assertEqual(g_res.tool_calls[0].args, {"query": "mobil bekas"})


if __name__ == "__main__":
    unittest.main()
