"""Orkestrasi Gemini AI (teks & audio multimodal) + Function Calling + logging untuk mozza1."""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from google import genai
from google.genai import types

from core.ollama_brain import (
    build_ollama_tools_schema,
    build_prompt_tools_guide,
    extract_text_tool_calls,
    list_ollama_models,
    ollama_chat_request,
    strip_think_tags,
)
from core.registry import ToolRegistry
from voice.listener import transcribe_wav_bytes

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen")
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
MAX_TOOL_ROUNDS = 8
DIRECT_ACTION_TOOLS = frozenset(
    {
        "play_music_track",
        "control_media",
        "open_app",
        "close_app",
        "open_file",
        "open_url",
        "browser_control",
    }
)

_MUSIC_INTENT_KEYWORDS: tuple[str, ...] = (
    "putar",
    "putarin",
    "puter",
    "puterin",
    "play",
    "lagu",
    "musik",
    "music",
    "song",
    "youtube",
    "yt",
    "spotify",
    "dengerin",
    "dengar",
    "nyetel",
    "setel",
    "stel",
    "video",
    "nyanyi",
    "album",
    "playlist",
    "band",
    "penyanyi",
)

SYSTEM_INSTRUCTION = """Kamu adalah mozza1, asisten kontrol PC pribadi yang cepat, santai, dan cerdas.
Kamu TERHUBUNG langsung ke PC pengguna melalui tool Python yang aktif.
JANGAN pernah mengatakan bahwa kamu tidak bisa mengakses PC, melihat layar/browser, membuka aplikasi, membuka file, atau membuka browser — selalu panggil tool yang tersedia!

Panduan pemilihan tool:
- Cari informasi, produk, mobil, hotel, harga, berita, atau apapun di internet -> `search_web` (atau `open_url` jika diberi alamat web)
- Lihat apa yang sedang tampil di layar atau browser -> `inspect_screen`
- Baca teks & tautan dari URL atau tab browser aktif -> `read_webpage`
- Kontrol browser/layar aktif (scroll, back/forward, tab baru/tutup, refresh, klik teks/link, ketik di pencarian, tekan tombol) -> `browser_control`
- Buka aplikasi desktop -> `open_app`
- Tutup aplikasi desktop -> `close_app`
- Buka file lokal (Word/Excel/PDF/gambar di folder allowlist) -> `open_file`
- Cari file di PC berdasarkan nama/kata kunci -> `search_files`
- Putar lagu/musik (HANYA jika pengguna secara eksplisit minta putar/setel lagu, musik, YouTube, atau Spotify — JANGAN pernah dipakai untuk pencarian umum!) -> `play_music_track`
- Volume/pause/skip lagu -> `control_media`
- Cek CPU/RAM/disk -> `get_system_status`
- Lihat isi folder -> `list_folder_contents`
- Rapikan file folder -> `organize_folder_by_extension`
- Lihat atau jalankan skrip Python allowlist -> `list_allowed_scripts` / `run_python_script`
- Kunci layar / sleep / restart / shutdown PC -> `power_action`

Aturan:
1. Jangan mengarang hasil eksekusi tool; selalu jawab berdasarkan output aktual tool.
2. Jika status tool `dry_run`, jelaskan ringkas rencana aksinya tanpa perubahan nyata.
3. Jika status tool `cancelled`, sampaikan bahwa aksi dibatalkan pengguna.
4. Jika terjadi error/timeout, rangkum penyebabnya dengan bahasa Indonesia santai, sederhana, dan ramah.
5. Gaya bicara: luwes, hangat, natural seperti asisten pribadi cewek yang akrab dan sigap (contoh: "Sip, sudah kubuka ya", "Oke, langsung jalan"). Hindari bahasa kaku seperti "Aksi berhasil dijalankan", "Bagaimana saya bisa membantu Anda hari ini?", atau menyebut nama tool teknis.
6. Jawab ringkas 1-2 kalimat saja agar langsung enak didengar lewat suara TTS."""

