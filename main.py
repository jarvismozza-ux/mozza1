"""Titik masuk utama mozza1 (Floating Voice Widget PyQt6 & mode CLI)."""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path


def _show_fatal_startup_error(title: str, message: str) -> None:
    base_dir = Path(__file__).resolve().parent
    log_dir = base_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "startup_error.log").write_text(message, encoding="utf-8")
    print(message, file=sys.stderr)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message[-1000:], title, 0x10)
        except Exception:
            pass


try:
    from dotenv import load_dotenv

    from config.settings import load_settings
    from core.agent import MozzaAgent
    from core.registry import ToolRegistry
    from core.safety import load_safety_config
except Exception:
    _show_fatal_startup_error("mozza1 Import Error", traceback.format_exc())
    raise SystemExit(1)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mozza1",
        description="mozza1 — Asisten kontrol PC melayang always-on-top berbasis Gemini AI & suara.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulasi rencana aksi tanpa memindahkan file, membuka app, atau menjalankan skrip.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Jalankan dalam mode CLI terminal tanpa membuka widget PyQt6.",
    )
    parser.add_argument(
        "--once",
        type=str,
        default=None,
        help="Jalankan satu perintah teks langsung lewat CLI lalu keluar.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override nama model (Gemini atau Ollama/Qwen).",
    )
    parser.add_argument(
        "--brain",
        type=str,
        choices=["gemini", "ollama", "qwen"],
        default=None,
        help="Pilih otak AI: 'gemini' atau 'ollama'/'qwen' (lokal).",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Lewati prompt konfirmasi y/n (khusus skrip otomatis).",
    )
    return parser.parse_args(argv)


def _run_cli(agent: MozzaAgent, once_cmd: str | None) -> int:
    if once_cmd is not None:
        res = agent.run_turn(once_cmd)
        print(f"\nmozza1> {res.reply}\n")
        return 0 if not res.errors else 1

    print("\n" + "=" * 56)
    print(f"  mozza1 CLI • Otak: {agent.brain_provider} ({agent.model}) • Dry-Run: {agent.registry.config.dry_run}")
    print("  Ketik 'tools', 'clear', atau 'exit'.")
    print("=" * 56 + "\n")

    while True:
        try:
            text = input("Anda> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nSampai jumpa!")
            return 0
        if not text:
            continue
        if text.lower() in {"exit", "quit", "keluar"}:
            return 0
        if text.lower() == "clear":
            agent.reset_history()
            print("Riwayat direset.\n")
            continue
        if text.lower() == "tools":
            for t in agent.registry.list_tools_summary():
                print(f"  - {t['name']}: {t['description']}")
            print()
            continue
        res = agent.run_turn(text)
        print(f"\nmozza1> {res.reply}\n")


def main(argv: list[str] | None = None) -> int:
    base_dir = Path(__file__).resolve().parent
    env_path = base_dir / ".env"
    load_dotenv(env_path)

    args = parse_args(argv)
    settings = load_settings(
        dry_run=args.dry_run,
        model_override=args.model,
        brain_override=args.brain,
    )
    safety_cfg = load_safety_config(
        dry_run=args.dry_run,
        base_dir=base_dir,
        auto_approve=args.yes,
    )
    registry = ToolRegistry(safety_cfg)

    if args.cli or args.once is not None:
        try:
            agent = MozzaAgent(
                registry=registry,
                brain_provider=settings.brain_provider,
                api_key=settings.gemini_api_key,
                model=settings.gemini_model,
                ollama_base_url=settings.ollama_base_url,
                ollama_model=settings.ollama_model,
            )
        except ValueError as exc:
            print(f"[Konfigurasi Belum Lengkap] {exc}", file=sys.stderr)
            return 1
        return _run_cli(agent, args.once)

    from PyQt6.QtWidgets import QApplication, QInputDialog, QLineEdit, QMessageBox
    from config.settings import save_env_value
    from core.ollama_brain import check_ollama_online
    from ui.floating_widget import FloatingVoiceWidget
    from ui.worker_bridge import WorkerBridge

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    try:
        if (
            settings.brain_provider == "gemini"
            and (not settings.gemini_api_key or settings.gemini_api_key == "your_gemini_api_key_here")
        ):
            if check_ollama_online(settings.ollama_base_url):
                settings.brain_provider = "ollama"
            else:
                key_input, ok = QInputDialog.getText(
                    None,
                    "Setup mozza1 — GEMINI_API_KEY",
                    "GEMINI_API_KEY belum diisi (dan Ollama lokal tidak aktif).\n"
                    "Tempel API key Gemini, atau batalkan untuk memakai Qwen lokal nanti:",
                    QLineEdit.EchoMode.Password,
                )
                if ok and key_input.strip():
                    settings.gemini_api_key = key_input.strip()
                    save_env_value("GEMINI_API_KEY", settings.gemini_api_key, env_path)
                else:
                    QMessageBox.warning(
                        None,
                        "mozza1 — Otak AI Belum Siap",
                        "Nyalakan Ollama (untuk Qwen lokal) atau isi GEMINI_API_KEY di .env.",
                    )
                    return 1

        print("[mozza1] Menginisialisasi agent...", flush=True)
        agent = MozzaAgent(
            registry=registry,
            brain_provider=settings.brain_provider,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            ollama_base_url=settings.ollama_base_url,
            ollama_model=settings.ollama_model,
        )
        print(f"[mozza1] Otak aktif: {agent.brain_provider} ({agent.model})", flush=True)
        bridge = WorkerBridge(agent)
        widget = FloatingVoiceWidget(settings=settings, bridge=bridge)
        widget.show()
        widget.raise_()
        widget.activateWindow()
        print(
            f"[mozza1] Floating widget tampil di posisi ({widget.x()}, {widget.y()}). "
            f"Hotkey: {settings.voice_hotkey}",
            flush=True,
        )
        return app.exec()
    except Exception:
        err_trace = traceback.format_exc()
        log_dir = base_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        err_file = log_dir / "startup_error.log"
        err_file.write_text(err_trace, encoding="utf-8")
        QMessageBox.critical(
            None,
            "mozza1 Gagal Dibuka",
            f"Terjadi error saat menyalakan mozza1.\nDetail tersimpan di:\n{err_file}\n\n{err_trace[-500:]}",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
