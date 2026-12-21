"""Tool inspeksi layar/browser (Windows UIA + vision), pembacaan halaman web, dan kontrol browser."""

from __future__ import annotations

import base64
import html as html_lib
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any, Callable

BROWSER_ACTIONS: tuple[str, ...] = (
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
)

_BROWSER_PROCESS_NAMES = ("chrome", "msedge", "firefox", "brave", "opera")
_AD_WORDS = ("sponsored", "bersponsor", "iklan", "doubleclick", "googleadservices", "adservice")
_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "nav", "footer"})

_PS_FIND_TARGET_WINDOW = r"""
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

public class MozzaWinHelper {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
  [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, int dx, int dy, int dwData, UIntPtr dwExtraInfo);

  public class WinInfo {
    public IntPtr Handle;
    public string Title;
    public string ProcName;
  }

  public static WinInfo FindTargetWindow() {
    var excluded = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
      "python", "pythonw", "powershell", "pwsh", "conhost", "cmd", "windowsterminal"
    };
    var browsers = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
      "chrome", "msedge", "firefox", "brave", "opera"
    };
    WinInfo firstValid = null;
    WinInfo firstBrowser = null;

    EnumWindows((hWnd, lParam) => {
      if (!IsWindowVisible(hWnd) || IsIconic(hWnd)) return true;
      int len = GetWindowTextLength(hWnd);
      if (len <= 0) return true;
      var sb = new StringBuilder(len + 1);
      GetWindowText(hWnd, sb, sb.Capacity);
      string title = sb.ToString().Trim();
      if (string.IsNullOrEmpty(title)) return true;
      if (title.IndexOf("mozza1", StringComparison.OrdinalIgnoreCase) >= 0) return true;

      uint pid = 0;
      GetWindowThreadProcessId(hWnd, out pid);
      string procName = "";
      try { procName = Process.GetProcessById((int)pid).ProcessName; } catch { return true; }
      if (excluded.Contains(procName)) return true;

      var info = new WinInfo { Handle = hWnd, Title = title, ProcName = procName };
      if (firstValid == null) firstValid = info;
      if (firstBrowser == null && browsers.Contains(procName)) {
        firstBrowser = info;
        return false;
      }
      return true;
    }, IntPtr.Zero);

    return firstBrowser ?? firstValid;
  }
}
'@
""".strip()

_PS_INSPECT_UIA = _PS_FIND_TARGET_WINDOW + "\n" + r"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$win = [MozzaWinHelper]::FindTargetWindow()
if (-not $win) {
  Write-Output '{"window_title":"","process_name":"","browser_url":"","visible_elements":[]}'
  exit 0
}

$sw = [Diagnostics.Stopwatch]::StartNew()
$root = [System.Windows.Automation.AutomationElement]::FromHandle($win.Handle)
$addrUrl = ""

$addrCond = New-Object System.Windows.Automation.PropertyCondition(
  [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
  [System.Windows.Automation.ControlType]::Edit
)
try {
  $edits = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $addrCond)
  for ($i = 0; $i -lt [Math]::Min($edits.Count, 12); $i++) {
    $el = $edits.Item($i)
    $nm = ""
    try { $nm = $el.Current.Name } catch {}
    $val = ""
    $vp = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
      $val = $vp.Current.Value
    }
    if ($val -match '^https?://' -or $nm -match 'Address|Alamat|URL|search bar') {
      if ($val) {
        $addrUrl = $val
        if ($addrUrl -notmatch '^https?://' -and $addrUrl -match '\.') {
          $addrUrl = "https://$addrUrl"
        }
        break
      }
    }
  }
} catch {}

$wanted = @{
  'ControlType.Hyperlink' = 'link'
  'ControlType.Button' = 'button'
  'ControlType.Edit' = 'input'
  'ControlType.TabItem' = 'tab'
  'ControlType.Text' = 'text'
}
$elements = New-Object System.Collections.ArrayList
$seen = New-Object 'System.Collections.Generic.HashSet[string]'
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$stack = New-Object System.Collections.Stack
$stack.Push($root)
$visited = 0

