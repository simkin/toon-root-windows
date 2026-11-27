"""Startpunt voor de Toon 1 & 2 Root Assistent op Windows."""

from __future__ import annotations

import sys

from toon_root.gui import main


def run_startup_check() -> int:
    """Controleer of alle benodigde modules geladen kunnen worden."""
    import tkinter  # noqa: F401
    import requests  # noqa: F401
    from toon_root import LocalDNSServer, ToonRootRuntime, UniFiClient  # noqa: F401

    print("Toon Root Assistent check OK")
    return 0


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        raise SystemExit(run_startup_check())
    main()