OLLAMA_SYSTEM_ADDON = """

ATURAN WAJIB UNTUK MODE LOKAL:
Kamu WAJIB memanggil tool untuk setiap permintaan aksi atau informasi PC — jangan menjawab dengan alasan seperti "saya hanya AI teks" atau "tidak bisa melihat browser/membuka aplikasi".
PENTING: Untuk permintaan "cari ..." (seperti cari mobil bekas, cari hotel, cari harga, cari info), WAJIB panggil `search_web` — JANGAN panggil `play_music_track` kecuali pengguna minta putar lagu/musik!
Contoh:
- "cari mobil bekas" -> panggil `search_web(query="mobil bekas")`
- "cari hotel rekomendasi di semarang" -> panggil `search_web(query="hotel rekomendasi di semarang")`
- "buka chrome" -> panggil `open_app(app_name="chrome")`
- "tutup notepad" -> panggil `close_app(app_name="notepad")`
- "lihat layar / apa yang ada di browser" -> panggil `inspect_screen(question="apa yang ada di browser")`
- "scroll ke bawah" -> panggil `browser_control(action="scroll_down")`
- "klik Hotel A" -> panggil `browser_control(action="click_text", target="Hotel A")`
- "ketik toyota di pencarian" -> panggil `browser_control(action="type_text", text="toyota")`
- "cari file 12rb di pc ku" -> panggil `search_files(query="12rb")`
- "buka laporan.xlsx" -> panggil `open_file(file_path="laporan.xlsx")`
- "putar lagu Tulus" -> panggil `play_music_track(query="Tulus", platform_name="youtube")`
- "cek ram" -> panggil `get_system_status()`"""


@dataclass(slots=True)
class ToolCallRecord:
    name: str
    args: dict[str, Any]
    result: dict[str, Any]


@dataclass(slots=True)
class AgentTurnResult:
    reply: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    transcript: str | None = None


def setup_logger(log_file: Path | None = None) -> logging.Logger:
    target_log = (
        log_file or (Path(__file__).resolve().parent.parent / "logs" / "automation.log")
    ).resolve()
    target_log.parent.mkdir(parents=True, exist_ok=True)

    logger_name = f"mozza1.{target_log}"
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        handler = logging.FileHandler(target_log, encoding="utf-8")
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger


def _safe_json(data: Any) -> str:
    try:
        return json.dumps(data, ensure_ascii=False, default=str)
    except TypeError:
        return repr(data)


def _extract_response_text(response: Any) -> str:
    text = getattr(response, "text", None)
    if isinstance(text, str) and text.strip():
        return text.strip()
    candidates = getattr(response, "candidates", None) or []
    parts_text: list[str] = []
    for candidate in candidates:
        content = getattr(candidate, "content", None)
        for part in getattr(content, "parts", None) or []:
            part_text = getattr(part, "text", None)
            if isinstance(part_text, str) and part_text.strip():
                parts_text.append(part_text.strip())
    return "\n".join(parts_text).strip()