while ($stack.Count -gt 0 -and $visited -lt 250 -and $elements.Count -lt 45 -and $sw.ElapsedMilliseconds -lt 2500) {
  $node = $stack.Pop()
  $visited++
  try {
    $ct = $node.Current.ControlType.ProgrammaticName
    if ($wanted.ContainsKey($ct)) {
      $name = ($node.Current.Name + "").Trim()
      if ($name.Length -ge 2 -and $name.Length -le 120) {
        $low = $name.ToLowerInvariant()
        if ($low -notmatch 'sponsored|bersponsor|iklan') {
          $key = "$($wanted[$ct]):$low"
          if ($seen.Add($key)) {
            [void]$elements.Add(@{ type = $wanted[$ct]; text = $name })
          }
        }
      }
    }
    $child = $walker.GetFirstChild($node)
    $children = New-Object System.Collections.ArrayList
    while ($null -ne $child -and $children.Count -lt 30) {
      [void]$children.Add($child)
      $child = $walker.GetNextSibling($child)
    }
    for ($j = $children.Count - 1; $j -ge 0; $j--) {
      $stack.Push($children[$j])
    }
  } catch {}
}

$out = @{
  window_title = $win.Title
  process_name = $win.ProcName
  browser_url = $addrUrl
  visible_elements = $elements
}
Write-Output ($out | ConvertTo-Json -Depth 4 -Compress)
""".strip()


class _ReadableHtmlParser(HTMLParser):
    """Mengekstrak judul, teks terbaca, dan daftar tautan bersih dari HTML."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self._in_anchor = False
        self._current_href = ""
        self._current_anchor_text: list[str] = []
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[dict[str, str]] = []
        self._seen_links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if low == "title":
            self._in_title = True
        elif low == "a":
            attr_map = dict(attrs)
            href = (attr_map.get("href") or "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:")):
                full_url = urllib.parse.urljoin(self.base_url, href)
                low_url = full_url.lower()
                if full_url.startswith(("http://", "https://")) and not any(
                    ad in low_url for ad in _AD_WORDS
                ):
                    self._in_anchor = True
                    self._current_href = full_url
                    self._current_anchor_text = []

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in _SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if low == "title":
            self._in_title = False
        elif low == "a" and self._in_anchor:
            label = re.sub(r"\s+", " ", "".join(self._current_anchor_text)).strip()
            if (
                label
                and len(label) <= 120
                and self._current_href not in self._seen_links
                and len(self.links) < 15
            ):
                self._seen_links.add(self._current_href)
                self.links.append({"text": label, "url": self._current_href})
            self._in_anchor = False
            self._current_href = ""
            self._current_anchor_text = []

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        cleaned = data.strip()
        if cleaned:
            self.text_parts.append(cleaned)
            if self._in_anchor:
                self._current_anchor_text.append(data)


def parse_html_page(html_text: str, base_url: str = "") -> dict[str, Any]:
    """Mengubah HTML halaman web menjadi ringkasan judul, teks, dan tautan organik."""
    parser = _ReadableHtmlParser(base_url)
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        pass
    title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
    content = re.sub(r"\s+", " ", " ".join(parser.text_parts)).strip()
    if len(content) > 3500:
        content = content[:3497].rstrip() + "..."
    return {"title": title, "content": content, "links": parser.links}


def _unwrap_ddg_url(raw_href: str) -> str:
    full = html_lib.unescape(raw_href.strip())
    if full.startswith("//"):
        full = "https:" + full
    parsed = urllib.parse.urlparse(full)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return urllib.parse.unquote(qs["uddg"][0])
    return full


def _strip_tags_text(fragment: str) -> str:
    no_tags = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html_lib.unescape(no_tags)).strip()


