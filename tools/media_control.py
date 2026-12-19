"""Tool kontrol media untuk memutar lagu dan mengatur volume/pemutaran."""

from __future__ import annotations

import platform
import re
import subprocess
import urllib.parse
import urllib.request
import webbrowser
from typing import Any

_YT_VIDEO_ID_RE = re.compile(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"')


def _resolve_youtube_watch_url(search_url: str, timeout: float = 4.0) -> str | None:
    """Mengambil videoId teratas dari hasil pencarian YouTube agar langsung memutar lagu."""
    try:
        req = urllib.request.Request(
            search_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read(512_000).decode("utf-8", errors="ignore")
        match = _YT_VIDEO_ID_RE.search(html)
        if match:
            video_id = match.group(1)
            return f"https://www.youtube.com/watch?v={video_id}&autoplay=1"
    except Exception:
        pass
    return None


def play_track(query: str, platform_name: str = "youtube", *, dry_run: bool = False) -> dict[str, Any]:
    """Memutar lagu atau musik berdasarkan judul/artis di YouTube atau Spotify.

    Args:
        query: Judul lagu dan/atau nama penyanyi (contoh: 'Mahalini Sial').
        platform_name: Platform tujuan ('youtube' atau 'spotify').
        dry_run: Jika True, hanya mengembalikan URL rencana tanpa membuka browser.

    Returns:
        Dictionary status pemutaran beserta URL yang dibuka.
    """
    clean_query = query.strip()
    if not clean_query:
        return {"status": "error", "message": "Judul lagu tidak boleh kosong."}

    plat = platform_name.strip().lower()
    encoded = urllib.parse.quote_plus(clean_query)
    if plat == "spotify":
        url = f"https://open.spotify.com/search/{urllib.parse.quote(clean_query)}"
    else:
        plat = "youtube"
        url = f"https://www.youtube.com/results?search_query={encoded}"

    if dry_run:
        return {
            "status": "dry_run",
            "query": clean_query,
            "platform": plat,
            "url": url,
            "message": f"[DRY-RUN] Rencana memutar '{clean_query}' di {plat} ({url}).",
        }

    if plat == "youtube":
        direct_url = _resolve_youtube_watch_url(url)
        if direct_url:
            url = direct_url

    opened = webbrowser.open(url)
    return {
        "status": "success" if opened else "warning",
        "query": clean_query,
        "platform": plat,
        "url": url,
        "message": f"Siap, memutar {clean_query} di {plat}.",
    }


def control_media_playback(action: str, *, dry_run: bool = False) -> dict[str, Any]:
    """Mengontrol pemutaran media atau volume sistem (play_pause, next, previous, volume_up, volume_down, mute)."""
    act = action.strip().lower()
    allowed = {"play_pause", "next", "previous", "volume_up", "volume_down", "mute"}
    if act not in allowed:
        return {
            "status": "error",
            "message": f"Aksi media '{action}' tidak dikenal. Pilihan: {sorted(allowed)}",
        }

    if dry_run:
        return {"status": "dry_run", "action": act, "message": f"[DRY-RUN] Kontrol media: {act}."}

    sys_name = platform.system()
    if sys_name == "Windows":
        vk_map = {
            "play_pause": 0xB3,
            "next": 0xB0,
            "previous": 0xB1,
            "mute": 0xAD,
            "volume_down": 0xAE,
            "volume_up": 0xAF,
        }
        vk = vk_map[act]
        repeat = 4 if act in {"volume_up", "volume_down"} else 1
        ps = (
            "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; "
            "public class MK { [DllImport(\"user32.dll\")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo); }'; "
            f"for($i=0; $i -lt {repeat}; $i++){{ [MK]::keybd_event({vk},0,0,[UIntPtr]::Zero); [MK]::keybd_event({vk},0,2,[UIntPtr]::Zero) }}"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=False, capture_output=True)
        return {"status": "success", "action": act, "message": f"Kontrol media '{act}' dijalankan."}

    return {
        "status": "success",
        "action": act,
        "message": f"Perintah media '{act}' dicatat (kontrol tombol hardware penuh aktif di Windows).",
    }
