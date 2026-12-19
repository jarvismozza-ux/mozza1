"""Validasi keamanan, allowlist folder/skrip, konfirmasi aksi sensitif, dan eksekusi subprocess aman."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

MAX_OUTPUT_CHARS = 8000
MAX_SCRIPT_ARGS = 20
DEFAULT_TIMEOUT_SECONDS = 15

FOLDER_SHORTCUTS: dict[str, Path] = {
    "downloads": Path.home() / "Downloads",
    "download": Path.home() / "Downloads",
    "unduhan": Path.home() / "Downloads",
    "desktop": Path.home() / "Desktop",
    "documents": Path.home() / "Documents",
    "document": Path.home() / "Documents",
    "dokumen": Path.home() / "Documents",
}


class SecurityError(PermissionError):
    """Dilempar ketika aksi melanggar kebijakan keamanan atau allowlist."""


@dataclass(slots=True)
class SafetyConfig:
    """Konfigurasi keamanan aktif untuk mozza1."""

    allowed_folders: list[Path] = field(default_factory=list)
    allowed_scripts_dir: Path = field(default_factory=lambda: Path.cwd() / "scripts")
    script_timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    dry_run: bool = False
    auto_approve: bool = False


def load_safety_config(
    dry_run: bool = False,
    base_dir: Path | None = None,
    auto_approve: bool = False,
) -> SafetyConfig:
    """Memuat konfigurasi keamanan dari environment variable dan default aman."""
    project_root = (base_dir or Path(__file__).resolve().parent.parent).resolve()

    raw_folders = os.getenv("ALLOWED_FOLDERS", "").strip()
    if raw_folders:
        allowed_folders = [
            Path(entry.strip()).expanduser().resolve()
            for entry in raw_folders.split(",")
            if entry.strip()
        ]
    else:
        default_candidates = [
            Path.home() / "Downloads",
            Path.home() / "Desktop",
            Path.home() / "Documents",
            Path.home() / "Pictures",
            Path.home() / "OneDrive" / "Desktop",
            Path.home() / "OneDrive" / "Documents",
            project_root / "sandbox_demo",
        ]
        allowed_folders = []
        seen_roots: set[Path] = set()
        for candidate in default_candidates:
            resolved = candidate.resolve()
            if candidate in {
                Path.home() / "Downloads",
                Path.home() / "Desktop",
                Path.home() / "Documents",
                project_root / "sandbox_demo",
            } or resolved.exists():
                if resolved not in seen_roots:
                    seen_roots.add(resolved)
                    allowed_folders.append(resolved)

    raw_scripts_dir = os.getenv("ALLOWED_SCRIPTS_DIR", "").strip()
    if raw_scripts_dir:
        candidate = Path(raw_scripts_dir).expanduser()
        if not candidate.is_absolute():
            candidate = project_root / candidate
        allowed_scripts_dir = candidate.resolve()
    else:
        allowed_scripts_dir = (project_root / "scripts").resolve()

    raw_timeout = os.getenv("SCRIPT_TIMEOUT_SECONDS", str(DEFAULT_TIMEOUT_SECONDS)).strip()
    try:
        parsed_timeout = int(raw_timeout)
    except ValueError:
        parsed_timeout = DEFAULT_TIMEOUT_SECONDS
    timeout_seconds = max(1, min(300, parsed_timeout))

    return SafetyConfig(
        allowed_folders=allowed_folders,
        allowed_scripts_dir=allowed_scripts_dir,
        script_timeout_seconds=timeout_seconds,
        dry_run=dry_run,
        auto_approve=auto_approve,
    )


def resolve_shortcut_folder(raw_path: str) -> Path:
    """Mengubah nama folder singkat (mis. 'Downloads') menjadi path lengkap."""
    cleaned = raw_path.strip()
    if not cleaned:
        raise ValueError("Path folder tidak boleh kosong.")
    key = cleaned.lower().rstrip("/\\")
    if key in FOLDER_SHORTCUTS:
        return FOLDER_SHORTCUTS[key]
    return Path(cleaned).expanduser()


def _is_within_root(target: Path, root: Path) -> bool:
    try:
        return target.is_relative_to(root)
    except AttributeError:
        return str(target).startswith(str(root))


def validate_folder_path(folder_path: str, config: SafetyConfig) -> Path:
    """Memvalidasi bahwa path folder berada di dalam allowlist dan benar-benar ada."""
    candidate = resolve_shortcut_folder(folder_path)
    resolved = candidate.resolve(strict=False)

    allowed_roots = [root.resolve(strict=False) for root in config.allowed_folders]
    if not any(_is_within_root(resolved, root) for root in allowed_roots):
        allowed_str = ", ".join(str(r) for r in allowed_roots)
        raise SecurityError(
            f"Akses ditolak: folder '{resolved}' berada di luar allowlist. "
            f"Folder yang diizinkan: {allowed_str}"
        )

    if not resolved.exists():
        raise FileNotFoundError(f"Folder tidak ditemukan: '{resolved}'")
    if not resolved.is_dir():
        raise NotADirectoryError(f"Path bukan sebuah folder: '{resolved}'")
    return resolved


def validate_file_path(file_path: str, config: SafetyConfig) -> Path:
    """Memvalidasi dan mencari file di dalam folder allowlist agar aman dibuka."""
    cleaned = file_path.strip()
    if not cleaned:
        raise ValueError("Path atau nama file tidak boleh kosong.")
    if "\x00" in cleaned:
        raise SecurityError("Path file mengandung karakter tidak valid.")

    allowed_roots = [root.resolve(strict=False) for root in config.allowed_folders]
    normalized_sep = cleaned.replace("\\", "/")
    candidate: Path | None = None

    if "/" in normalized_sep:
        first, rest = normalized_sep.split("/", 1)
        shortcut = FOLDER_SHORTCUTS.get(first.lower())
        if shortcut is not None:
            candidate = shortcut / rest
        else:
            candidate = Path(cleaned).expanduser()
    else:
        target_lower = cleaned.lower()
        exact_matches: list[Path] = []
        stem_matches: list[Path] = []
        for root in allowed_roots:
            if not root.exists() or not root.is_dir():
                continue
            try:
                children = list(root.iterdir())
            except OSError:
                continue
            for entry in children:
                if entry.is_file():
                    if entry.name.lower() == target_lower:
                        exact_matches.append(entry)
                    elif entry.stem.lower() == target_lower:
                        stem_matches.append(entry)
                elif entry.is_dir():
                    try:
                        sub_children = list(entry.iterdir())
                    except OSError:
                        continue
                    for sub in sub_children:
                        if sub.is_file():
                            if sub.name.lower() == target_lower:
                                exact_matches.append(sub)
                            elif sub.stem.lower() == target_lower:
                                stem_matches.append(sub)
        if exact_matches:
            candidate = exact_matches[0]
        elif len(stem_matches) == 1:
            candidate = stem_matches[0]
        elif len(stem_matches) > 1:
            names = ", ".join(p.name for p in stem_matches[:5])
            raise ValueError(
                f"Ditemukan beberapa file dengan nama '{cleaned}': {names}. Sebutkan nama lengkap beserta ekstensinya."
            )
        else:
            candidate = Path(cleaned).expanduser()

    resolved = candidate.resolve(strict=False)
    if not any(_is_within_root(resolved, root) for root in allowed_roots):
        allowed_str = ", ".join(str(r) for r in allowed_roots)
        raise SecurityError(
            f"Akses ditolak: file '{resolved}' berada di luar allowlist. "
            f"Folder yang diizinkan: {allowed_str}"
        )

    if not resolved.exists():
        raise FileNotFoundError(f"File tidak ditemukan: '{cleaned}'")
    if not resolved.is_file():
        raise ValueError(f"Path bukan sebuah file: '{resolved}'")
    return resolved


def validate_script_path(script_name: str, config: SafetyConfig) -> Path:
    """Memvalidasi skrip Python agar hanya bisa dijalankan dari folder allowlist."""
    cleaned = script_name.strip()
    if not cleaned:
        raise ValueError("Nama skrip tidak boleh kosong.")
    if "\x00" in cleaned:
        raise SecurityError("Nama skrip mengandung karakter tidak valid.")

    raw_path = Path(cleaned)
    if raw_path.is_absolute():
        candidate = raw_path
    else:
        if ".." in raw_path.parts:
            raise SecurityError(
                f"Akses ditolak: path traversal tidak diizinkan pada '{script_name}'."
            )
        candidate = config.allowed_scripts_dir / raw_path

    scripts_root = config.allowed_scripts_dir.resolve(strict=False)
    resolved = candidate.resolve(strict=False)

    if not _is_within_root(resolved, scripts_root):
        raise SecurityError(
            f"Akses ditolak: skrip '{script_name}' berada di luar folder allowlist '{scripts_root}'."
        )
    if resolved.suffix.lower() != ".py":
        raise SecurityError(
            f"Akses ditolak: hanya skrip Python (.py) yang diizinkan, bukan '{resolved.name}'."
        )
    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(
            f"Skrip '{script_name}' tidak ditemukan di folder allowlist '{scripts_root}'."
        )
    return resolved


def confirm_action(
    action_title: str,
    details: dict[str, Any],
    input_fn: Callable[[str], str] = input,
) -> bool:
    """Meminta konfirmasi eksplisit (y/n) di CLI sebelum aksi sensitif dijalankan."""
    print("\n" + "=" * 60)
    print(f"[KONFIRMASI KEAMANAN] {action_title}")
    print("-" * 60)
    for key, value in details.items():
        print(f"  {key}: {value}")
    print("=" * 60)

    try:
        answer = input_fn("Konfirmasi eksekusi? [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\nAksi dibatalkan.")
        return False
    return answer in {"y", "ya", "yes"}


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n... [output dipotong {len(text) - limit} karakter]"


def run_sandboxed_script(
    script_path: Path,
    args: list[str],
    timeout_seconds: int,
) -> dict[str, Any]:
    """Menjalankan skrip Python terpilih secara aman menggunakan subprocess tanpa shell."""
    if len(args) > MAX_SCRIPT_ARGS:
        raise SecurityError(
            f"Terlalu banyak argumen ({len(args)}). Maksimal {MAX_SCRIPT_ARGS} argumen."
        )

    safe_args = [str(arg) for arg in args]
    command = [sys.executable, str(script_path), *safe_args]
    started = time.monotonic()

    try:
        completed = subprocess.run(
            command,
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            cwd=str(script_path.parent),
            check=False,
        )
        duration = round(time.monotonic() - started, 3)
        status = "success" if completed.returncode == 0 else "error"
        return {
            "status": status,
            "script": script_path.name,
            "command": command,
            "returncode": completed.returncode,
            "stdout": _truncate(completed.stdout.strip()),
            "stderr": _truncate(completed.stderr.strip()),
            "duration_seconds": duration,
        }
    except subprocess.TimeoutExpired as exc:
        duration = round(time.monotonic() - started, 3)
        partial_out = exc.stdout if isinstance(exc.stdout, str) else ""
        partial_err = exc.stderr if isinstance(exc.stderr, str) else ""
        return {
            "status": "timeout",
            "script": script_path.name,
            "command": command,
            "returncode": None,
            "stdout": _truncate(partial_out.strip()),
            "stderr": _truncate(partial_err.strip()),
            "duration_seconds": duration,
            "message": f"Eksekusi skrip melebihi batas waktu {timeout_seconds} detik dan dihentikan.",
        }
