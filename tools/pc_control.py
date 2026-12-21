"""Tool kontrol PC (buka aplikasi/URL, cari web, dan aksi daya sensitif)."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import urllib.parse
import webbrowser
from typing import Any

from core.safety import SafetyConfig, validate_file_path

APP_ALIASES: dict[str, str] = {
    "chrome": "chrome",
    "browser": "chrome",
    "edge": "msedge",
    "notepad": "notepad",
    "calculator": "calc",
    "kalkulator": "calc",
    "explorer": "explorer",
    "word": "winword",
    "excel": "excel",
    "powerpoint": "powerpnt",
    "vscode": "code",
    "terminal": "wt",
    "whatsapp": "whatsapp:",
    "telegram": "telegram",
    "spotify": "spotify",
    "chatgpt": "chatgpt",
    "paint": "mspaint",
    "cmd": "cmd",
    "powershell": "powershell",
    "settings": "ms-settings:",
    "pengaturan": "ms-settings:",
    "camera": "microsoft.windows.camera:",
    "kamera": "microsoft.windows.camera:",
    "task manager": "taskmgr",
}

PROTECTED_PROCESSES: frozenset[str] = frozenset(
    {
        "explorer",
        "explorer.exe",
        "csrss",
        "csrss.exe",
        "lsass",
        "lsass.exe",
        "svchost",
        "svchost.exe",
        "wininit",
        "wininit.exe",
        "system",
        "python",
        "python.exe",
        "pythonw",
        "pythonw.exe",
    }
)

CLOSE_PROCESS_MAP: dict[str, str] = {
    "chrome": "chrome.exe",
    "browser": "chrome.exe",
    "edge": "msedge.exe",
    "notepad": "notepad.exe",
    "word": "WINWORD.EXE",
    "excel": "EXCEL.EXE",
    "powerpoint": "POWERPNT.EXE",
    "calc": "CalculatorApp.exe",
    "calculator": "CalculatorApp.exe",
    "kalkulator": "CalculatorApp.exe",
    "vscode": "Code.exe",
    "spotify": "Spotify.exe",
    "whatsapp": "WhatsApp.exe",
    "telegram": "Telegram.exe",
    "chatgpt": "ChatGPT.exe",
    "paint": "mspaint.exe",
}


def open_url_impl(url: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Membuka URL website di browser default."""
    clean = url.strip()
    if not clean:
        return {"status": "error", "message": "URL tidak boleh kosong."}
    if not clean.startswith(("http://", "https://")):
        clean = f"https://{clean}"

    if dry_run:
        return {"status": "dry_run", "url": clean, "message": f"[DRY-RUN] Rencana membuka {clean}."}

    webbrowser.open(clean)
    return {"status": "success", "url": clean, "message": f"Membuka {clean} di browser."}


