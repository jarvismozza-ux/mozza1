"""Tool untuk melihat isi folder dan merapikan file berdasarkan kategori ekstensi."""

from __future__ import annotations

import os
import shutil
import time
from collections import Counter
from pathlib import Path
from typing import Any

from core.safety import SafetyConfig, validate_folder_path

EXTENSION_CATEGORIES: dict[str, str] = {
    ".jpg": "Images",
    ".jpeg": "Images",
    ".png": "Images",
    ".gif": "Images",
    ".webp": "Images",
    ".bmp": "Images",
    ".svg": "Images",
    ".heic": "Images",
    ".pdf": "Documents",
    ".doc": "Documents",
    ".docx": "Documents",
    ".txt": "Documents",
    ".md": "Documents",
    ".rtf": "Documents",
    ".xls": "Spreadsheets",
    ".xlsx": "Spreadsheets",
    ".csv": "Spreadsheets",
    ".ppt": "Presentations",
    ".pptx": "Presentations",
    ".mp4": "Videos",
    ".mkv": "Videos",
    ".avi": "Videos",
    ".mov": "Videos",
    ".mp3": "Audio",
    ".wav": "Audio",
    ".flac": "Audio",
    ".m4a": "Audio",
    ".zip": "Archives",
    ".rar": "Archives",
    ".7z": "Archives",
    ".tar": "Archives",
    ".gz": "Archives",
    ".py": "Code",
    ".js": "Code",
    ".ts": "Code",
    ".json": "Code",
    ".html": "Code",
    ".css": "Code",
    ".exe": "Installers",
    ".msi": "Installers",
    ".deb": "Installers",
}


def classify_extension(file_path: Path) -> str:
    """Menentukan nama subfolder kategori berdasarkan ekstensi file."""
    return EXTENSION_CATEGORIES.get(file_path.suffix.lower(), "Others")


def _unique_destination(dest_dir: Path, filename: str, reserved: set[Path]) -> Path:
    candidate = dest_dir / filename
    if not candidate.exists() and candidate not in reserved:
        reserved.add(candidate)
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    counter = 1
    while True:
        candidate = dest_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists() and candidate not in reserved:
            reserved.add(candidate)
            return candidate
        counter += 1


def list_folder_contents_impl(
    folder_path: str,
    config: SafetyConfig,
    include_hidden: bool = False,
) -> dict[str, Any]:
    """Membaca daftar file dan subfolder di dalam direktori yang diizinkan."""
    target_dir = validate_folder_path(folder_path, config)
    files: list[dict[str, Any]] = []
    folders: list[str] = []

    for entry in sorted(target_dir.iterdir(), key=lambda p: p.name.lower()):
        if not include_hidden and entry.name.startswith("."):
            continue
        if entry.is_dir():
            folders.append(entry.name)
        elif entry.is_file():
            files.append(
                {
                    "name": entry.name,
                    "extension": entry.suffix.lower() or "(tanpa ekstensi)",
                    "category": classify_extension(entry),
                    "size_kb": round(entry.stat().st_size / 1024, 2),
                }
            )

    return {
        "status": "success",
        "folder": str(target_dir),
        "total_files": len(files),
        "total_folders": len(folders),
        "folders": folders[:100],
        "files": files[:100],
    }


