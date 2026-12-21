"""Tool kontrol media untuk memutar lagu dan mengatur volume/pemutaran."""

from __future__ import annotations

import json
import platform
import re
import subprocess
import urllib.parse
import urllib.request
import webbrowser
from typing import Any

_YT_VIDEO_RENDERER_RE = re.compile(
    r'"videoRenderer".{0,500}?"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"',
    re.DOTALL,
)
_YT_VIDEO_ID_RE = re.compile(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"')
_YT_TITLE_RE = re.compile(r'"title"\s*:\s*\{\s*"runs"\s*:\s*\[\s*\{\s*"text"\s*:\s*"([^"]{2,120})"')


def _resolve_youtube_watch_url(search_url: str, timeout: float = 6.0) -> tuple[str | None, str | None]:
    """Mengambil videoId organik teratas & judul dari hasil pencarian YouTube agar langsung autoplay."""
    try:
        req = urllib.request.Request(
            search_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
                "Cookie": "CONSENT=YES+cb; SOCS=CAI",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read(2_500_000).decode("utf-8", errors="ignore")
        match = _YT_VIDEO_RENDERER_RE.search(html) or _YT_VIDEO_ID_RE.search(html)
        if not match:
            return (None, None)
        video_id = match.group(1)
        title: str | None = None
        snippet = html[match.start() : match.start() + 1800]
        t_match = _YT_TITLE_RE.search(snippet)
        if t_match:
            raw_title = t_match.group(1)
            try:
                title = str(json.loads(f'"{raw_title}"')).strip()
            except Exception:
                title = raw_title.strip()
        return (f"https://www.youtube.com/watch?v={video_id}&autoplay=1", title or None)
    except Exception:
        return (None, None)


_PS_ENSURE_YT_PLAY = r"""
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
public class MozzaYtHelper {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
  [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  public static IntPtr FindBrowser() {
    var browsers = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "chrome", "msedge", "firefox", "brave", "opera" };
    IntPtr found = IntPtr.Zero;
    EnumWindows((hWnd, lParam) => {
      if (!IsWindowVisible(hWnd) || IsIconic(hWnd)) return true;
      if (GetWindowTextLength(hWnd) <= 0) return true;
      uint pid = 0; GetWindowThreadProcessId(hWnd, out pid);
      try {
        string pn = Process.GetProcessById((int)pid).ProcessName;
        if (browsers.Contains(pn)) { found = hWnd; return false; }
      } catch {}
      return true;
    }, IntPtr.Zero);
    return found;
  }
}
'@
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$hwnd = [MozzaYtHelper]::FindBrowser()
if ($hwnd -eq [IntPtr]::Zero) { exit 0 }
[void][MozzaYtHelper]::ShowWindow($hwnd, 9)
[void][MozzaYtHelper]::SetForegroundWindow($hwnd)

$cond = New-Object System.Windows.Automation.PropertyCondition(
  [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
  [System.Windows.Automation.ControlType]::Button
)

for ($attempt = 0; $attempt -lt 3; $attempt++) {
  Start-Sleep -Milliseconds 1100
  try {
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    $btns = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    $sawPause = $false
    for ($i = 0; $i -lt $btns.Count; $i++) {
      $b = $btns.Item($i)
      $nm = ($b.Current.Name + "").Trim()
      if ($nm -match '^(Pause|Jeda)\b') {
        $sawPause = $true
        break
      }
      if ($nm -match '^(Play|Putar)\b' -and $nm -notmatch 'playlist|mix|next|berikutnya|autoplay|putar otomatis') {
        $ip = $null
        if ($b.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
          $ip.Invoke()
          exit 0
        }
      }
    }
    if ($sawPause) { exit 0 }
  } catch {}
}
""".strip()


def _ensure_youtube_playing_windows() -> None:
    """Jika browser memblokir autoplay YouTube, klik tombol Play/Putar secara otomatis."""
    if platform.system() != "Windows":
        return
    try:
        import base64

        encoded = base64.b64encode(_PS_ENSURE_YT_PLAY.encode("utf-16le")).decode("ascii")
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            timeout=6.0,
            creationflags=creation_flags,
            check=False,
        )
    except Exception:
        pass


_TITLE_NOISE_RE = re.compile(
    r"\s*[\(\[](?:official\s*(?:music\s*|lyric\s*|audio\s*)?video|official\s*audio|lyric\s*video|lirik|mv|hd|4k)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)


def _clean_song_title(title: str) -> str:
    cleaned = _TITLE_NOISE_RE.sub("", title).strip()
    if " | " in cleaned:
        cleaned = cleaned.split(" | ", 1)[0].strip()
    return cleaned or title.strip()


def play_track(query: str, platform_name: str = "youtube", *, dry_run: bool = False) -> dict[str, Any]:
    """Memutar lagu atau musik berdasarkan judul/artis langsung di YouTube (autoplay) atau Spotify.

    Args:
        query: Judul lagu dan/atau nama penyanyi (contoh: 'Mahalini Sial').
        platform_name: Platform tujuan ('youtube' atau 'spotify').
        dry_run: Jika True, hanya mengembalikan URL rencana tanpa membuka browser.

    Returns:
        Dictionary status pemutaran beserta URL yang dibuka.
    """
    clean_query = query.strip()
    if not clean_query:
        return {"status": "error", "message": "Judul lagunya belum disebutin nih."}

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

    autoplay = False
    resolved_title: str | None = None
    if plat == "youtube":
        direct_url, resolved_title = _resolve_youtube_watch_url(url)
        if direct_url:
            url = direct_url
            autoplay = True

    from tools.browser_vision import open_url_in_same_tab

    reused_tab = open_url_in_same_tab(url)
    opened = True if reused_tab else webbrowser.open(url)
    if opened and plat == "youtube" and autoplay:
        _ensure_youtube_playing_windows()
    display_name = _clean_song_title(resolved_title) if resolved_title else clean_query
    payload: dict[str, Any] = {
        "status": "success" if opened else "warning",
        "query": clean_query,
        "platform": plat,
        "url": url,
        "autoplay": autoplay,
        "reused_tab": reused_tab,
        "message": f"Sip, langsung kuputarin {display_name} di {'YouTube' if plat == 'youtube' else plat} ya.",
    }
    if resolved_title:
        payload["title"] = resolved_title
    return payload


_MEDIA_NATURAL_MESSAGES: dict[str, str] = {
    "play_pause": "Sip, lagunya sudah kuatur ya.",
    "next": "Oke, lanjut ke lagu berikutnya.",
    "previous": "Oke, balik ke lagu sebelumnya.",
    "volume_up": "Oke, volumenya sudah kunaikkan.",
    "volume_down": "Oke, volumenya sudah kuturunkan.",
    "mute": "Oke, suaranya sudah di-mute.",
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
        import ctypes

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
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        for _ in range(repeat):
            user32.keybd_event(vk, 0, 0, 0)
            user32.keybd_event(vk, 0, 2, 0)
        return {"status": "success", "action": act, "message": _MEDIA_NATURAL_MESSAGES[act]}

    return {
        "status": "success",
        "action": act,
        "message": _MEDIA_NATURAL_MESSAGES[act],
    }
