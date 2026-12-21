"""Umpan balik visual (status & warna) serta TTS Windows terisolasi non-blocking untuk mozza1."""

from __future__ import annotations

import base64
import ctypes
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable

try:
    import edge_tts  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    edge_tts = None

try:
    import pyttsx3  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    pyttsx3 = None

DEFAULT_TTS_VOICE = "id-ID-GadisNeural"
_BRACKET_PREFIX_RE = re.compile(r"^\[[^\]]+\]\s*")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s,;]+")
_MD_RE = re.compile(r"[*_`#>~]+")

_PS_PLAY_MP3 = r"""
$ErrorActionPreference = 'SilentlyContinue'
$file = $env:MOZZA_TTS_FILE
if (-not $file -or -not (Test-Path $file)) { exit 1 }

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public class MozzaMci {
  [DllImport("winmm.dll", CharSet = CharSet.Unicode)]
  public static extern int mciSendString(string command, StringBuilder ret, int retLen, IntPtr hwnd);
}
'@

$alias = "mozzatts"
[void][MozzaMci]::mciSendString("close $alias", $null, 0, [IntPtr]::Zero)
$rc = [MozzaMci]::mciSendString("open `"$file`" type mpegvideo alias $alias", $null, 0, [IntPtr]::Zero)
if ($rc -eq 0) {
  [void][MozzaMci]::mciSendString("setaudio $alias volume to 1000", $null, 0, [IntPtr]::Zero)
  $playRc = [MozzaMci]::mciSendString("play $alias wait", $null, 0, [IntPtr]::Zero)
  [void][MozzaMci]::mciSendString("close $alias", $null, 0, [IntPtr]::Zero)
  if ($playRc -eq 0) { exit 0 }
}

Add-Type -AssemblyName PresentationCore
$p = New-Object System.Windows.Media.MediaPlayer
$p.Volume = 1.0
$p.Open([Uri]::new($file))
$sw = [Diagnostics.Stopwatch]::StartNew()
while (-not $p.NaturalDuration.HasTimeSpan -and $sw.ElapsedMilliseconds -lt 4000) { Start-Sleep -Milliseconds 50 }
if (-not $p.NaturalDuration.HasTimeSpan) { $p.Close(); exit 1 }
$durMs = [Math]::Min([int]$p.NaturalDuration.TimeSpan.TotalMilliseconds + 250, 22000)
$p.Play()
Start-Sleep -Milliseconds $durMs
$p.Stop()
$p.Close()
exit 0
""".strip()


def _resolve_python_cli() -> str:
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "pythonw.exe":
        py_cli = exe.with_name("python.exe")
        if py_cli.exists():
            return str(py_cli)
    return str(exe)

_PS_TTS_LOOP = r"""
$ErrorActionPreference = 'Stop'
$mode = ''
$synth = $null
$sapi = $null

try {
  Add-Type -AssemblyName System.Speech
  $candidate = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $voices = @($candidate.GetInstalledVoices() | Where-Object { $_.Enabled })
  if ($voices.Count -gt 0) {
    $synth = $candidate
    $synth.Volume = 100
    $synth.Rate = 1
    $synth.SetOutputToDefaultAudioDevice()
    foreach ($v in $voices) {
      if ($v.VoiceInfo.Culture.Name -like 'id*' -or $v.VoiceInfo.Name -match 'Indonesia|Andika|Gadis|Ardi') {
        $synth.SelectVoice($v.VoiceInfo.Name)
        break
      }
    }
    $mode = 'dotnet'
  }
} catch {
  $synth = $null
}

if (-not $synth) {
  $sapi = New-Object -ComObject SAPI.SpVoice
  $sapi.Volume = 100
  $sapi.Rate = 1
  foreach ($tok in $sapi.GetVoices()) {
    $desc = $tok.GetDescription()
    if ($desc -match 'Indonesia|Andika|Gadis|Ardi|id-ID') {
      $sapi.Voice = $tok
      break
    }
  }
  $mode = 'sapi'
}

[Console]::Out.WriteLine("READY:$mode")
[Console]::Out.Flush()

while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  $b64 = $line.Trim()
  if ($b64.Length -eq 0) { continue }
  try {
    $bytes = [Convert]::FromBase64String($b64)
    $text = [Text.Encoding]::UTF8.GetString($bytes)
    if ($synth) {
      $synth.SetOutputToDefaultAudioDevice()
      $synth.Speak($text)
    } else {
      [void]$sapi.Speak($text, 0)
    }
  } catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    [Console]::Error.Flush()
  }
}

if ($synth) { $synth.Dispose() }
""".strip()


