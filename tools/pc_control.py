"""Tool kontrol PC (buka aplikasi/URL, cari web, dan aksi daya sensitif)."""

from __future__ import annotations

import platform
import shutil
import subprocess
import urllib.parse
import webbrowser
from typing import Any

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
    """Mencari informasi di Google melalui browser default."""
    clean = query.strip()
    if not clean:
        return {"status": "error", "message": "Kata kunci pencarian tidak boleh kosong."}
    url = f"https://www.google.com/search?q={urllib.parse.quote_plus(clean)}"
    return open_url_impl(url, dry_run=dry_run)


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
