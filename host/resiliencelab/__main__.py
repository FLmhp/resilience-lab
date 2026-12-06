"""Module entry point: ``python -m resiliencelab <command>``.

``export-schemas`` keeps its frozen contract behaviour; every other command
is delegated to the host CLI (``run``, ``compare``, ``report``, ``replay``,
``batch``, ``serve`` or ``doctor``).
"""

from __future__ import annotations

import sys

from .contracts import main as contracts_main


def main(argv: list[str] | None = None) -> int:
    """Dispatch one module-level command without changing legacy arguments."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["export-schemas"]:
        return contracts_main(arguments)
    from .cli import main as cli_main

    return cli_main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
