"""Titik masuk utama mozza1 (Floating Voice Widget PyQt6 & mode CLI)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv

from config.settings import load_settings
from core.agent import MozzaAgent
from core.registry import ToolRegistry
from core.safety import load_safety_config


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
        help="Override model Gemini (default dari GEMINI_MODEL atau gemini-4-hydrogen).",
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
    print(f"  mozza1 CLI • Model: {agent.model} • Dry-Run: {agent.registry.config.dry_run}")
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
    load_dotenv(base_dir / ".env")

    args = parse_args(argv)
    settings = load_settings(dry_run=args.dry_run, model_override=args.model)
    safety_cfg = load_safety_config(
        dry_run=args.dry_run,
        base_dir=base_dir,
        auto_approve=args.yes,
    )
    registry = ToolRegistry(safety_cfg)

    try:
        agent = MozzaAgent(
            registry=registry,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
        )
    except ValueError as exc:
        print(f"[Konfigurasi Belum Lengkap] {exc}", file=sys.stderr)
        return 1

    if args.cli or args.once is not None:
        return _run_cli(agent, args.once)

    from PyQt6.QtWidgets import QApplication
    from ui.floating_widget import FloatingVoiceWidget
    from ui.worker_bridge import WorkerBridge

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    bridge = WorkerBridge(agent)
    widget = FloatingVoiceWidget(settings=settings, bridge=bridge)
    widget.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
