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

from core.registry import ToolRegistry

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-4-hydrogen")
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
    """Agen Gemini utama mozza1 yang mendukung teks, audio multimodal, dan Function Calling."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        api_key: str | None = None,
        model: str | None = None,
        log_file: Path | None = None,
        client: Any | None = None,
    ) -> None:
        self.registry = registry
        self.model = (model or os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)).strip() or DEFAULT_GEMINI_MODEL
        self.logger = setup_logger(log_file)
        self.history: list[types.Content] = []

        if client is not None:
            self.client = client
        else:
            resolved_key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
            if not resolved_key or resolved_key == "your_gemini_api_key_here":
                raise ValueError(
                    "GEMINI_API_KEY belum diatur. Salin .env.example menjadi .env lalu isi API key Anda."
                )
            self.client = genai.Client(api_key=resolved_key)

    def reset_history(self) -> None:
        self.history.clear()
        self.logger.info("SESSION_RESET")

    def _build_config(self, model_name: str | None = None) -> types.GenerateContentConfig:
        target = (model_name or self.model).lower()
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
        """Mengirim audio suara langsung ke Gemini multimodal untuk dipahami dan dieksekusi."""
        if not audio_bytes:
            return AgentTurnResult(reply="Audio kosong, tidak ada suara yang tertangkap.")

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
        """Memproses perintah teks bahasa alami melalui Gemini Function Calling."""
        cleaned_input = user_input.strip()
        if not cleaned_input:
            return AgentTurnResult(reply="Silakan masukkan atau ucapkan perintah terlebih dahulu.")

        self.logger.info(
            "USER_INPUT | dry_run=%s | text=%s",
            self.registry.config.dry_run,
            _safe_json(cleaned_input),
        )
        content = types.Content(
            role="user",
            parts=[types.Part.from_text(text=cleaned_input)],
        )
        return self._run_content_loop(content, confirm_fn=confirm_fn, on_status=on_status)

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
        for m in [self.model, *extras]:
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
