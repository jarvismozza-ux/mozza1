"""Skrip contoh aman untuk menguji custom_runner di mozza1."""

from __future__ import annotations

import json
import platform
import sys
from datetime import datetime, timezone


def main() -> None:
    payload = {
        "message": "Halo dari skrip allowlist mozza1!",
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "python_version": platform.python_version(),
        "args_received": sys.argv[1:],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
