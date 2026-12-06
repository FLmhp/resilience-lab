"""Module entry point: ``python -m resiliencelab export-schemas [DIR]``."""

from __future__ import annotations

from .contracts import main

if __name__ == "__main__":
    raise SystemExit(main())
