"""``python -m hangar.agent_workflow`` — the same entry point as ``hangar-fix``."""

from __future__ import annotations

import sys

from hangar.agent_workflow.cli import main

if __name__ == "__main__":
    sys.exit(main())