def clean_speech_text(text: str, max_len: int = 260) -> str:
    """Membersihkan prefix tool, URL, path Windows, dan markdown agar enak dibacakan TTS."""
    cleaned = _BRACKET_PREFIX_RE.sub("", text.strip())
    cleaned = _URL_RE.sub("", cleaned)
    cleaned = _WIN_PATH_RE.sub("", cleaned)
    cleaned = _MD_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


def _encode_ps_command(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


class _WindowsPowerShellTts:
    """Proses PowerShell persisten tersembunyi untuk memutar suara System.Speech / SAPI.SpVoice."""

    def __init__(self, popen_fn: Callable[..., subprocess.Popen[str]] | None = None) -> None:
        self._popen_fn = popen_fn or subprocess.Popen
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self.last_error: str | None = None

    def _start_locked(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            encoded = _encode_ps_command(_PS_TTS_LOOP)
            proc = self._popen_fn(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-EncodedCommand",
                    encoded,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creation_flags,
            )
            self._proc = proc
            return proc.stdin is not None
        except Exception as exc:
            self.last_error = str(exc)
            self._proc = None
            return False

    def speak(self, text: str) -> bool:
        if not text.strip():
            return False
        payload = base64.b64encode(text.encode("utf-8")).decode("ascii") + "\n"
        with self._lock:
            if not self._start_locked():
                return False
            assert self._proc is not None and self._proc.stdin is not None
            try:
                self._proc.stdin.write(payload)
                self._proc.stdin.flush()
                return True
            except Exception as exc:
                self.last_error = str(exc)
                self._close_locked()
                return False

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
        if proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._close_locked()


def _speak_pyttsx3_once(text: str) -> bool:
    """Fallback pyttsx3 dengan inisialisasi COM Windows per pemanggilan."""
    if pyttsx3 is None:
        return False
    com_initialized = False
    if sys.platform == "win32":
        try:
            ctypes.windll.ole32.CoInitialize(0)  # type: ignore[attr-defined]
            com_initialized = True
        except Exception:
            pass
    try:
        engine = pyttsx3.init()
        engine.setProperty("rate", 175)
        engine.setProperty("volume", 1.0)
        engine.say(text)
        engine.runAndWait()
        try:
            engine.stop()
        except Exception:
            pass
        return True
    except Exception:
        return False
    finally:
        if com_initialized:
            try:
                ctypes.windll.ole32.CoUninitialize()  # type: ignore[attr-defined]
            except Exception:
                pass


class WidgetState(str, Enum):
    """Status visual widget melayang sesuai spesifikasi."""

    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    EXECUTING = "executing"
    CONFIRMING = "confirming"


@dataclass(frozen=True, slots=True)
class StateVisualSpec:
    primary_color: str
    border_color: str
    label: str


STATE_VISUALS: dict[WidgetState, StateVisualSpec] = {
    WidgetState.IDLE: StateVisualSpec(
        primary_color="#334155",
        border_color="#475569",
        label="Siap (Ctrl+Space)",
    ),
    WidgetState.LISTENING: StateVisualSpec(
        primary_color="#0ea5e9",
        border_color="#38bdf8",
        label="Mendengarkan...",
    ),
    WidgetState.THINKING: StateVisualSpec(
        primary_color="#eab308",
        border_color="#facc15",
        label="Memikirkan...",
    ),
    WidgetState.EXECUTING: StateVisualSpec(
        primary_color="#16a34a",
        border_color="#4ade80",
        label="Menjalankan...",
    ),
    WidgetState.CONFIRMING: StateVisualSpec(
        primary_color="#ea580c",
        border_color="#fb923c",
        label="Butuh Konfirmasi",
    ),
}


class TtsSpeaker:
    """Pemutar TTS suara cewek natural (edge-tts id-ID-GadisNeural) terisolasi dengan fallback offline."""

    def __init__(
        self,
        enabled: bool = True,
        *,
        voice: str = DEFAULT_TTS_VOICE,
        speak_fn: Callable[[str], bool] | None = None,
        popen_fn: Callable[..., subprocess.Popen[bytes]] | None = None,
    ) -> None:
        self.enabled = enabled
        self.voice = (voice or DEFAULT_TTS_VOICE).strip() or DEFAULT_TTS_VOICE
        self._speak_fn = speak_fn
        self._popen_fn = popen_fn or subprocess.Popen
        self._custom_popen = popen_fn is not None
        self.last_error: str | None = None
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._interrupted_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._active_proc: subprocess.Popen[bytes] | None = None
        self._worker: threading.Thread | None = None
        self._win_tts: _WindowsPowerShellTts | None = (
            _WindowsPowerShellTts() if (speak_fn is None and sys.platform == "win32") else None
        )
        self._lock = threading.Lock()
        if self.enabled:
            self._ensure_worker_started()

    def _has_backend(self) -> bool:
        return (
            self._speak_fn is not None
            or self._custom_popen
            or edge_tts is not None
            or sys.platform == "win32"
            or pyttsx3 is not None
        )

    def _ensure_worker_started(self) -> None:
        with self._lock:
            if not self._has_backend():
                return
            if self._worker is not None and self._worker.is_alive():
                return
            self._stop_event.clear()
            self._worker = threading.Thread(target=self._run_loop, daemon=True)
            self._worker.start()

    def _terminate_active_proc(self) -> None:
        with self._proc_lock:
            proc = self._active_proc
            self._active_proc = None
            if proc is not None:
                self._interrupted_event.set()
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _run_managed_process(
        self,
        cmd: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: float = 15.0,
    ) -> int:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc: subprocess.Popen[bytes] | None = None
        try:
            proc = self._popen_fn(
                cmd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            with self._proc_lock:
                if self._stop_event.is_set() or self._interrupted_event.is_set():
                    proc.kill()
                    return -1
                self._active_proc = proc
            return int(proc.wait(timeout=timeout))
        except Exception as exc:
            self.last_error = str(exc)
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return -1
        finally:
            with self._proc_lock:
                if self._active_proc is proc:
                    self._active_proc = None

    def _play_mp3_file(self, mp3_path: str) -> bool:
        """Memutar file MP3 di subprocess tersembunyi tanpa mengganggu thread GUI PyQt6."""
        if sys.platform == "win32":
            env = {**os.environ, "MOZZA_TTS_FILE": mp3_path}
            rc = self._run_managed_process(
                ["powershell", "-STA", "-NoProfile", "-NonInteractive", "-Command", _PS_PLAY_MP3],
                env=env,
                timeout=25.0,
            )
            return rc == 0

        for player in ("ffplay", "mpg123", "afplay"):
            found = shutil.which(player)
            if found:
                cmd = (
                    [found, "-nodisp", "-autoexit", "-loglevel", "quiet", mp3_path]
                    if player == "ffplay"
                    else [found, mp3_path]
                )
                return self._run_managed_process(cmd, timeout=25.0) == 0
        return False

    def _speak_edge_neural(self, text: str) -> bool:
        """Menghasilkan dan memutar suara cewek natural (id-ID-GadisNeural) via subprocess edge_tts."""
        if edge_tts is None and not self._custom_popen:
            return False
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(prefix="mozza_tts_", suffix=".mp3")
            os.close(fd)
            rc = self._run_managed_process(
                [
                    _resolve_python_cli(),
                    "-m",
                    "edge_tts",
                    "--voice",
                    self.voice,
                    "--rate=+5%",
                    "--text",
                    text,
                    "--write-media",
                    tmp_path,
                ],
                timeout=12.0,
            )
            if rc != 0 or self._stop_event.is_set() or self._interrupted_event.is_set():
                return False
            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) <= 0:
                return False
            return self._play_mp3_file(tmp_path)
        except Exception as exc:
            self.last_error = str(exc)
            return False
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                text = self._queue.get()
                if text is None or self._stop_event.is_set():
                    break
                if not self.enabled:
                    continue
                self._interrupted_event.clear()
                try:
                    ok = False
                    if self._speak_fn is not None:
                        ok = bool(self._speak_fn(text))
                    else:
                        ok = self._speak_edge_neural(text)
                        if (
                            not ok
                            and not self._stop_event.is_set()
                            and not self._interrupted_event.is_set()
                            and self.enabled
                        ):
                            if sys.platform == "win32" and self._win_tts is not None:
                                ok = self._win_tts.speak(text)
                                if not ok:
                                    self.last_error = self._win_tts.last_error
                                    ok = _speak_pyttsx3_once(text)
                            else:
                                ok = _speak_pyttsx3_once(text)
                    if ok:
                        self.last_error = None
                except Exception as exc:
                    self.last_error = str(exc)
        finally:
            if self._win_tts is not None:
                self._win_tts.close()

    def speak(self, text: str) -> None:
        """Membersihkan teks dan memasukkannya ke antrean TTS (memotong suara lama yang basi)."""
        if not self.enabled:
            return
        clean = clean_speech_text(text)
        if not clean:
            return
        self._ensure_worker_started()
        if self._worker is None:
            return

        saw_sentinel = False
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                saw_sentinel = True
        if saw_sentinel:
            self._queue.put(None)
            return
        self._terminate_active_proc()
        self._queue.put(clean)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if enabled:
            self._ensure_worker_started()
        else:
            self._terminate_active_proc()

    def stop(self) -> None:
        self.enabled = False
        self._stop_event.set()
        self._terminate_active_proc()
        if self._worker is not None:
            self._queue.put(None)
        if self._win_tts is not None:
            self._win_tts.close()
