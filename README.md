# mozza1 — Asisten Suara & Kontrol PC Melayang Berbasis Gemini AI

**mozza1** adalah asisten kontrol PC lokal dengan antarmuka melayang *always-on-top* (PyQt6) yang ditenagai **Gemini AI terbaru (`google-genai`, default `gemini-4-hydrogen`)** untuk memahami perintah suara/teks langsung dan mengeksekusi aksi PC lewat Function Calling.

## Struktur Proyek

```text
mozza1/
├── main.py                  # Entry point (Widget melayang PyQt6 atau --cli / --dry-run)
├── config/
│   └── settings.py          # Pengaturan widget, hotkey, VAD timeout, TTS, & simpan posisi
├── core/
│   ├── agent.py             # Orkestrasi Gemini AI (teks & audio multimodal) + logs/automation.log
│   ├── registry.py          # Pendaftaran tool Python sebagai Gemini Function Calling Tools
│   └── safety.py            # Validasi allowlist, timeout subprocess, & konfirmasi aksi sensitif
├── ui/
│   ├── floating_widget.py   # Widget 56x56 px (idle) -> bar aktif, draggable, system tray, menu klik kanan
│   └── worker_bridge.py     # QThread non-blocking agar Gemini & tool tidak membekukan GUI
├── voice/
│   ├── listener.py          # Rekam audio sounddevice + VAD (1.5s silence), global hotkey (Ctrl+Space), STT
│   └── feedback.py          # Status visual (Idle/Listening/Thinking/Executing/Confirming) + TTS ringan
├── tools/
│   ├── file_organizer.py    # Lihat isi & rapikan folder berdasarkan ekstensi
│   ├── system_info.py       # Cek CPU, RAM, OS, dan sisa kapasitas disk
│   ├── media_control.py     # Putar lagu (YouTube/Spotify) & kontrol volume/media
│   ├── pc_control.py        # Buka aplikasi, cari web, buka URL, & aksi daya PC (sensitif)
│   └── custom_runner.py     # Jalankan skrip .py dari folder allowlist dengan batas timeout
├── scripts/
│   └── hello_check.py       # Contoh skrip Python aman
├── logs/
│   └── automation.log       # Catatan otomatis seluruh perintah, tool call, & error
├── tests/
│   └── test_mozza1.py       # Suite pengujian unit & integrasi
├── .env.example
└── requirements.txt
```

## 1. Instalasi

```bash
cd mozza1
python3 -m venv .venv

# Linux / macOS:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

## 2. Konfigurasi `.env`

Salin `.env.example` menjadi `.env`, lalu isi `GEMINI_API_KEY`:

```bash
cp .env.example .env
```

Pengaturan penting di `config/settings.py` & `.env`:
- `WIDGET_ALWAYS_ON_TOP = True`
- `WIDGET_OPACITY = 0.92`
- `WIDGET_LAST_POS` (otomatis disimpan saat widget digeser)
- `VOICE_HOTKEY = "ctrl+space"`
- `VOICE_SILENCE_TIMEOUT_SEC = 1.5`
- `ENABLE_TTS_FEEDBACK = True`
- `VOICE_STT_MODE = "gemini_audio"` (kirim audio langsung ke Gemini multimodal, atau `"faster_whisper"` untuk STT lokal)

## 3. Cara Menjalankan

### Mode Widget Melayang (Default)
```bash
python main.py
```
- **Klik kiri singkat** pada pilul `56x56`: mulai/hentikan rekaman suara (atau tekan `Ctrl+Space`).
- **Tarik (drag)**: geser posisi widget ke mana saja (posisi terakhir tersimpan otomatis).
- **Klik kanan**: buka menu cepat (*Pause Listener*, *Ketik Perintah Cepat*, *Buka Aplikasi Utama*, *Pengaturan*, *Keluar*).
- **Status warna**: Abu/biru redup (`Idle`), Biru terang + waveform (`Listening`), Kuning (`Thinking`), Hijau + toast (`Executing`), Oranye + tombol mini **Setujui / Batal** (`Confirming` untuk aksi berisiko seperti merapikan folder, jalankan skrip, atau shutdown PC).

### Mode Simulasi (Dry-Run) & CLI
```bash
python main.py --dry-run
python main.py --cli --dry-run
python main.py --dry-run --once "Putar lagu Mahalini"
```

## 4. Pengujian Lokal

```bash
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
```
