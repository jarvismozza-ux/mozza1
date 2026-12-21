"""Klien Ollama lokal (Qwen) dengan dukungan native Function Calling dari ToolRegistry."""

from __future__ import annotations

import inspect
import json
import re
import urllib.error
import urllib.request
from typing import Any, Callable

PARAM_ENUMS: dict[tuple[str, str], list[str]] = {
    ("control_media", "action"): [
        "play_pause",
        "next",
        "previous",
        "volume_up",
        "volume_down",
        "mute",
    ],
    ("power_action", "action"): ["lock", "sleep", "restart", "shutdown"],
    ("play_music_track", "platform_name"): ["youtube", "spotify"],
    ("browser_control", "action"): [
        "scroll_down",
        "scroll_up",
        "back",
        "forward",
        "new_tab",
        "close_tab",
        "refresh",
        "click_text",
        "type_text",
        "press_key",
    ],
}

_THINK_MODELS = ("qwen3", "deepseek-r1", "qwq")
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK_RE = re.compile(r"<think>.*$", re.DOTALL | re.IGNORECASE)
_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL | re.IGNORECASE)
_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def check_ollama_online(base_url: str = "http://127.0.0.1:11434", timeout: float = 2.0) -> bool:
    """Memeriksa apakah server Ollama lokal sedang aktif."""
    clean = base_url.rstrip("/")
    try:
        req = urllib.request.Request(f"{clean}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def list_ollama_models(base_url: str = "http://127.0.0.1:11434", timeout: float = 2.5) -> list[str]:
    """Mengambil daftar model yang tersedia di Ollama lokal."""
    clean = base_url.rstrip("/")
    try:
        req = urllib.request.Request(f"{clean}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [str(m.get("name", "")) for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []


def _python_type_to_json_type(annotation: Any) -> dict[str, Any]:
    raw = str(annotation).lower()
    if "bool" in raw:
        return {"type": "boolean"}
    if "int" in raw:
        return {"type": "integer"}
    if "float" in raw:
        return {"type": "number"}
    if "list" in raw:
        return {"type": "array", "items": {"type": "string"}}
    return {"type": "string"}


def _extract_summary_and_args(doc: str) -> tuple[str, dict[str, str]]:
    """Memisahkan deskripsi utama dan deskripsi tiap parameter dari docstring bergaya Google."""
    lines = doc.splitlines()
    summary_lines: list[str] = []
    arg_docs: dict[str, str] = {}
    section: str | None = None
    current_arg: str | None = None

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if low in {"args:", "arguments:", "parameters:"}:
            section = "args"
            current_arg = None
            continue
        if low in {"returns:", "return:", "raises:", "examples:", "example:"}:
            section = "other"
            current_arg = None
            continue

        if section is None:
            summary_lines.append(stripped)
        elif section == "args":
            if ":" in stripped and (raw_line.startswith(" ") or raw_line.startswith("\t")):
                name_part, desc_part = stripped.split(":", 1)
                candidate = name_part.strip().split()[0].rstrip(",")
                if candidate.isidentifier():
                    current_arg = candidate
                    arg_docs[current_arg] = desc_part.strip()
                    continue
            if current_arg is not None:
                arg_docs[current_arg] = f"{arg_docs[current_arg]} {stripped}".strip()

    summary = " ".join(summary_lines).strip()
    if len(summary) > 260:
        summary = summary[:257].rstrip() + "..."
    return summary, arg_docs


def build_ollama_tools_schema(callables: list[Callable[..., Any]]) -> list[dict[str, Any]]:
    """Mengubah fungsi Python bertipe & ber-docstring menjadi format tools OpenAI/Ollama lengkap."""
    schemas: list[dict[str, Any]] = []
    for fn in callables:
        sig = inspect.signature(fn)
        doc = inspect.getdoc(fn) or fn.__name__
        summary, arg_docs = _extract_summary_and_args(doc)
        if not summary:
            summary = fn.__name__

        properties: dict[str, Any] = {}
        required: list[str] = []
        for param_name, param in sig.parameters.items():
            prop = _python_type_to_json_type(param.annotation)
            prop["description"] = arg_docs.get(param_name, param_name)
            enum_vals = PARAM_ENUMS.get((fn.__name__, param_name))
            if enum_vals:
                prop["enum"] = list(enum_vals)
            properties[param_name] = prop
            if param.default is inspect.Parameter.empty:
                required.append(param_name)

        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": fn.__name__,
                    "description": summary,
                    "parameters": {
                        "type": "object",
                        "properties": properties,
                        "required": required,
                    },
                },
            }
        )
    return schemas


def strip_think_tags(text: str) -> str:
    """Menghapus blok <think>...</think> (termasuk yang tidak tertutup) dari output model reasoning."""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned.strip()


