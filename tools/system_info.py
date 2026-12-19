"""Tool untuk memeriksa penggunaan CPU, RAM, OS, dan kapasitas disk lokal."""

from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path
from typing import Any

try:
    import psutil  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover
    psutil = None

BYTES_PER_GB = 1024**3


def _gb(num_bytes: int | float) -> float:
    return round(num_bytes / BYTES_PER_GB, 2)


def get_system_status_impl(disk_path: str = ".") -> dict[str, Any]:
    """Mengambil ringkasan metrik CPU, RAM, OS, dan kapasitas disk lokal."""
    target_disk = Path(disk_path).expanduser()
    if not target_disk.exists():
        target_disk = Path.cwd()

    usage = shutil.disk_usage(target_disk)
    disk_percent = round((usage.used / usage.total) * 100, 1) if usage.total > 0 else 0.0
    disk_info = {
        "path": str(target_disk.resolve()),
        "total_gb": _gb(usage.total),
        "used_gb": _gb(usage.used),
        "free_gb": _gb(usage.free),
        "percent": disk_percent,
    }

    if psutil is not None:
        vm = psutil.virtual_memory()
        cpu_info = {
            "logical_cores": psutil.cpu_count(logical=True),
            "physical_cores": psutil.cpu_count(logical=False),
            "usage_percent": psutil.cpu_percent(interval=0.2),
            "source": "psutil",
        }
        ram_info = {
            "total_gb": _gb(vm.total),
            "used_gb": _gb(vm.used),
            "available_gb": _gb(vm.available),
            "percent": vm.percent,
            "source": "psutil",
        }
    else:
        cpu_info = {"logical_cores": os.cpu_count() or 1, "usage_percent": None, "source": "stdlib"}
        ram_info = {"total_gb": None, "used_gb": None, "available_gb": None, "percent": None}

    return {
        "status": "success",
        "os": f"{platform.system()} {platform.release()}",
        "python_version": platform.python_version(),
        "cpu": cpu_info,
        "ram": ram_info,
        "disk": disk_info,
    }