def search_web_impl(query: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Mencari informasi di Google melalui browser default dan mengembalikan ringkasan hasil organik."""
    clean = query.strip()
    if not clean:
        return {"status": "error", "message": "Kata kunci pencarian tidak boleh kosong."}
    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(clean)}"
    if dry_run:
        return {"status": "dry_run", "url": url, "query": clean, "message": f"[DRY-RUN] Rencana mencari '{clean}' di {url}."}

    webbrowser.open(url)
    from tools.browser_vision import web_search_fetch_results

    results = web_search_fetch_results(clean, max_results=5)
    msg = (
        f"Membuka pencarian '{clean}' di browser dan menemukan {len(results)} hasil utama."
        if results
        else f"Membuka pencarian '{clean}' di browser."
    )
    return {
        "status": "success",
        "url": url,
        "query": clean,
        "results": results,
        "message": msg,
    }


def open_app_impl(app_name: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Membuka aplikasi desktop lokal berdasarkan nama."""
    clean = app_name.strip()
    if not clean:
        return {"status": "error", "message": "Nama aplikasi tidak boleh kosong."}
    target = APP_ALIASES.get(clean.lower(), clean)

    if dry_run:
        return {
            "status": "dry_run",
            "app": clean,
            "resolved": target,
            "message": f"[DRY-RUN] Rencana membuka aplikasi '{clean}' ({target}).",
        }

    sys_name = platform.system()
    if sys_name == "Windows":
        subprocess.Popen(["cmd", "/c", "start", "", target], shell=False)
        return {"status": "success", "app": clean, "message": f"Membuka aplikasi {clean}."}

    found = shutil.which(target)
    if found:
        subprocess.Popen([found], start_new_session=True)
        return {"status": "success", "app": clean, "message": f"Membuka aplikasi {clean}."}
    return {"status": "error", "message": f"Aplikasi '{clean}' tidak ditemukan di sistem."}


def close_app_impl(app_name: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Menutup aplikasi desktop yang sedang berjalan berdasarkan nama."""
    clean = app_name.strip()
    if not clean:
        return {"status": "error", "message": "Nama aplikasi yang ingin ditutup tidak boleh kosong."}

    key = clean.lower()
    proc_name = CLOSE_PROCESS_MAP.get(key)
    if proc_name is None:
        proc_name = clean if key.endswith(".exe") else f"{clean}.exe"

    if key in PROTECTED_PROCESSES or proc_name.lower() in PROTECTED_PROCESSES:
        return {
            "status": "error",
            "app": clean,
            "process": proc_name,
            "message": f"Ditolak demi keamanan: proses sistem '{clean}' tidak boleh ditutup.",
        }

    if dry_run:
        return {
            "status": "dry_run",
            "app": clean,
            "process": proc_name,
            "message": f"[DRY-RUN] Rencana menutup aplikasi '{clean}' ({proc_name}).",
        }

    sys_name = platform.system()
    if sys_name == "Windows":
        completed = subprocess.run(
            ["taskkill", "/IM", proc_name, "/F"],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode == 0:
            return {"status": "success", "app": clean, "process": proc_name, "message": f"Menutup aplikasi {clean}."}
        detail = (completed.stderr or completed.stdout).strip()
        return {
            "status": "error",
            "app": clean,
            "process": proc_name,
            "message": f"Gagal menutup '{clean}' ({proc_name}): {detail or 'aplikasi tidak ditemukan/tidak berjalan'}.",
        }

    base_proc = proc_name[:-4] if proc_name.lower().endswith(".exe") else proc_name
    if shutil.which("pkill"):
        completed = subprocess.run(["pkill", "-f", base_proc], capture_output=True, text=True, check=False)
        if completed.returncode == 0:
            return {"status": "success", "app": clean, "process": base_proc, "message": f"Menutup aplikasi {clean}."}
    return {
        "status": "success",
        "app": clean,
        "process": proc_name,
        "message": f"Perintah tutup aplikasi '{clean}' ({proc_name}) dicatat (penutupan penuh aktif di Windows).",
    }


def open_file_impl(file_path: str, config: SafetyConfig, *, dry_run: bool = False) -> dict[str, Any]:
    """Membuka file lokal (Word, Excel, PDF, gambar, dll) dari folder allowlist dengan aplikasi default."""
    resolved = validate_file_path(file_path, config)

    if dry_run:
        return {
            "status": "dry_run",
            "path": str(resolved),
            "message": f"[DRY-RUN] Rencana membuka file {resolved.name} ({resolved}).",
        }

    sys_name = platform.system()
    if sys_name == "Windows":
        os.startfile(str(resolved))  # type: ignore[attr-defined]
        return {"status": "success", "path": str(resolved), "message": f"Membuka file {resolved.name}."}

    opener = shutil.which("xdg-open") or shutil.which("open")
    if opener:
        subprocess.Popen([opener, str(resolved)], start_new_session=True)
        return {"status": "success", "path": str(resolved), "message": f"Membuka file {resolved.name}."}
    return {"status": "error", "path": str(resolved), "message": "Tidak ditemukan perintah pembuka file di sistem ini."}


def power_action_impl(action: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Menjalankan aksi daya PC berisiko tinggi (lock, sleep, restart, shutdown)."""
    act = action.strip().lower()
    allowed = {"lock", "sleep", "restart", "shutdown"}
    if act not in allowed:
        return {"status": "error", "message": f"Aksi daya tidak dikenal: {action}"}

    if dry_run:
        return {
            "status": "dry_run",
            "action": act,
            "message": f"[DRY-RUN] Rencana aksi daya '{act}' tidak dieksekusi.",
        }

    sys_name = platform.system()
    if sys_name == "Windows":
        if act == "lock":
            subprocess.run(["rundll32.exe", "user32.dll,LockWorkStation"], check=False)
        elif act == "sleep":
            subprocess.run(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"], check=False)
        elif act == "restart":
            subprocess.run(["shutdown", "/r", "/t", "5"], check=False)
        elif act == "shutdown":
            subprocess.run(["shutdown", "/s", "/t", "5"], check=False)
        return {"status": "success", "action": act, "message": f"Aksi daya '{act}' dijalankan."}

    return {
        "status": "success",
        "action": act,
        "message": f"Simulasi aman di {sys_name}: aksi daya '{act}' telah disetujui dan dicatat.",
    }
