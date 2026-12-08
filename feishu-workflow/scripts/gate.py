#!/usr/bin/env python3
"""Portable CLI and normalized host-event endpoint."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_core as core
core.ENTRYPOINT = Path(__file__).resolve()
if __name__ == '__main__':
    try: core.main()
    except Exception as error:
        print(core.HOOK_ID + ': ' + type(error).__name__, file=sys.stderr)
        raise SystemExit(2)
