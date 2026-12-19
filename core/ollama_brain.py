"""Klien Ollama lokal (Qwen) dengan dukungan native Function Calling dari ToolRegistry."""

from __future__ import annotations

import inspect
import json
import urllib.error
import urllib.request
from typing import Any, Callable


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


def build_ollama_tools_schema(callables: list[Callable[..., Any]]) -> list[dict[str, Any]]:
    """Mengubah fungsi Python bertipe & ber-docstring menjadi format tools OpenAI/Ollama."""
    schemas: list[dict[str, Any]] = []
    for fn in callables:
        sig = inspect.signature(fn)
        doc = inspect.getdoc(fn) or fn.__name__
        summary = doc.splitlines()[0].strip()

        properties: dict[str, Any] = {}
        required: list[str] = []
        for param_name, param in sig.parameters.items():
            prop = _python_type_to_json_type(param.annotation)
            prop["description"] = param_name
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


def ollama_chat_request(
    base_url: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    timeout: float = 35.0,
) -> dict[str, Any]:
    """Mengirim request /api/chat ke Ollama lokal dan mengembalikan objek JSON respons."""
    clean = base_url.rstrip("/")
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "keep_alive": "15m",
        "options": {"temperature": 0.2, "num_ctx": 4096, "num_predict": 320},
    }
    if tools:
        payload["tools"] = tools

    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{clean}/api/chat",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Ollama HTTP {exc.code}: {detail[:300]}") from exc
