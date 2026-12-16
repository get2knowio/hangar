"""Entry point: ``hangar-mcp`` / ``python -m hangar.mcp``."""

from __future__ import annotations

import sys


def main() -> None:
    try:
        from hangar.mcp.server import run
    except ImportError as exc:  # the optional extra is not installed
        sys.stderr.write(
            "hangar-mcp needs the MCP SDK: pip install 'hangar[mcp]' "
            f"({type(exc).__name__}: {exc})\n"
        )
        raise SystemExit(2) from exc
    raise SystemExit(run())


if __name__ == "__main__":
    main()
