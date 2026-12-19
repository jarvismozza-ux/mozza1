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
    list_ollama_models,
    ollama_chat_request,
)
from core.registry import ToolRegistry

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-4-hydrogen")
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen2.5:7b"
MAX_TOOL_ROUNDS = 8

SYSTEM_INSTRUCTION = """Kamu adalah mozza1, asisten kontrol PC pribadi yang cepat, santai, dan cerdas.
Tugasmu adalah memahami perintah suara atau teks pengguna (Bahasa Indonesia sehari-hari maupun formal),
lalu memanggil tool Python yang tepat menggunakan Function Calling.

Panduan pemilihan tool:
- Putar lagu/musik -> `play_music_track`
- Volume/pause/skip lagu -> `control_media`
- Buka aplikasi desktop -> `open_app`
- Cari di web / buka URL -> `search_web` atau `open_url`
- Cek CPU/RAM/disk -> `get_system_status`
- Lihat isi folder -> `list_folder_contents`
- Rapikan file folder -> `organize_folder_by_extension`
- Lihat atau jalankan skrip Python allowlist -> `list_allowed_scripts` / `run_python_script`
- Kunci layar / sleep / restart / shutdown PC -> `power_action`

Aturan:
1. Jangan mengarang hasil eksekusi tool; selalu jawab berdasarkan output aktual tool.
2. Jika status tool `dry_run`, jelaskan ringkas rencana aksinya tanpa perubahan nyata.
3. Jika status tool `cancelled`, sampaikan bahwa aksi dibatalkan pengguna.
4. Jika terjadi error/timeout, rangkum penyebabnya dengan bahasa Indonesia sederhana dan ramah.
5. Jawab ringkas 1-3 kalimat agar enak dibaca di toast widget maupun didengar lewat suara TTS."""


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
        self.logger.info("BRAIN_SWITCH | provider=%s | model=%s", self.brain_provider, self.model)
        return self.model

    def reset_history(self) -> None:
        self.history.clear()
        self.ollama_history.clear()
        self.logger.info("SESSION_RESET")

    def _build_config(self, model_name: str | None = None) -> types.GenerateContentConfig:
        target = (model_name or self.gemini_model).lower()
        mode_note = (
            "\n\nSTATUS: MODE DRY-RUN AKTIF. Tool sensitif hanya simulasi."
            if self.registry.config.dry_run
            else ""
        )
        if "gemini-4" in target:
            thinking_cfg = types.ThinkingConfig(thinking_level="low", include_thoughts=False)
        else:
            thinking_cfg = types.ThinkingConfig(thinking_budget=0, include_thoughts=False)

        return types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION + mode_note,
            tools=self.registry.get_gemini_tools(),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=thinking_cfg,
            temperature=0.2,
            max_output_tokens=320,
        )

    def run_audio_turn(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/wav",
        confirm_fn: Callable[[str, dict[str, Any]], bool] | None = None,
        on_status: Callable[[str, str], None] | None = None,
    ) -> AgentTurnResult:
        """Mengirim audio suara langsung ke Gemini multimodal (atau beri info jika mode Qwen tanpa STT lokal)."""
        if not audio_bytes:
            return AgentTurnResult(reply="Audio kosong, tidak ada suara yang tertangkap.")

        if self.brain_provider == "ollama":
            return AgentTurnResult(
                reply=(
                    "Mode otak Qwen (Ollama) aktif: kirim perintah lewat ketik di chat, "
                    "aktifkan VOICE_STT_MODE=faster_whisper untuk suara lokal, atau ganti otak ke Gemini untuk audio langsung."
                )
            )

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
        self.ollama_history.append({"role": "user", "content": user_text})
        executed_calls: list[ToolCallRecord] = []
        turn_errors: list[dict[str, Any]] = []
        tools_schema = build_ollama_tools_schema(self.registry.get_gemini_tools())

        mode_note = (
            "\n\nSTATUS: MODE DRY-RUN AKTIF. Tool sensitif hanya simulasi."
            if self.registry.config.dry_run
            else ""
        )
        sys_msg = {"role": "system", "content": SYSTEM_INSTRUCTION + mode_note}

        for _ in range(MAX_TOOL_ROUNDS):
            if on_status:
                on_status("thinking", f"Qwen ({self.ollama_model}) berpikir...")
            messages = [sys_msg, *self.ollama_history[-12:]]
            try:
                resp = self.ollama_client(
                    self.ollama_base_url,
                    self.ollama_model,
                    messages,
                    tools=tools_schema,
                )
            except Exception as exc:
                # Fallback jika model 7b belum terpasang dan ada model lokal lain (misal qwen2.5:3b)
                if "404" in str(exc) or "not found" in str(exc).lower():
                    avail = list_ollama_models(self.ollama_base_url)
                    fallback = next((m for m in avail if "qwen" in m.lower()), avail[0] if avail else "")
                    if fallback and fallback != self.ollama_model:
                        self.logger.info("OLLAMA_MODEL_FALLBACK | from=%s | to=%s", self.ollama_model, fallback)
                        self.ollama_model = fallback
                        resp = self.ollama_client(
                            self.ollama_base_url,
                            self.ollama_model,
                            messages,
                            tools=tools_schema,
                        )
                    else:
                        err_msg = f"Gagal menghubungi Ollama ({self.ollama_model}): {exc}"
                        self.logger.error("OLLAMA_ERROR | %s", err_msg)
                        turn_errors.append({"error_type": type(exc).__name__, "message": err_msg})
                        return AgentTurnResult(
                            reply=f"Pastikan Ollama aktif dan model {self.ollama_model} sudah di-pull ({exc}).",
                            tool_calls=executed_calls,
                            errors=turn_errors,
                        )
                else:
                    err_msg = f"Gagal menghubungi Ollama ({self.ollama_model}): {exc}"
                    self.logger.error("OLLAMA_ERROR | %s", err_msg)
                    turn_errors.append({"error_type": type(exc).__name__, "message": err_msg})
                    return AgentTurnResult(
                        reply=f"Gagal menghubungi Ollama lokal ({self.ollama_model}): {exc}",
                        tool_calls=executed_calls,
                        errors=turn_errors,
                    )

            msg = resp.get("message") or {}
            tool_calls = msg.get("tool_calls") or []
            self.ollama_history.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    **({"tool_calls": tool_calls} if tool_calls else {}),
                }
            )

            if not tool_calls:
                reply = str(msg.get("content") or "").strip() or "Selesai."
                self.logger.info("ASSISTANT_REPLY | %s", _safe_json(reply))
                return AgentTurnResult(reply=reply, tool_calls=executed_calls, errors=turn_errors)

            for tc in tool_calls:
                fn = tc.get("function") or {}
                tool_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments")
                if isinstance(raw_args, str):
                    try:
                        raw_args = json.loads(raw_args)
                    except json.JSONDecodeError:
                        raw_args = {}
                tool_args = dict(raw_args) if isinstance(raw_args, dict) else {}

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
                executed_calls.append(ToolCallRecord(name=tool_name, args=tool_args, result=result))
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
                self.ollama_history.append(
                    {
                        "role": "tool",
                        "content": _safe_json(result),
                    }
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
        self.history.append(user_content)
        executed_calls: list[ToolCallRecord] = []
        turn_errors: list[dict[str, Any]] = []

        for _ in range(MAX_TOOL_ROUNDS):
            if on_status:
                on_status("thinking", "Gemini sedang berpikir...")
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
                self.logger.info("ASSISTANT_REPLY | %s", _safe_json(reply))
                return AgentTurnResult(reply=reply, tool_calls=executed_calls, errors=turn_errors)

            response_parts: list[types.Part] = []
            for call in function_calls:
                tool_name = str(getattr(call, "name", "") or "")
                raw_args = getattr(call, "args", None)
                tool_args = dict(raw_args) if isinstance(raw_args, dict) else {}
                call_id = getattr(call, "id", None)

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
                executed_calls.append(ToolCallRecord(name=tool_name, args=tool_args, result=result))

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

                part_kwargs: dict[str, Any] = {"name": tool_name, "response": result}
                if isinstance(call_id, str) and call_id:
                    part_kwargs["id"] = call_id
                response_parts.append(types.Part.from_function_response(**part_kwargs))

            self.history.append(types.Content(role="user", parts=response_parts))

        fallback = f"Proses dihentikan setelah {MAX_TOOL_ROUNDS} putaran tool."
        self.logger.warning("MAX_TOOL_ROUNDS_REACHED | %s", fallback)
        return AgentTurnResult(reply=fallback, tool_calls=executed_calls, errors=turn_errors)
