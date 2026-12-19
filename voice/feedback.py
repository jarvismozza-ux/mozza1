"""Umpan balik visual (status & warna) serta TTS neural terisolasi dalam subprocess."""

from __future__ import annotations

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

DEFAULT_TTS_VOICE = "id-ID-GadisNeural"
_BRACKET_PREFIX_RE = re.compile(r"^\[[^\]]+\]\s*")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s,;]+")
_MD_RE = re.compile(r"[*_`#>~]+")

_PS_PLAY_MP3 = """
Add-Type -AssemblyName PresentationCore
$p = New-Object System.Windows.Media.MediaPlayer
$p.Volume = 1.0
$p.Open([Uri]::new($env:MOZZA_TTS_FILE))
$sw = [Diagnostics.Stopwatch]::StartNew()
while (-not $p.NaturalDuration.HasTimeSpan -and $sw.ElapsedMilliseconds -lt 4000) { Start-Sleep -Milliseconds 50 }
if (-not $p.NaturalDuration.HasTimeSpan) { $p.Close(); exit 1 }
$durMs = [Math]::Min([int]$p.NaturalDuration.TimeSpan.TotalMilliseconds + 200, 20000)
$p.Play()
Start-Sleep -Milliseconds $durMs
$p.Stop()
$p.Close()
""".strip()

_PS_SPEAK_SAPI = """
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
foreach ($v in $s.GetInstalledVoices()) {
  if ($v.Enabled -and ($v.VoiceInfo.Culture.Name -like 'id*' -or $v.VoiceInfo.Name -match 'Indonesia|Gadis|Andika|Ardi')) {
    $s.SelectVoice($v.VoiceInfo.Name); break
  }
}
$s.Rate = 1
$s.Speak($env:MOZZA_TTS_TEXT)
""".strip()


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


def clean_speech_text(text: str) -> str:
    """Membersihkan teks dari simbol teknis/markdown/URL agar terdengar natural saat diucapkan."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    cleaned = _BRACKET_PREFIX_RE.sub("", cleaned)
    cleaned = _URL_RE.sub("tautan tersebut", cleaned)
    cleaned = _WIN_PATH_RE.sub(lambda m: os.path.basename(m.group(0)) or "folder", cleaned)
    cleaned = _MD_RE.sub(" ", cleaned)
    cleaned = cleaned.replace("\n", ". ")
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned[:260]


def _resolve_python_cli(executable: str | None = None) -> str:
    """Memakai python.exe saudara pythonw.exe agar subprocess -m edge_tts memiliki stderr valid."""
    exe = executable or sys.executable
    exe_path = Path(exe)
    if exe_path.name.lower() == "pythonw.exe":
        sibling = exe_path.with_name("python.exe")
        if sibling.exists():
            return str(sibling)
    return exe


class TtsSpeaker:
    """Pemutar TTS non-blocking terisolasi di subprocess tersembunyi (tanpa COM/winmm/asyncio in-process)."""

    def __init__(self, enabled: bool = True, voice: str = DEFAULT_TTS_VOICE) -> None:
        self.enabled = enabled
        self.voice = voice or DEFAULT_TTS_VOICE
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop_event = threading.Event()
        self._proc_lock = threading.Lock()
        self._active_proc: subprocess.Popen[bytes] | None = None
        self._worker: threading.Thread | None = None
        if self.enabled:
            self._ensure_worker()

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._stop_event.clear()
            self._worker = threading.Thread(target=self._run_loop, daemon=True)
            self._worker.start()

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def _terminate_active_proc(self) -> None:
        with self._proc_lock:
            proc = self._active_proc
            self._active_proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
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
            proc = subprocess.Popen(
                cmd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            with self._proc_lock:
                if self._stop_event.is_set():
                    proc.kill()
                    return -1
                self._active_proc = proc
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return -1
        except Exception:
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
        """Memutar file MP3 lewat subprocess tersembunyi tanpa mengganggu proses PyQt6."""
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
        """Menghasilkan dan memutar suara neural Bahasa Indonesia via subprocess edge_tts."""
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
                    "--rate=+6%",
                    "--text",
                    text,
                    "--write-media",
                    tmp_path,
                ],
                timeout=12.0,
            )
            if rc != 0 or self._stop_event.is_set():
                return False
            if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) <= 0:
                return False
            return self._play_mp3_file(tmp_path)
        except Exception:
            return False
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def _speak_offline_fallback(self, text: str) -> bool:
        """Cadangan TTS offline lewat PowerShell System.Speech (Windows) atau espeak/say."""
        if sys.platform == "win32":
            env = {**os.environ, "MOZZA_TTS_TEXT": text}
            rc = self._run_managed_process(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SPEAK_SAPI],
                env=env,
                timeout=20.0,
            )
            return rc == 0

        for cmd_name in ("espeak-ng", "espeak", "say"):
            found = shutil.which(cmd_name)
            if found:
                cmd = [found, "-v", "id", text] if "espeak" in cmd_name else [found, text]
                return self._run_managed_process(cmd, timeout=20.0) == 0
        return False

    def _speak_once(self, text: str) -> None:
        if self._stop_event.is_set() or not self.enabled:
            return
        if self._speak_edge_neural(text):
            return
        if not self._stop_event.is_set() and self.enabled:
            self._speak_offline_fallback(text)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            text = self._queue.get()
            if text is None or self._stop_event.is_set():
                break
            if not self.enabled:
                continue
            try:
                self._speak_once(text)
            except Exception:
                pass

    def speak(self, text: str) -> None:
        """Menambahkan teks yang sudah dibersihkan ke antrean TTS, memotong suara lama bila masih berjalan."""
        if not self.enabled or not text.strip():
            return
        clean = clean_speech_text(text)
        if not clean:
            return
        self._ensure_worker()
        self._drain_queue()
        self._terminate_active_proc()
        self._queue.put(clean)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        if enabled:
            self._ensure_worker()
        else:
            self._drain_queue()
            self._terminate_active_proc()

    def stop(self) -> None:
        self._stop_event.set()
        self._terminate_active_proc()
        self._drain_queue()
        if self._worker is not None and self._worker.is_alive():
            self._queue.put(None)