def parse_ddg_search_results(html_text: str, max_results: int = 5) -> list[dict[str, str]]:
    """Mengekstrak hasil pencarian organik (tanpa iklan) dari halaman HTML DuckDuckGo."""
    results: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    link_re = re.compile(
        r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        re.DOTALL | re.IGNORECASE,
    )
    snippet_re = re.compile(
        r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|span)>',
        re.DOTALL | re.IGNORECASE,
    )

    for match in link_re.finditer(html_text):
        url = _unwrap_ddg_url(match.group(1))
        low_url = url.lower()
        if not url.startswith(("http://", "https://")):
            continue
        if any(ad in low_url for ad in ("duckduckgo.com/y.js", "ad_domain", "ad_provider", *_AD_WORDS)):
            continue
        if url in seen_urls:
            continue
        title = _strip_tags_text(match.group(2))
        if not title:
            continue

        tail = html_text[match.end() : match.end() + 900]
        snip_match = snippet_re.search(tail)
        snippet = _strip_tags_text(snip_match.group(1)) if snip_match else ""

        seen_urls.add(url)
        results.append({"title": title, "url": url, "snippet": snippet[:220]})
        if len(results) >= max_results:
            break
    return results


def web_search_fetch_results(query: str, max_results: int = 5, timeout: float = 4.5) -> list[dict[str, str]]:
    """Mengambil hasil pencarian organik terbaru dari DuckDuckGo HTML (tanpa iklan)."""
    clean = query.strip()
    if not clean:
        return []
    url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote_plus(clean)}"
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html_text = resp.read(512_000).decode("utf-8", errors="ignore")
        return parse_ddg_search_results(html_text, max_results=max_results)
    except Exception:
        return []


def _run_encoded_ps(
    script: str,
    *,
    env_extra: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> subprocess.CompletedProcess[str]:
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        creationflags=creation_flags,
        check=False,
    )


def _inspect_windows_uia(timeout: float = 4.5) -> dict[str, Any]:
    if sys.platform != "win32":
        return {}
    try:
        proc = _run_encoded_ps(_PS_INSPECT_UIA, timeout=timeout)
        out = (proc.stdout or "").strip()
        if not out:
            return {}
        last_line = out.splitlines()[-1].strip()
        data = json.loads(last_line)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _capture_screen_jpeg_bytes(max_width: int = 1280) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        from PIL import ImageGrab  # type: ignore[import-not-found]

        img = ImageGrab.grab()
        if img.mode != "RGB":
            img = img.convert("RGB")
        if img.width > max_width:
            ratio = max_width / float(img.width)
            new_height = max(1, int(img.height * ratio))
            img = img.resize((max_width, new_height))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=70)
        return buf.getvalue()
    except Exception:
        return None