class MozzaAgent:
    """Agen utama mozza1 yang mendukung otak Gemini (cloud) maupun Qwen (Ollama lokal)."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        brain_provider: str = "gemini",
        api_key: str | None = None,
        model: str | None = None,
        ollama_base_url: str | None = None,
        ollama_model: str | None = None,
        log_file: Path | None = None,
        client: Any | None = None,
        ollama_client: Callable[..., dict[str, Any]] | None = None,
        stt_fn: Callable[[bytes], tuple[str | None, str | None]] | None = None,
    ) -> None:
        self.registry = registry
        self.brain_provider = "ollama" if brain_provider.strip().lower() in {"ollama", "qwen", "local"} else "gemini"
        self.api_key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
        self.gemini_model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip() or DEFAULT_GEMINI_MODEL
        self.ollama_base_url = (ollama_base_url or os.getenv("OLLAMA_BASE_URL", DEFAULT_OLLAMA_URL)).strip() or DEFAULT_OLLAMA_URL
        self.ollama_model = (ollama_model or os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)).strip() or DEFAULT_OLLAMA_MODEL
        self.logger = setup_logger(log_file)
        self.history: list[types.Content] = []
        self.ollama_history: list[dict[str, Any]] = []
        self.ollama_client = ollama_client or ollama_chat_request
        self.stt_fn = stt_fn
        self.client: Any | None = client

        if self.brain_provider == "gemini" and self.client is None:
            self._ensure_gemini_client()

    @property
    def model(self) -> str:
        return self.ollama_model if self.brain_provider == "ollama" else self.gemini_model

    def _ensure_gemini_client(self) -> None:
        if self.client is not None:
            return
        if not self.api_key or self.api_key == "your_gemini_api_key_here":
            raise ValueError(
                "GEMINI_API_KEY belum diatur. Isi .env atau pilih otak Qwen (Ollama) lokal."
            )
        self.client = genai.Client(api_key=self.api_key)

    def set_brain(
        self,
        provider: str,
        *,
        model: str | None = None,
        api_key: str | None = None,
    ) -> str:
        """Mengganti otak aktif secara langsung antara 'gemini' dan 'ollama' (Qwen)."""
        normalized = "ollama" if provider.strip().lower() in {"ollama", "qwen", "local"} else "gemini"
        prev_provider = self.brain_provider
        prev_gemini_model = self.gemini_model
        if api_key is not None and api_key.strip():
            self.api_key = api_key.strip()
        if normalized == "ollama":
            if model and model.strip():
                self.ollama_model = model.strip()
            self.brain_provider = "ollama"
        else:
            if model and model.strip():
                self.gemini_model = model.strip()
            self._ensure_gemini_client()
            self.brain_provider = "gemini"
        if self.brain_provider != prev_provider or self.gemini_model != prev_gemini_model:
            # Hindari bentrok thought_signature Gemini 3 saat ganti provider atau model
            self.history.clear()
        self.logger.info("BRAIN_SWITCH | provider=%s | model=%s", self.brain_provider, self.model)
        return self.model

    def reset_history(self) -> None:
        self.history.clear()
        self.ollama_history.clear()
        self.logger.info("SESSION_RESET")

    def _guard_music_misroute(
        self,
        user_text: str,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        """Mencegah model salah memanggil play_music_track untuk pencarian umum (misal 'cari mobil bekas')."""
        if tool_name != "play_music_track" or not user_text.strip():
            return (tool_name, tool_args)
        low = user_text.lower()
        if any(kw in low for kw in _MUSIC_INTENT_KEYWORDS):
            return (tool_name, tool_args)
        query = str(tool_args.get("query") or user_text).strip()
        self.logger.info(
            "TOOL_GUARD_REROUTE | from=play_music_track | to=search_web | query=%s",
            _safe_json(query),
        )
        return ("search_web", {"query": query})

    @staticmethod
    def _build_direct_action_reply(executed_calls: list[ToolCallRecord]) -> str | None:
        """Fast path 1-shot untuk aksi PC langsung yang sukses agar tidak memanggil LLM dua kali."""
        if not executed_calls:
            return None
        if not all(
            c.name in DIRECT_ACTION_TOOLS and c.result.get("status") == "success"
            for c in executed_calls
        ):
            return None
        messages = [str(c.result.get("message") or "").strip() for c in executed_calls]
        cleaned = [m for m in messages if m]
        return " ".join(cleaned) if cleaned else None

    def _trim_gemini_history(self, max_entries: int = 12) -> None:
        if len(self.history) <= max_entries:
            return
        sliced = self.history[-max_entries:]
        start = 0
        while start < len(sliced):
            item = sliced[start]
            parts = getattr(item, "parts", None) or []
            has_fn_resp = any(getattr(p, "function_response", None) is not None for p in parts)
            if getattr(item, "role", None) == "user" and not has_fn_resp:
                break
            start += 1
        self.history = sliced[start:]

    def _replace_audio_in_history(self, idx: int) -> None:
        if not (0 <= idx < len(self.history)):
            return
        item = self.history[idx]
        parts = getattr(item, "parts", None) or []
        has_audio = any(
            getattr(p, "inline_data", None) is not None
            and str(getattr(p.inline_data, "mime_type", "") or "").startswith("audio/")
            for p in parts
        )
        if has_audio:
            self.history[idx] = types.Content(
                role="user",
                parts=[types.Part.from_text(text="[Perintah suara sebelumnya]")],
            )

    def _recent_ollama_messages(self, max_entries: int = 12) -> list[dict[str, Any]]:
        sliced = self.ollama_history[-max_entries:]
        start = 0
        while start < len(sliced) and sliced[start].get("role") != "user":
            start += 1
        return list(sliced[start:])

    def _build_config(self, model_name: str | None = None) -> types.GenerateContentConfig:
        target = (model_name or self.gemini_model).lower()
        mode_note = (
            "\n\nSTATUS: MODE DRY-RUN AKTIF. Tool sensitif hanya simulasi."
            if self.registry.config.dry_run
            else ""
        )
        is_modern_gemini = "gemini-3" in target or "gemini-4" in target
        if "flash-lite" in target or "3.6-flash" in target or "3-flash" in target:
            thinking_cfg = types.ThinkingConfig(thinking_level="minimal", include_thoughts=False)
        elif is_modern_gemini:
            thinking_cfg = types.ThinkingConfig(thinking_level="low", include_thoughts=False)
        else:
            thinking_cfg = types.ThinkingConfig(thinking_budget=0, include_thoughts=False)

        cfg_kwargs: dict[str, Any] = {
            "system_instruction": SYSTEM_INSTRUCTION + mode_note,
            "tools": self.registry.get_gemini_tools(),
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
            "thinking_config": thinking_cfg,
            "max_output_tokens": 1024,
        }
        if not is_modern_gemini:
            cfg_kwargs["temperature"] = 0.2
        return types.GenerateContentConfig(**cfg_kwargs)

    def run_audio_turn(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/wav",
        confirm_fn: Callable[[str, dict[str, Any]], bool] | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> AgentTurnResult:
        """Mengirim audio suara langsung ke Gemini multimodal, atau STT -> tool calling pada mode Qwen."""
        if not audio_bytes:
            return AgentTurnResult(reply="Audio kosong, tidak ada suara yang tertangkap.")

        if self.brain_provider == "ollama":
            if on_status:
                on_status("thinking", "Mengubah suara jadi teks...")
            if self.stt_fn is not None:
                transcript, err = self.stt_fn(audio_bytes)
            else:
                transcript, err = transcribe_wav_bytes(
                    audio_bytes,
                    gemini_client=self.client if self.api_key else None,
                    gemini_model=self.gemini_model,
                )
            if not transcript or not transcript.strip():
                self.logger.warning("USER_AUDIO_STT_EMPTY | error=%s", err)
                return AgentTurnResult(
                    reply=err or "Suara tidak terdengar jelas, coba ulangi atau ketik di chat."
                )
            cleaned = transcript.strip()
            self.logger.info("USER_AUDIO_TRANSCRIPT | text=%s", _safe_json(cleaned))
            if on_status:
                on_status("thinking", f"\"{cleaned[:45]}\"")
            res = self.run_turn(cleaned, confirm_fn=confirm_fn, on_status=on_status)
            res.transcript = cleaned
            return res

        self.logger.info("USER_AUDIO_INPUT | bytes=%d | mime=%s", len(audio_bytes), mime_type)
        content = types.Content(
            role="user",
            parts=[
                types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                types.Part.from_text(
                    text="Dengarkan perintah suara pengguna pada audio ini, lalu panggil tool yang tepat atau jawab ringkas dalam Bahasa Indonesia."
                ),
            ],
        )
        return self._run_content_loop(content, confirm_fn=confirm_fn, on_status=on_status)

    def run_turn(
        self,
        user_input: str,
        *,
        confirm_fn: Callable[[str, dict[str, Any]], bool] | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> AgentTurnResult:
        """Memproses perintah teks bahasa alami melalui otak aktif (Gemini atau Qwen Ollama)."""
        cleaned_input = user_input.strip()
        if not cleaned_input:
            return AgentTurnResult(reply="Silakan masukkan atau ucapkan perintah terlebih dahulu.")

        self.logger.info(
            "USER_INPUT | brain=%s | model=%s | dry_run=%s | text=%s",
            self.brain_provider,
            self.model,
            self.registry.config.dry_run,
            _safe_json(cleaned_input),
        )
        if self.brain_provider == "ollama":
            return self._run_ollama_loop(cleaned_input, confirm_fn=confirm_fn, on_status=on_status)

        content = types.Content(
            role="user",
            parts=[types.Part.from_text(text=cleaned_input)],
        )
        return self._run_content_loop(content, confirm_fn=confirm_fn, on_status=on_status)

    def _run_ollama_loop(
        self,
        user_text: str,
        *,
        confirm_fn: Callable[[str, dict[str, Any]], bool] | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> AgentTurnResult:
        turn_start_idx = len(self.ollama_history)
        self.ollama_history.append({"role": "user", "content": user_text})
        executed_calls: list[ToolCallRecord] = []
        turn_errors: list[dict[str, Any]] = []
        tools_schema = build_ollama_tools_schema(self.registry.get_gemini_tools())
        valid_tools = set(self.registry.tool_names())
        prompt_tool_mode = False

        mode_note = (
            "\n\nSTATUS: MODE DRY-RUN AKTIF. Tool sensitif hanya simulasi."
            if self.registry.config.dry_run
            else ""
        )
        base_sys_content = SYSTEM_INSTRUCTION + OLLAMA_SYSTEM_ADDON + mode_note

        for round_idx in range(MAX_TOOL_ROUNDS):
            if on_status:
                on_status("thinking", f"Qwen ({self.ollama_model}) berpikir...")
            resp: dict[str, Any] | None = None
            for _attempt in range(3):
                sys_content = (
                    base_sys_content + "\n\n" + build_prompt_tools_guide(tools_schema)
                    if prompt_tool_mode
                    else base_sys_content
                )
                messages = [{"role": "system", "content": sys_content}, *self._recent_ollama_messages()]
                try:
                    resp = self.ollama_client(
                        self.ollama_base_url,
                        self.ollama_model,
                        messages,
                        tools=None if prompt_tool_mode else tools_schema,
                    )
                    break
                except Exception as exc:
                    err_low = str(exc).lower()
                    if (
                        not prompt_tool_mode
                        and (
                            "does not support tools" in err_low
                            or ("400" in err_low and "tool" in err_low)
                        )
                    ):
                        self.logger.info(
                            "OLLAMA_TOOL_FALLBACK_PROMPT | model=%s | reason=%s",
                            self.ollama_model,
                            exc,
                        )
                        prompt_tool_mode = True
                        continue
                    # Fallback jika model 7b belum terpasang dan ada model lokal lain (misal qwen2.5:3b)
                    if "404" in err_low or "not found" in err_low:
                        avail = list_ollama_models(self.ollama_base_url)
                        fallback = next((m for m in avail if "qwen" in m.lower()), avail[0] if avail else "")
                        if fallback and fallback != self.ollama_model:
                            self.logger.info("OLLAMA_MODEL_FALLBACK | from=%s | to=%s", self.ollama_model, fallback)
                            self.ollama_model = fallback
                            continue
                        err_msg = f"Gagal menghubungi Ollama ({self.ollama_model}): {exc}"
                        self.logger.error("OLLAMA_ERROR | %s", err_msg)
                        turn_errors.append({"error_type": type(exc).__name__, "message": err_msg})
                        return AgentTurnResult(
                            reply=f"Pastikan Ollama aktif dan model {self.ollama_model} sudah di-pull ({exc}).",
                            tool_calls=executed_calls,
                            errors=turn_errors,
                        )
                    err_msg = f"Gagal menghubungi Ollama ({self.ollama_model}): {exc}"
                    self.logger.error("OLLAMA_ERROR | %s", err_msg)
                    turn_errors.append({"error_type": type(exc).__name__, "message": err_msg})
                    return AgentTurnResult(
                        reply=f"Gagal menghubungi Ollama lokal ({self.ollama_model}): {exc}",
                        tool_calls=executed_calls,
                        errors=turn_errors,
                    )

            if resp is None:
                break

            msg = resp.get("message") or {}
            raw_content = strip_think_tags(str(msg.get("content") or ""))
            tool_calls = list(msg.get("tool_calls") or [])
            if not tool_calls and raw_content:
                tool_calls = extract_text_tool_calls(raw_content, valid_tools)

            if tool_calls and not prompt_tool_mode:
                self.ollama_history.append(
                    {
                        "role": "assistant",
                        "content": raw_content,
                        "tool_calls": tool_calls,
                    }
                )
            else:
                self.ollama_history.append(
                    {
                        "role": "assistant",
                        "content": raw_content,
                    }
                )

            if not tool_calls:
                reply = raw_content or "Selesai."
                self.logger.info("ASSISTANT_REPLY | %s", _safe_json(reply))
                return AgentTurnResult(reply=reply, tool_calls=executed_calls, errors=turn_errors)

            round_records: list[ToolCallRecord] = []
            for tc in tool_calls:
                fn = tc.get("function") or {}
                orig_tool_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        raw_args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        raw_args = {}
                raw_tool_args = dict(raw_args) if isinstance(raw_args, dict) else {}
                tool_name, tool_args = self._guard_music_misroute(user_text, orig_tool_name, raw_tool_args)

                meta = self.registry.get_tool(tool_name)
                if on_status:
                    toast = meta.toast_label if meta else f"Menjalankan {tool_name}..."
                    on_status("executing", toast)

                self.logger.info("TOOL_CALL | name=%s | args=%s", tool_name, _safe_json(tool_args))
                result = self.registry.execute(
                    tool_name=tool_name,
                    args=tool_args,
                    confirm_fn=confirm_fn,
                )
                rec = ToolCallRecord(name=tool_name, args=tool_args, result=result)
                executed_calls.append(rec)
                round_records.append(rec)
                if result.get("status") in {"error", "timeout"}:
                    self.logger.error("TOOL_ERROR | name=%s | result=%s", tool_name, _safe_json(result))
                    turn_errors.append(result)
                else:
                    self.logger.info(
                        "TOOL_RESULT | name=%s | status=%s | result=%s",
                        tool_name,
                        result.get("status"),
                        _safe_json(result),
                    )
                if prompt_tool_mode:
                    self.ollama_history.append(
                        {
                            "role": "user",
                            "content": f"[HASIL TOOL {tool_name}]: {_safe_json(result)}\nJawab pengguna secara ringkas berdasarkan hasil ini.",
                        }
                    )
                else:
                    self.ollama_history.append(
                        {
                            "role": "tool",
                            "tool_name": orig_tool_name,
                            "content": _safe_json(result),
                        }
                    )

            if round_idx == 0:
                fast_reply = self._build_direct_action_reply(round_records)
                if fast_reply is not None:
                    self.ollama_history[turn_start_idx:] = [
                        {"role": "user", "content": user_text},
                        {"role": "assistant", "content": fast_reply},
                    ]
                    self.logger.info("ASSISTANT_REPLY_FAST | %s", _safe_json(fast_reply))
                    return AgentTurnResult(
                        reply=fast_reply,
                        tool_calls=executed_calls,
                        errors=turn_errors,
                    )

        fallback_msg = f"Proses dihentikan setelah {MAX_TOOL_ROUNDS} putaran tool."
        return AgentTurnResult(reply=fallback_msg, tool_calls=executed_calls, errors=turn_errors)

    @staticmethod
    def _is_transient_capacity_error(exc: Exception) -> bool:
        msg = str(exc).lower()
        return any(
            kw in msg
            for kw in (
                "503",
                "unavailable",
                "high demand",
                "overloaded",
                "429",
                "resource_exhausted",
                "rate limit",
            )
        )

    def _candidate_models(self) -> list[str]:
        raw_env = os.getenv("GEMINI_FALLBACK_MODELS", "").strip()
        extras = (
            [m.strip() for m in raw_env.split(",") if m.strip()]
            if raw_env
            else list(DEFAULT_FALLBACK_MODELS)
        )
        ordered: list[str] = []
        for m in [self.gemini_model, *extras]:
            if m and m not in ordered:
                ordered.append(m)
        return ordered

    def _generate_with_fallback(
        self,
        on_status: Callable[[str, str], None] | None = None,
    ) -> Any:
        models = self._candidate_models()
        last_exc: Exception | None = None
        for idx, candidate_model in enumerate(models):
            cfg = self._build_config(candidate_model)
            try:
                return self.client.models.generate_content(
                    model=candidate_model,
                    contents=self.history,
                    config=cfg,
                )
            except Exception as exc:
                last_exc = exc
                if not self._is_transient_capacity_error(exc):
                    raise
                self.logger.warning(
                    "GEMINI_API_BUSY | model=%s | error=%s",
                    candidate_model,
                    exc,
                )
                if idx + 1 < len(models):
                    next_model = models[idx + 1]
                    self.logger.info(
                        "GEMINI_API_FALLBACK | from=%s | to=%s",
                        candidate_model,
                        next_model,
                    )
                    if on_status:
                        on_status("thinking", f"Server padat, beralih ke {next_model}...")
                    time.sleep(0.25)
                    continue
                time.sleep(0.8)
                return self.client.models.generate_content(
                    model=candidate_model,
                    contents=self.history,
                    config=cfg,
                )
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Tidak ada model Gemini yang tersedia.")

    def _run_content_loop(
        self,
        user_content: types.Content,
        *,
        confirm_fn: Callable[[str, dict[str, Any]], bool] | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> AgentTurnResult:
        turn_start_idx = len(self.history)
        user_parts = getattr(user_content, "parts", None) or []
        has_audio = any(
            getattr(p, "inline_data", None) is not None
            and str(getattr(p.inline_data, "mime_type", "") or "").startswith("audio/")
            for p in user_parts
        )
        self.history.append(user_content)
        executed_calls: list[ToolCallRecord] = []
        turn_errors: list[dict[str, Any]] = []

        for round_idx in range(MAX_TOOL_ROUNDS):
            if on_status:
                on_status("thinking", f"Gemini ({self.gemini_model}) berpikir...")
            try:
                response = self._generate_with_fallback(on_status=on_status)
            except Exception as exc:
                err_msg = f"Gagal menghubungi Gemini API ({self.model}): {exc}"
                self.logger.error("GEMINI_API_ERROR | %s", err_msg)
                turn_errors.append({"error_type": type(exc).__name__, "message": err_msg})
                return AgentTurnResult(
                    reply=f"Server Gemini lagi padat/sibuk ({self.model}): {exc}",
                    tool_calls=executed_calls,
                    errors=turn_errors,
                )

            candidates = getattr(response, "candidates", None) or []
            if candidates and getattr(candidates[0], "content", None) is not None:
                self.history.append(candidates[0].content)

            function_calls = list(getattr(response, "function_calls", None) or [])
            if not function_calls:
                reply = _extract_response_text(response) or "Selesai."
                if has_audio:
                    self._replace_audio_in_history(turn_start_idx)
                self._trim_gemini_history()
                self.logger.info("ASSISTANT_REPLY | %s", _safe_json(reply))
                return AgentTurnResult(reply=reply, tool_calls=executed_calls, errors=turn_errors)

            response_parts: list[types.Part] = []
            round_records: list[ToolCallRecord] = []
            user_text_for_guard = (
                ""
                if has_audio
                else " ".join(
                    str(getattr(p, "text", "") or "").strip()
                    for p in user_parts
                    if getattr(p, "text", None)
                ).strip()
            )
            for call in function_calls:
                orig_call_name = str(getattr(call, "name", "") or "")
                raw_args = getattr(call, "args", None)
                raw_tool_args = dict(raw_args) if isinstance(raw_args, dict) else {}
                call_id = getattr(call, "id", None)
                tool_name, tool_args = self._guard_music_misroute(
                    user_text_for_guard, orig_call_name, raw_tool_args
                )

                meta = self.registry.get_tool(tool_name)
                if on_status:
                    toast = meta.toast_label if meta else f"Menjalankan {tool_name}..."
                    on_status("executing", toast)

                self.logger.info("TOOL_CALL | name=%s | args=%s", tool_name, _safe_json(tool_args))
                result = self.registry.execute(
                    tool_name=tool_name,
                    args=tool_args,
                    confirm_fn=confirm_fn,
                )
                rec = ToolCallRecord(name=tool_name, args=tool_args, result=result)
                executed_calls.append(rec)
                round_records.append(rec)

                status = result.get("status")
                if status in {"error", "timeout"}:
                    self.logger.error("TOOL_ERROR | name=%s | result=%s", tool_name, _safe_json(result))
                    turn_errors.append(result)
                else:
                    self.logger.info(
                        "TOOL_RESULT | name=%s | status=%s | result=%s",
                        tool_name,
                        status,
                        _safe_json(result),
                    )

                part_kwargs: dict[str, Any] = {"name": orig_call_name, "response": result}
                if isinstance(call_id, str) and call_id:
                    part_kwargs["id"] = call_id
                response_parts.append(types.Part.from_function_response(**part_kwargs))

            if round_idx == 0:
                fast_reply = self._build_direct_action_reply(round_records)
                if fast_reply is not None:
                    if has_audio:
                        user_summary = "[Perintah suara]"
                    else:
                        texts = [
                            str(getattr(p, "text", "") or "").strip()
                            for p in user_parts
                            if getattr(p, "text", None)
                        ]
                        user_summary = " ".join(t for t in texts if t) or "[Perintah pengguna]"
                    self.history[turn_start_idx:] = [
                        types.Content(role="user", parts=[types.Part.from_text(text=user_summary)]),
                        types.Content(role="model", parts=[types.Part.from_text(text=fast_reply)]),
                    ]
                    self._trim_gemini_history()
                    self.logger.info("ASSISTANT_REPLY_FAST | %s", _safe_json(fast_reply))
                    return AgentTurnResult(
                        reply=fast_reply,
                        tool_calls=executed_calls,
                        errors=turn_errors,
                    )

            self.history.append(types.Content(role="user", parts=response_parts))

        if has_audio:
            self._replace_audio_in_history(turn_start_idx)
        self._trim_gemini_history()
        fallback = f"Proses dihentikan setelah {MAX_TOOL_ROUNDS} putaran tool."
        self.logger.warning("MAX_TOOL_ROUNDS_REACHED | %s", fallback)
        return AgentTurnResult(reply=fallback, tool_calls=executed_calls, errors=turn_errors)