def plan_organize_folder(
    folder_path: str,
    config: SafetyConfig,
    include_hidden: bool = False,
) -> dict[str, Any]:
    """Menyusun rencana pemindahan file berdasarkan ekstensi tanpa mengubah filesystem."""
    target_dir = validate_folder_path(folder_path, config)
    planned_moves: list[dict[str, str]] = []
    category_counts: Counter[str] = Counter()
    reserved: set[Path] = set()

    for entry in sorted(target_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file():
            continue
        if not include_hidden and entry.name.startswith("."):
            continue
        category = classify_extension(entry)
        dest_dir = target_dir / category
        dest_path = _unique_destination(dest_dir, entry.name, reserved)
        planned_moves.append(
            {
                "file": entry.name,
                "category": category,
                "source": str(entry),
                "destination": str(dest_path),
            }
        )
        category_counts[category] += 1

    return {
        "folder": str(target_dir),
        "total_files_to_move": len(planned_moves),
        "category_summary": dict(category_counts),
        "planned_moves": planned_moves,
    }


def organize_folder_impl(
    folder_path: str,
    config: SafetyConfig,
    include_hidden: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merapikan file di folder ke subfolder kategori berdasarkan ekstensi."""
    plan = plan_organize_folder(folder_path, config, include_hidden=include_hidden)
    if plan["total_files_to_move"] == 0:
        return {
            "status": "dry_run" if dry_run else "success",
            "folder": plan["folder"],
            "moved_count": 0,
            "category_summary": {},
            "planned_moves": [],
            "message": "Tidak ada file yang perlu dirapikan di folder tersebut.",
        }

    if dry_run:
        return {
            "status": "dry_run",
            "folder": plan["folder"],
            "total_files_to_move": plan["total_files_to_move"],
            "category_summary": plan["category_summary"],
            "planned_moves": plan["planned_moves"],
            "message": f"[DRY-RUN] Rencana merapikan {plan['total_files_to_move']} file.",
        }

    moved: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    for move in plan["planned_moves"]:
        src = Path(move["source"])
        dst = Path(move["destination"])
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            moved.append(move)
        except OSError as exc:
            errors.append({"file": move["file"], "error": str(exc)})

    return {
        "status": "success" if not errors else "partial_error",
        "folder": plan["folder"],
        "moved_count": len(moved),
        "error_count": len(errors),
        "category_summary": plan["category_summary"],
        "moved_files": moved,
        "errors": errors,
    }


_SKIP_SEARCH_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        "appdata",
        "$recycle.bin",
        "system volume information",
    }
)
_GENERIC_PC_SCOPE: frozenset[str] = frozenset(
    {"", ".", "/", "\\", "pc", "c:", "c:\\", "c:/", "all", "semua", "komputer", "laptop"}
)


def search_files_impl(
    query: str,
    config: SafetyConfig,
    folder_path: str = "",
    max_results: int = 20,
) -> dict[str, Any]:
    """Mencari file berdasarkan kata kunci nama file di dalam folder allowlist PC."""
    clean_query = query.strip()
    if not clean_query:
        return {"status": "error", "message": "Kata kunci nama file tidak boleh kosong."}

    scope_raw = folder_path.strip()
    if scope_raw.lower() in _GENERIC_PC_SCOPE:
        roots = [r.resolve() for r in config.allowed_folders if r.exists() and r.is_dir()]
    else:
        roots = [validate_folder_path(scope_raw, config)]

    needle = clean_query.lower()
    limit = max(1, min(50, int(max_results)))
    matches: list[dict[str, Any]] = []
    started = time.monotonic()
    max_depth = 5

    for root in roots:
        if len(matches) >= limit or (time.monotonic() - started) > 4.0:
            break
        base_parts = len(root.parts)
        for current_root, dir_names, file_names in os.walk(root):
            if (time.monotonic() - started) > 4.0:
                break
            cur_path = Path(current_root)
            depth = len(cur_path.parts) - base_parts
            if depth >= max_depth:
                dir_names[:] = []
            else:
                dir_names[:] = [
                    d for d in dir_names if not d.startswith(".") and d.lower() not in _SKIP_SEARCH_DIRS
                ]

            for fname in file_names:
                if needle in fname.lower():
                    fpath = cur_path / fname
                    try:
                        size_kb = round(fpath.stat().st_size / 1024, 2)
                    except OSError:
                        size_kb = 0.0
                    matches.append(
                        {
                            "name": fname,
                            "path": str(fpath),
                            "folder": str(cur_path),
                            "category": classify_extension(fpath),
                            "size_kb": size_kb,
                        }
                    )
                    if len(matches) >= limit:
                        break
            if len(matches) >= limit:
                break

    searched_str = [str(r) for r in roots]
    if not matches:
        return {
            "status": "success",
            "query": clean_query,
            "match_count": 0,
            "matches": [],
            "searched_folders": searched_str,
            "message": f"Tidak ditemukan file yang mengandung '{clean_query}' di {', '.join(searched_str)}.",
        }

    return {
        "status": "success",
        "query": clean_query,
        "match_count": len(matches),
        "matches": matches,
        "searched_folders": searched_str,
        "message": f"Ditemukan {len(matches)} file cocok untuk '{clean_query}'.",
    }