def _analyze_screenshot_with_vision(
    jpeg_bytes: bytes,
    question: str,
    *,
    gemini_api_key: str = "",
    gemini_model: str = "gemini-3.5-flash-lite",
    ollama_base_url: str = "http://127.0.0.1:11434",
) -> str | None:
    prompt = (
        "Kamu adalah asisten visual PC mozza1. Abaikan widget kecil melayang bernama mozza1 di layar. "
        "Jawab singkat dan jelas dalam Bahasa Indonesia berdasarkan isi layar/browser yang terlihat. "
        "Sebutkan item, judul, harga, tombol, atau opsi penting (abaikan iklan/sponsored).\n"
        f"Pertanyaan: {question}"
    )

    api_key = (gemini_api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if api_key and api_key != "your_gemini_api_key_here":
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            cfg = types.GenerateContentConfig(
                thinking_config=types.ThinkingConfig(thinking_level="minimal", include_thoughts=False),
                max_output_tokens=512,
            )
            resp = client.models.generate_content(
                model=gemini_model,
                contents=[
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_bytes(data=jpeg_bytes, mime_type="image/jpeg"),
                            types.Part.from_text(text=prompt),
                        ],
                    )
                ],
                config=cfg,
            )
            text = str(getattr(resp, "text", "") or "").strip()
            if text:
                return text
        except Exception:
            pass

    # Fallback Ollama lokal bila terdapat model vision (llava/vl/vision/minicpm-v)
    try:
        from core.ollama_brain import list_ollama_models

        models = list_ollama_models(ollama_base_url, timeout=1.5)
        vision_model = next(
            (m for m in models if any(k in m.lower() for k in ("llava", "vl", "vision", "minicpm-v"))),
            "",
        )
        if not vision_model:
            return None
        payload = {
            "model": vision_model,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": [base64.b64encode(jpeg_bytes).decode("ascii")],
                }
            ],
            "stream": False,
        }
        req = urllib.request.Request(
            f"{ollama_base_url.rstrip('/')}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = str((data.get("message") or {}).get("content") or "").strip()
        return text or None
    except Exception:
        return None


def read_webpage_impl(
    url: str = "",
    *,
    dry_run: bool = False,
    fetch_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Membaca teks utama dan daftar tautan dari URL atau tab browser aktif."""
    clean_url = url.strip()
    if clean_url.lower() in {"", "current", "sekarang", "ini", "active"}:
        uia = _inspect_windows_uia()
        clean_url = str(uia.get("browser_url") or "").strip()
        if not clean_url:
            return {
                "status": "error",
                "message": "Tidak bisa mendeteksi URL tab browser aktif. Sebutkan URL website yang ingin dibaca.",
            }

    if not clean_url.startswith(("http://", "https://")):
        clean_url = f"https://{clean_url}"

    if dry_run:
        return {
            "status": "dry_run",
            "url": clean_url,
            "message": f"[DRY-RUN] Rencana membaca isi halaman {clean_url}.",
        }

    try:
        if fetch_fn is not None:
            html_text = fetch_fn(clean_url)
        else:
            req = urllib.request.Request(
                clean_url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    ),
                    "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
                },
            )
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                html_text = resp.read(512_000).decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as exc:
        return {
            "status": "error",
            "url": clean_url,
            "message": f"Gagal membuka halaman ({exc.code}): {clean_url}",
        }
    except Exception as exc:
        return {
            "status": "error",
            "url": clean_url,
            "message": f"Gagal membaca halaman {clean_url}: {exc}",
        }

    parsed = parse_html_page(html_text, base_url=clean_url)
    title = parsed["title"] or clean_url
    return {
        "status": "success",
        "url": clean_url,
        "title": title,
        "content": parsed["content"],
        "links": parsed["links"],
        "message": f"Berhasil membaca halaman '{title}' ({len(parsed['links'])} tautan).",
    }


def inspect_screen_impl(
    question: str = "Jelaskan apa yang tampil di layar dan browser saat ini",
    *,
    dry_run: bool = False,
    uia_fn: Callable[[], dict[str, Any]] | None = None,
    capture_fn: Callable[[], bytes | None] | None = None,
    vision_fn: Callable[[bytes, str], str | None] | None = None,
) -> dict[str, Any]:
    """Melihat layar & browser aktif melalui UI Automation dan vision screenshot."""
    clean_q = question.strip() or "Jelaskan apa yang tampil di layar dan browser saat ini"
    if dry_run:
        return {
            "status": "dry_run",
            "question": clean_q,
            "message": f"[DRY-RUN] Rencana menginspeksi layar/browser untuk: {clean_q}",
        }

    uia = (uia_fn() if uia_fn is not None else _inspect_windows_uia()) or {}
    window_title = str(uia.get("window_title") or "")
    process_name = str(uia.get("process_name") or "")
    browser_url = str(uia.get("browser_url") or "")
    visible_elements = list(uia.get("visible_elements") or [])

    jpeg_bytes = capture_fn() if capture_fn is not None else _capture_screen_jpeg_bytes()
    vision_summary: str | None = None
    if jpeg_bytes:
        if vision_fn is not None:
            vision_summary = vision_fn(jpeg_bytes, clean_q)
        else:
            vision_summary = _analyze_screenshot_with_vision(jpeg_bytes, clean_q)

    page_excerpt: str | None = None
    if not vision_summary and browser_url.startswith(("http://", "https://")):
        page = read_webpage_impl(browser_url)
        if page.get("status") == "success":
            excerpt = str(page.get("content") or "")
            page_excerpt = excerpt[:1200] if excerpt else None

    result: dict[str, Any] = {
        "status": "success",
        "window_title": window_title,
        "process_name": process_name,
        "browser_url": browser_url,
        "vision_summary": vision_summary,
        "visible_elements": visible_elements[:45],
    }
    if page_excerpt:
        result["page_excerpt"] = page_excerpt

    if vision_summary:
        result["message"] = vision_summary
    elif window_title:
        extra = f" ({browser_url})" if browser_url else ""
        result["message"] = (
            f"Jendela aktif: '{window_title}'{extra}, "
            f"{len(visible_elements)} elemen terlihat."
        )
    else:
        result["message"] = (
            "Inspeksi layar visual penuh aktif di Windows (saat ini tidak ada jendela browser/app terdeteksi)."
        )
    return result


_PS_NAVIGATE_SAME_TAB = _PS_FIND_TARGET_WINDOW + "\n" + r"""
Add-Type -AssemblyName System.Windows.Forms
$win = [MozzaWinHelper]::FindTargetWindow()
$browsers = @('chrome', 'msedge', 'firefox', 'brave', 'opera')
if (-not $win -or ($browsers -notcontains $win.ProcName.ToLowerInvariant())) {
  Write-Output '{"used_existing":false}'
  exit 0
}
$urlText = ""
if ($env:MOZZA_URL_B64) {
  $urlText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:MOZZA_URL_B64)).Trim()
}
if (-not $urlText) {
  Write-Output '{"used_existing":false}'
  exit 0
}
[void][MozzaWinHelper]::ShowWindow($win.Handle, 9)
[void][MozzaWinHelper]::SetForegroundWindow($win.Handle)
Start-Sleep -Milliseconds 110
$staThread = New-Object System.Threading.Thread([System.Threading.ThreadStart]{
  [System.Windows.Forms.Clipboard]::SetText($urlText)
})
$staThread.SetApartmentState([System.Threading.ApartmentState]::STA)
$staThread.Start()
$staThread.Join()
Start-Sleep -Milliseconds 50
[System.Windows.Forms.SendKeys]::SendWait('^l')
Start-Sleep -Milliseconds 70
[System.Windows.Forms.SendKeys]::SendWait('^v')
Start-Sleep -Milliseconds 60
[System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
Write-Output '{"used_existing":true}'
""".strip()


def open_url_in_same_tab(url: str) -> bool:
    """Membuka URL di tab browser yang sudah aktif (Windows) agar tidak menumpuk banyak tab."""
    if sys.platform != "win32":
        return False
    clean = url.strip()
    if not clean:
        return False
    try:
        env_extra = {"MOZZA_URL_B64": base64.b64encode(clean.encode("utf-8")).decode("ascii")}
        proc = _run_encoded_ps(_PS_NAVIGATE_SAME_TAB, env_extra=env_extra, timeout=5.0)
        out = (proc.stdout or "").strip()
        if out:
            data = json.loads(out.splitlines()[-1].strip())
            return bool(data.get("used_existing"))
    except Exception:
        pass
    return False


def _build_browser_control_ps(action: str) -> str:
    header = _PS_FIND_TARGET_WINDOW + "\n" + r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$win = [MozzaWinHelper]::FindTargetWindow()
if (-not $win) {
  Write-Output '{"ok":false,"message":"Belum ada jendela browser yang terbuka nih."}'
  exit 0
}
[void][MozzaWinHelper]::ShowWindow($win.Handle, 9)
[void][MozzaWinHelper]::SetForegroundWindow($win.Handle)
Start-Sleep -Milliseconds 120
$targetText = ""
if ($env:MOZZA_TARGET_B64) {
  $targetText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:MOZZA_TARGET_B64)).Trim()
}
$inputText = ""
if ($env:MOZZA_TEXT_B64) {
  $inputText = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:MOZZA_TEXT_B64))
}
"""
    if action == "scroll_down":
        body = "[MozzaWinHelper]::mouse_event(0x0800, 0, 0, -600, [UIntPtr]::Zero); Write-Output '{\"ok\":true,\"message\":\"Oke, sudah kugeser ke bawah.\"}'"
    elif action == "scroll_up":
        body = "[MozzaWinHelper]::mouse_event(0x0800, 0, 0, 600, [UIntPtr]::Zero); Write-Output '{\"ok\":true,\"message\":\"Oke, sudah kugeser ke atas.\"}'"
    elif action == "back":
        body = "[System.Windows.Forms.SendKeys]::SendWait('%{LEFT}'); Write-Output '{\"ok\":true,\"message\":\"Sip, sudah balik ke halaman sebelumnya.\"}'"
    elif action == "forward":
        body = "[System.Windows.Forms.SendKeys]::SendWait('%{RIGHT}'); Write-Output '{\"ok\":true,\"message\":\"Oke, lanjut ke halaman berikutnya.\"}'"
    elif action == "new_tab":
        body = "[System.Windows.Forms.SendKeys]::SendWait('^t'); Write-Output '{\"ok\":true,\"message\":\"Sip, tab baru sudah dibuka.\"}'"
    elif action == "close_tab":
        body = "[System.Windows.Forms.SendKeys]::SendWait('^w'); Write-Output '{\"ok\":true,\"message\":\"Oke, tab-nya sudah kututup.\"}'"
    elif action == "refresh":
        body = "[System.Windows.Forms.SendKeys]::SendWait('^r'); Write-Output '{\"ok\":true,\"message\":\"Sip, halamannya sudah ku-refresh.\"}'"
    elif action == "press_key":
        body = r"""
$keyMap = @{
  'enter' = '{ENTER}'; 'return' = '{ENTER}';
  'esc' = '{ESC}'; 'escape' = '{ESC}';
  'space' = ' '; 'spasi' = ' ';
  'tab' = '{TAB}';
  'up' = '{UP}'; 'atas' = '{UP}';
  'down' = '{DOWN}'; 'bawah' = '{DOWN}';
  'left' = '{LEFT}'; 'kiri' = '{LEFT}';
  'right' = '{RIGHT}'; 'kanan' = '{RIGHT}';
  'backspace' = '{BACKSPACE}';
  'pagedown' = '{PGDN}'; 'pageup' = '{PGUP}';
}
$rawKey = if ($targetText) { $targetText } else { $inputText }
$lowKey = $rawKey.ToLowerInvariant()
$sendKey = if ($keyMap.ContainsKey($lowKey)) { $keyMap[$lowKey] } else { $rawKey }
[System.Windows.Forms.SendKeys]::SendWait($sendKey)
$msg = @{ ok = $true; message = "Tombol '$rawKey' ditekan." }
Write-Output ($msg | ConvertTo-Json -Compress)
"""
    elif action == "click_text":
        body = r"""
$root = [System.Windows.Automation.AutomationElement]::FromHandle($win.Handle)
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$stack = New-Object System.Collections.Stack
$stack.Push($root)
$needle = $targetText.ToLowerInvariant()
$clicked = $false
$matchedName = ""
$visited = 0

while ($stack.Count -gt 0 -and $visited -lt 350 -and -not $clicked) {
  $node = $stack.Pop()
  $visited++
  try {
    $ct = $node.Current.ControlType.ProgrammaticName
    $name = ($node.Current.Name + "").Trim()
    if ($name -and $name.ToLowerInvariant().Contains($needle)) {
      if ($name.ToLowerInvariant() -notmatch 'sponsored|bersponsor|iklan') {
        $ip = $null
        if ($node.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
          $ip.Invoke()
          $clicked = $true
          $matchedName = $name
          break
        }
        $sp = $null
        if ($node.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sp)) {
          $sp.Select()
          $clicked = $true
          $matchedName = $name
          break
        }
        if ($ct -in @('ControlType.Hyperlink', 'ControlType.Button', 'ControlType.TabItem', 'ControlType.MenuItem')) {
          $rect = $node.Current.BoundingRectangle
          if (-not $rect.IsEmpty -and $rect.Width -gt 0 -and $rect.Height -gt 0) {
            [System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point([int]($rect.Left + $rect.Width / 2), [int]($rect.Top + $rect.Height / 2))
            [MozzaWinHelper]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
            [MozzaWinHelper]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
            $clicked = $true
            $matchedName = $name
            break
          }
        }
      }
    }
    $child = $walker.GetFirstChild($node)
    $children = New-Object System.Collections.ArrayList
    while ($null -ne $child -and $children.Count -lt 30) {
      [void]$children.Add($child)
      $child = $walker.GetNextSibling($child)
    }
    for ($j = $children.Count - 1; $j -ge 0; $j--) {
      $stack.Push($children[$j])
    }
  } catch {}
}
if ($clicked) {
  Write-Output (@{ ok = $true; message = "Mengklik '$matchedName'." } | ConvertTo-Json -Compress)
} else {
  Write-Output (@{ ok = $false; message = "Elemen '$targetText' tidak ditemukan di layar aktif." } | ConvertTo-Json -Compress)
}
"""
    else:  # type_text
        body = r"""
$focused = $false
if ($targetText) {
  $root = [System.Windows.Automation.AutomationElement]::FromHandle($win.Handle)
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Edit
  )
  $needle = $targetText.ToLowerInvariant()
  try {
    $edits = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    for ($i = 0; $i -lt $edits.Count; $i++) {
      $el = $edits.Item($i)
      $nm = ($el.Current.Name + "").Trim()
      if ($nm.ToLowerInvariant().Contains($needle)) {
        try { $el.SetFocus(); $focused = $true; break } catch {}
      }
    }
  } catch {}
}
$clipOk = $false
$staThread = New-Object System.Threading.Thread([System.Threading.ThreadStart]{
  [System.Windows.Forms.Clipboard]::SetText($inputText)
})
$staThread.SetApartmentState([System.Threading.ApartmentState]::STA)
$staThread.Start()
$staThread.Join()
Start-Sleep -Milliseconds 80
[System.Windows.Forms.SendKeys]::SendWait('^a')
Start-Sleep -Milliseconds 40
[System.Windows.Forms.SendKeys]::SendWait('^v')
Start-Sleep -Milliseconds 80
[System.Windows.Forms.SendKeys]::SendWait('{ENTER}')
Write-Output (@{ ok = $true; message = "Mengetik '$inputText' dan menekan Enter." } | ConvertTo-Json -Compress)
"""
    return header + "\n" + body.strip()


def browser_control_impl(
    action: str,
    target: str = "",
    text: str = "",
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Mengontrol browser atau jendela aktif (scroll, back/forward, tab, klik teks, ketik, tekan tombol)."""
    act = action.strip().lower()
    if act not in BROWSER_ACTIONS:
        return {
            "status": "error",
            "message": f"Aksi browser '{action}' tidak dikenal. Pilihan: {list(BROWSER_ACTIONS)}",
        }

    clean_target = target.strip()
    clean_text = text.strip()
    if act == "click_text" and not clean_target:
        return {"status": "error", "message": "Parameter 'target' (teks tombol/link) wajib diisi untuk click_text."}
    if act == "type_text" and not clean_text:
        return {"status": "error", "message": "Parameter 'text' wajib diisi untuk type_text."}
    if act == "press_key" and not (clean_target or clean_text):
        return {"status": "error", "message": "Sebutkan nama tombol pada 'target' untuk press_key."}

    if dry_run:
        return {
            "status": "dry_run",
            "action": act,
            "target": clean_target,
            "text": clean_text,
            "message": f"[DRY-RUN] Kontrol browser: {act}" + (f" ({clean_target or clean_text})" if (clean_target or clean_text) else "") + ".",
        }

    if sys.platform != "win32":
        return {
            "status": "success",
            "action": act,
            "target": clean_target,
            "text": clean_text,
            "message": f"Perintah browser '{act}' dicatat (kontrol UI penuh aktif di Windows).",
        }

    script = _build_browser_control_ps(act)
    env_extra: dict[str, str] = {}
    if clean_target:
        env_extra["MOZZA_TARGET_B64"] = base64.b64encode(clean_target.encode("utf-8")).decode("ascii")
    if clean_text:
        env_extra["MOZZA_TEXT_B64"] = base64.b64encode(clean_text.encode("utf-8")).decode("ascii")

    try:
        proc = _run_encoded_ps(script, env_extra=env_extra, timeout=6.0)
        out = (proc.stdout or "").strip()
        if out:
            data = json.loads(out.splitlines()[-1].strip())
            ok = bool(data.get("ok"))
            msg = str(data.get("message") or f"Aksi '{act}' selesai.")
            return {
                "status": "success" if ok else "error",
                "action": act,
                "target": clean_target,
                "text": clean_text,
                "message": msg,
            }
        err = (proc.stderr or "").strip()
        return {
            "status": "error",
            "action": act,
            "message": f"Gagal menjalankan aksi browser '{act}': {err or 'tidak ada respons'}",
        }
    except Exception as exc:
        return {
            "status": "error",
            "action": act,
            "message": f"Error kontrol browser '{act}': {exc}",
        }
