"""Pendaftaran seluruh fungsi Python sebagai Gemini Function Calling Tools untuk mozza1."""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable

from core.safety import SafetyConfig, SecurityError, confirm_action
from tools.browser_vision import (
    browser_control_impl,
    inspect_screen_impl,
    read_webpage_impl,
)
from tools.custom_runner import list_allowed_scripts_impl, run_python_script_impl
from tools.file_organizer import (
    list_folder_contents_impl,
    organize_folder_impl,
    plan_organize_folder,
    search_files_impl,
)
from tools.media_control import control_media_playback, play_track
from tools.pc_control import (
    close_app_impl,
    open_app_impl,
    open_file_impl,
    open_url_impl,
    power_action_impl,
    search_web_impl,
)
from tools.system_info import get_system_status_impl


@dataclass(slots=True)
class RegisteredTool:
    """Metadata satu tool Python yang terdaftar untuk Gemini."""

    name: str
    func: Callable[..., dict[str, Any]]
    sensitive: bool
    description: str
    toast_label: str = ""
    supports_dry_run_preview: bool = False
    preview_builder: Callable[[dict[str, Any]], dict[str, Any]] | None = None


class ToolRegistry:
    """Manajer pendaftaran, schema Gemini, validasi dry-run, dan konfirmasi eksekusi tool."""

    def __init__(self, config: SafetyConfig) -> None:
        self.config = config
        self._tools: dict[str, RegisteredTool] = {}
        self._register_builtin_tools()

    def register_tool(
        self,
        func: Callable[..., dict[str, Any]],
        *,
        sensitive: bool = False,
        description: str | None = None,
        toast_label: str = "",
        supports_dry_run_preview: bool = False,
        preview_builder: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        doc = inspect.getdoc(func) or ""
        summary = description or (doc.splitlines()[0] if doc else func.__name__)
        self._tools[func.__name__] = RegisteredTool(
            name=func.__name__,
            func=func,
            sensitive=sensitive,
            description=summary.strip(),
            toast_label=toast_label or f"Menjalankan {func.__name__}...",
            supports_dry_run_preview=supports_dry_run_preview,
            preview_builder=preview_builder,
        )

    def _register_builtin_tools(self) -> None:
        config = self.config

        def get_system_status(disk_path: str = ".") -> dict[str, Any]:
            """Cek informasi sistem lokal meliputi CPU, RAM, OS, dan sisa kapasitas disk.

            Args:
                disk_path: Path direktori atau drive untuk cek sisa disk. Default '.'.

            Returns:
                Dictionary metrik CPU, RAM, OS, dan kapasitas disk.
            """
            return get_system_status_impl(disk_path=disk_path)

        def list_folder_contents(folder_path: str, include_hidden: bool = False) -> dict[str, Any]:
            """Lihat daftar file dan subfolder di dalam direktori yang diizinkan (read-only).

            Args:
                folder_path: Nama singkat folder ('Downloads', 'Desktop', 'Documents') atau path absolut dalam allowlist.
                include_hidden: Set True untuk menampilkan file tersembunyi.

            Returns:
                Dictionary berisi daftar subfolder dan file beserta kategori ekstensinya.
            """
            return list_folder_contents_impl(
                folder_path=folder_path,
                config=config,
                include_hidden=include_hidden,
            )

        def search_files(query: str, folder_path: str = "") -> dict[str, Any]:
            """Cari file berdasarkan nama atau kata kunci di folder PC (Downloads, Desktop, Documents, Pictures).

            Args:
                query: Kata kunci atau sebagian nama file yang dicari (contoh: '12rb', 'laporan', '.xlsx').
                folder_path: Opsional nama folder spesifik ('Downloads', 'Desktop', 'Documents'), kosongkan untuk cari di semua folder PC yang diizinkan.

            Returns:
                Dictionary daftar file yang cocok beserta path lengkapnya.
            """
            return search_files_impl(query=query, config=config, folder_path=folder_path)

        def organize_folder_by_extension(
            folder_path: str,
            include_hidden: bool = False,
        ) -> dict[str, Any]:
            """Rapikan file di dalam folder ke subfolder kategori berdasarkan ekstensi file.

            Aksi sensitif: memindahkan file dan memerlukan konfirmasi pengguna (atau dry-run).

            Args:
                folder_path: Nama singkat folder ('Downloads', 'Desktop', 'Documents') atau path dalam allowlist.
                include_hidden: Set True jika file tersembunyi juga ikut dipindahkan.

            Returns:
                Dictionary ringkasan rencana (dry-run) atau daftar file yang dipindahkan.
            """
            return organize_folder_impl(
                folder_path=folder_path,
                config=config,
                include_hidden=include_hidden,
                dry_run=config.dry_run,
            )

        def list_allowed_scripts() -> dict[str, Any]:
            """Tampilkan semua skrip Python (.py) yang tersedia di folder allowlist.

            Returns:
                Dictionary daftar nama dan deskripsi skrip yang diizinkan.
            """
            return list_allowed_scripts_impl(config=config)

        def run_python_script(
            script_name: str,
            script_args: list[str] | None = None,
        ) -> dict[str, Any]:
            """Jalankan skrip Python kustom terpilih dari folder allowlist dengan batas timeout.

            Aksi sensitif: menjalankan subprocess eksternal dan memerlukan konfirmasi pengguna.

            Args:
                script_name: Nama file skrip relatif di folder allowlist (contoh: 'hello_check.py').
                script_args: Daftar argumen teks opsional yang diteruskan ke skrip.

            Returns:
                Dictionary hasil eksekusi atau rencana dry-run.
            """
            return run_python_script_impl(
                script_name=script_name,
                config=config,
                script_args=script_args,
                dry_run=config.dry_run,
            )

        def play_music_track(query: str, platform_name: str = "youtube") -> dict[str, Any]:
            """KHUSUS memutar lagu atau musik berdasarkan judul/artis di YouTube atau Spotify.

            JANGAN dipakai untuk mencari barang, mobil, hotel, berita, atau info umum (gunakan `search_web`).

            Args:
                query: Judul lagu atau nama penyanyi.
                platform_name: Platform pemutar ('youtube' atau 'spotify').

            Returns:
                Dictionary status pemutaran beserta URL yang dibuka.
            """
            return play_track(query=query, platform_name=platform_name, dry_run=config.dry_run)

        def control_media(action: str) -> dict[str, Any]:
            """Kontrol pemutaran media atau volume sistem.

            Args:
                action: Salah satu dari 'play_pause', 'next', 'previous', 'volume_up', 'volume_down', 'mute'.

            Returns:
                Dictionary status kontrol media.
            """
            return control_media_playback(action=action, dry_run=config.dry_run)

        def open_app(app_name: str) -> dict[str, Any]:
            """Buka aplikasi desktop lokal berdasarkan nama (misal chrome, notepad, calc, explorer, word, excel, whatsapp, spotify).

            Args:
                app_name: Nama aplikasi yang ingin dibuka.

            Returns:
                Dictionary status pembukaan aplikasi.
            """
            return open_app_impl(app_name=app_name, dry_run=config.dry_run)

        def close_app(app_name: str) -> dict[str, Any]:
            """Tutup aplikasi desktop yang sedang berjalan berdasarkan nama (misal chrome, notepad, word, excel, spotify).

            Args:
                app_name: Nama aplikasi yang ingin ditutup.

            Returns:
                Dictionary status penutupan aplikasi.
            """
            return close_app_impl(app_name=app_name, dry_run=config.dry_run)

        def open_file(file_path: str) -> dict[str, Any]:
            """Buka file lokal (Word, Excel, PDF, gambar, dll) di dalam folder allowlist menggunakan aplikasi default.

            Args:
                file_path: Nama file (contoh: 'laporan.xlsx'), path shortcut (contoh: 'Downloads/tugas.docx'), atau path absolut dalam allowlist.

            Returns:
                Dictionary status pembukaan file.
            """
            return open_file_impl(file_path=file_path, config=config, dry_run=config.dry_run)

        def search_web(query: str) -> dict[str, Any]:
            """Cari informasi atau produk di Google melalui browser default sekaligus mengembalikan hasil organik teratas & URL.

            Args:
                query: Kata kunci atau pertanyaan yang ingin dicari di Google.

            Returns:
                Dictionary status, URL pencarian Google, dan daftar hasil teratas (title, url, snippet).
            """
            return search_web_impl(query=query, dry_run=config.dry_run)

        def open_url(url: str) -> dict[str, Any]:
            """Buka alamat website tertentu di browser default.

            Args:
                url: Alamat URL website (contoh: 'https://youtube.com').

            Returns:
                Dictionary status pembukaan URL.
            """
            return open_url_impl(url=url, dry_run=config.dry_run)

        def inspect_screen(
            question: str = "Jelaskan apa yang sedang tampil di layar dan browser saat ini",
        ) -> dict[str, Any]:
            """Lihat dan analisis isi layar serta browser aktif menggunakan Windows UI Automation dan screenshot vision.

            Args:
                question: Hal spesifik yang ingin dicek atau dibaca dari layar/browser saat ini.

            Returns:
                Dictionary berisi judul jendela aktif, URL browser, ringkasan visual, dan elemen terlihat.
            """
            return inspect_screen_impl(question=question, dry_run=config.dry_run)

        def read_webpage(url: str = "") -> dict[str, Any]:
            """Baca teks utama dan daftar tautan dari URL website atau dari tab browser yang sedang aktif.

            Args:
                url: Alamat URL yang ingin dibaca. Kosongkan (atau isi 'current') untuk membaca tab browser aktif.

            Returns:
                Dictionary judul halaman, isi teks ringkas, dan daftar tautan organik.
            """
            return read_webpage_impl(url=url, dry_run=config.dry_run)

        def browser_control(
            action: str,
            target: str = "",
            text: str = "",
        ) -> dict[str, Any]:
            """Kontrol browser atau jendela aktif (scroll, back/forward, tab baru/tutup, refresh, klik teks, ketik, tekan tombol).

            Args:
                action: Salah satu dari 'scroll_down', 'scroll_up', 'back', 'forward', 'new_tab', 'close_tab', 'refresh', 'click_text', 'type_text', 'press_key'.
                target: Teks tombol/link untuk click_text, nama kolom input untuk type_text, atau nama tombol untuk press_key.
                text: Teks yang ingin diketikkan untuk action='type_text'.

            Returns:
                Dictionary status aksi kontrol browser.
            """
            return browser_control_impl(action=action, target=target, text=text, dry_run=config.dry_run)

        def power_action(action: str) -> dict[str, Any]:
            """Jalankan aksi daya sistem seperti lock, sleep, restart, atau shutdown PC.

            Aksi berisiko tinggi: wajib konfirmasi eksplisit pengguna sebelum dieksekusi.

            Args:
                action: Salah satu dari 'lock', 'sleep', 'restart', atau 'shutdown'.

            Returns:
                Dictionary status eksekusi atau rencana dry-run.
            """
            return power_action_impl(action=action, dry_run=config.dry_run)

        self.register_tool(get_system_status, sensitive=False, toast_label="Mengecek info sistem...")
        self.register_tool(list_folder_contents, sensitive=False, toast_label="Membaca isi folder...")
        self.register_tool(search_files, sensitive=False, toast_label="Mencari file di PC...")
        self.register_tool(
            organize_folder_by_extension,
            sensitive=True,
            toast_label="Merapikan file folder...",
            supports_dry_run_preview=True,
            preview_builder=lambda kw: plan_organize_folder(
                folder_path=str(kw.get("folder_path", "")),
                config=config,
                include_hidden=bool(kw.get("include_hidden", False)),
            ),
        )
        self.register_tool(list_allowed_scripts, sensitive=False, toast_label="Memeriksa daftar skrip...")
        self.register_tool(
            run_python_script,
            sensitive=True,
            toast_label="Menjalankan skrip Python...",
            supports_dry_run_preview=True,
            preview_builder=lambda kw: run_python_script_impl(
                script_name=str(kw.get("script_name", "")),
                config=config,
                script_args=list(kw.get("script_args") or []),
                dry_run=True,
            ),
        )
        self.register_tool(play_music_track, sensitive=False, toast_label="Memutar lagu...")
        self.register_tool(control_media, sensitive=False, toast_label="Mengatur media/volume...")
        self.register_tool(open_app, sensitive=False, toast_label="Membuka aplikasi...")
        self.register_tool(close_app, sensitive=False, toast_label="Menutup aplikasi...")
        self.register_tool(open_file, sensitive=False, toast_label="Membuka file...")
        self.register_tool(search_web, sensitive=False, toast_label="Mencari di web...")
        self.register_tool(open_url, sensitive=False, toast_label="Membuka tautan...")
        self.register_tool(inspect_screen, sensitive=False, toast_label="Melihat layar & browser...")
        self.register_tool(read_webpage, sensitive=False, toast_label="Membaca halaman web...")
        self.register_tool(browser_control, sensitive=False, toast_label="Mengontrol browser...")
        self.register_tool(
            power_action,
            sensitive=True,
            toast_label="Menjalankan aksi daya PC...",
            supports_dry_run_preview=True,
            preview_builder=lambda kw: {"action": kw.get("action", ""), "warning": "Aksi daya PC berisiko tinggi."},
        )

    def get_tool(self, name: str) -> RegisteredTool | None:
        return self._tools.get(name)

    def get_gemini_tools(self) -> list[Callable[..., Any]]:
        return [entry.func for entry in self._tools.values()]

    def tool_names(self) -> list[str]:
        return list(self._tools.keys())

    def list_tools_summary(self) -> list[dict[str, Any]]:
        return [
            {"name": e.name, "sensitive": e.sensitive, "description": e.description}
            for e in self._tools.values()
        ]

    def build_confirmation_details(self, entry: RegisteredTool, args: dict[str, Any]) -> dict[str, Any]:
        details: dict[str, Any] = {"tool": entry.name, "arguments": args}
        if entry.preview_builder is not None:
            preview = entry.preview_builder(args)
            if "planned_moves" in preview:
                details["folder"] = preview.get("folder")
                details["total_files_to_move"] = preview.get("total_files_to_move")
                details["category_summary"] = preview.get("category_summary")
            elif "script_path" in preview:
                details["script_path"] = preview.get("script_path")
                details["args"] = preview.get("args")
                details["timeout_seconds"] = preview.get("timeout_seconds")
            elif "warning" in preview:
                details["warning"] = preview.get("warning")
        return details

    def execute(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
        confirm_fn: Callable[[str, dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any]:
        entry = self._tools.get(tool_name)
        if entry is None:
            return {
                "status": "error",
                "error_type": "UnknownTool",
                "message": f"Tool '{tool_name}' tidak terdaftar di registry.",
            }

        call_args = dict(args or {})
        try:
            if self.config.dry_run and entry.sensitive and not entry.supports_dry_run_preview:
                return {
                    "status": "dry_run",
                    "tool": tool_name,
                    "arguments": call_args,
                    "message": f"[DRY-RUN] Tool sensitif '{tool_name}' tidak dieksekusi.",
                }

            if entry.sensitive and not self.config.dry_run and not self.config.auto_approve:
                details = self.build_confirmation_details(entry, call_args)
                checker = confirm_fn or confirm_action
                if not checker(f"Jalankan '{entry.name}'", details):
                    return {
                        "status": "cancelled",
                        "tool": tool_name,
                        "message": f"Eksekusi '{tool_name}' dibatalkan oleh pengguna.",
                    }

            result = entry.func(**call_args)
            return result if isinstance(result, dict) else {"status": "success", "result": result}
        except SecurityError as exc:
            return {"status": "error", "error_type": "SecurityError", "message": str(exc)}
        except (TypeError, FileNotFoundError, NotADirectoryError, ValueError) as exc:
            return {"status": "error", "error_type": type(exc).__name__, "message": str(exc)}
        except Exception as exc:  # pragma: no cover
            return {
                "status": "error",
                "error_type": type(exc).__name__,
                "message": f"Terjadi error tak terduga: {exc}",
            }
