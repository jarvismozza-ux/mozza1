"""Tool untuk melihat isi folder dan merapikan file berdasarkan kategori ekstensi."""

from __future__ import annotations

import shutil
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