def _normalize_tool_call_obj(item: Any, valid_tool_names: set[str]) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    if isinstance(item.get("function"), dict):
        item = item["function"]
    name = str(item.get("name") or "").strip()
    if name not in valid_tool_names:
        return None
    raw_args = item.get("arguments")
    if raw_args is None:
        raw_args = item.get("parameters")
    if isinstance(raw_args, str):
        try:
            raw_args = json.loads(raw_args)
        except json.JSONDecodeError:
            raw_args = {}
    args_dict = dict(raw_args) if isinstance(raw_args, dict) else {}
    return {"function": {"name": name, "arguments": args_dict}}


def _collect_calls_from_parsed(parsed: Any, valid_tool_names: set[str]) -> list[dict[str, Any]]:
    items = parsed if isinstance(parsed, list) else [parsed]
    calls: list[dict[str, Any]] = []
    for item in items:
        normalized = _normalize_tool_call_obj(item, valid_tool_names)
        if normalized is not None:
            calls.append(normalized)
    return calls


def extract_text_tool_calls(text: str, valid_tool_names: set[str]) -> list[dict[str, Any]]:
    """Mengekstrak tool call dari teks (<tool_call>, blok JSON berpagar, atau objek JSON mentah)."""
    cleaned = strip_think_tags(text)
    if not cleaned or not valid_tool_names:
        return []

    found: list[dict[str, Any]] = []

    # 1) Tag <tool_call>...</tool_call>
    for match in _TOOL_CALL_TAG_RE.finditer(cleaned):
        blob = match.group(1).strip()
        try:
            parsed = json.loads(blob)
        except json.JSONDecodeError:
            continue
        found.extend(_collect_calls_from_parsed(parsed, valid_tool_names))
    if found:
        return found

    # 2) Blok markdown ```json ... ```
    for match in _FENCED_BLOCK_RE.finditer(cleaned):
        blob = match.group(1).strip()
        try:
            parsed = json.loads(blob)
        except json.JSONDecodeError:
            continue
        found.extend(_collect_calls_from_parsed(parsed, valid_tool_names))
    if found:
        return found

    # 3) Objek JSON mentah di dalam teks bebas
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        idx = cleaned.find("{", pos)
        if idx == -1:
            break
        try:
            obj, end_idx = decoder.raw_decode(cleaned, idx)
        except json.JSONDecodeError:
            pos = idx + 1
            continue
        if isinstance(obj, dict) and ("name" in obj or isinstance(obj.get("function"), dict)):
            found.extend(_collect_calls_from_parsed(obj, valid_tool_names))
        pos = max(end_idx, idx + 1)

    return found


def build_prompt_tools_guide(tools_schema: list[dict[str, Any]]) -> str:
    """Membuat panduan daftar tool untuk model Ollama yang tidak mendukung native tool calling."""
    lines = [
        "MODE TOOL MANUAL: Jika permintaan pengguna membutuhkan aksi PC atau info lokal, "
        "balas HANYA dengan format berikut (tanpa penjelasan lain):",
        '<tool_call>{"name": "nama_tool", "arguments": {...}}</tool_call>',
        "",
        "Daftar tool tersedia:",
    ]
    for entry in tools_schema:
        fn = entry.get("function") or {}
        name = fn.get("name", "")
        desc = fn.get("description", "")
        params = (fn.get("parameters") or {}).get("properties") or {}
        param_parts: list[str] = []
        for pname, pinfo in params.items():
            enum_vals = pinfo.get("enum")
            ptype = "|".join(str(v) for v in enum_vals) if enum_vals else str(pinfo.get("type", "string"))
            param_parts.append(f"{pname}: {ptype}")
        sig = ", ".join(param_parts)
        lines.append(f"- {name}({sig}) — {desc}")
    return "\n".join(lines)


def ollama_chat_request(
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Mengirim request /api/chat ke Ollama lokal dan mengembalikan objek JSON respons."""
    clean = base_url.rstrip("/")
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "keep_alive": "30m",
        "options": {"temperature": 0.15, "num_ctx": 8192, "num_predict": 512},
    }
    if tools:
        payload["tools"] = tools

    sent_think = any(tag in model.lower() for tag in _THINK_MODELS)
    if sent_think:
        payload["think"] = False

    def _send(data_dict: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(data_dict).encode("utf-8")
        req = urllib.request.Request(
            f"{clean}/api/chat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        return _send(payload)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        if exc.code == 400 and sent_think and "think" in detail.lower():
            retry_payload = dict(payload)
            retry_payload.pop("think", None)
            try:
                return _send(retry_payload)
            except urllib.error.HTTPError as retry_exc:
                retry_detail = retry_exc.read().decode("utf-8", errors="ignore")
                raise RuntimeError(f"Ollama HTTP {retry_exc.code}: {retry_detail[:300]}") from retry_exc
        raise RuntimeError(f"Ollama HTTP {exc.code}: {detail[:300]}") from exc
