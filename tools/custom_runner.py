"""Tool untuk melihat dan menjalankan skrip Python kustom dari folder allowlist."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

from core.safety import (
    MAX_SCRIPT_ARGS,
    SafetyConfig,
    SecurityError,
    run_sandboxed_script,
    validate_script_path,
)


def _extract_script_summary(script_path: Path) -> str:
    try:
        source = script_path.read_text(encoding="utf-8", errors="ignore")
        module = ast.parse(source)
        doc = ast.get_docstring(module)
        if doc:
            return doc.strip().splitlines()[0]
    except (OSError, SyntaxError):
        pass
    return "Skrip Python kustom"


def list_allowed_scripts_impl(config: SafetyConfig) -> dict[str, Any]:
    """Menampilkan daftar skrip Python (.py) yang tersedia di folder allowlist."""
    scripts_dir = config.allowed_scripts_dir.resolve(strict=False)
    if not scripts_dir.exists() or not scripts_dir.is_dir():
        return {"status": "success", "scripts_dir": str(scripts_dir), "total_scripts": 0, "scripts": []}

    scripts: list[dict[str, str]] = []
    for entry in sorted(scripts_dir.rglob("*.py"), key=lambda p: str(p).lower()):
        if not entry.is_file() or entry.name.startswith("_"):
            continue
        rel = entry.relative_to(scripts_dir)
        scripts.append({"name": str(rel).replace("\\", "/"), "description": _extract_script_summary(entry)})

    return {
        "status": "success",
        "scripts_dir": str(scripts_dir),
        "total_scripts": len(scripts),
        "scripts": scripts,
    }


def run_python_script_impl(
    script_name: str,
    config: SafetyConfig,
    script_args: list[str] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Menjalankan skrip Python terpilih dari folder allowlist dengan batas timeout."""
    script_path = validate_script_path(script_name, config)
    safe_args = [str(a) for a in (script_args or [])]
    if len(safe_args) > MAX_SCRIPT_ARGS:
        raise SecurityError(f"Terlalu banyak argumen ({len(safe_args)}). Maksimal {MAX_SCRIPT_ARGS}.")

    if dry_run:
        return {
            "status": "dry_run",
            "script": script_path.name,
            "script_path": str(script_path),
            "args": safe_args,
            "timeout_seconds": config.script_timeout_seconds,
            "message": f"[DRY-RUN] Rencana menjalankan '{script_path.name}' dengan argumen {safe_args}.",
        }

    return run_sandboxed_script(
        script_path=script_path,
        args=safe_args,
        timeout_seconds=config.script_timeout_seconds,
    )
