from __future__ import annotations

import os
import sys

from scheduler import _init_storage_and_drop_privileges


def main() -> int:
    if len(sys.argv) < 2:
        raise SystemExit("Usage: entrypoint.py <cmd> [args...]")
    _init_storage_and_drop_privileges()
    os.execvp(sys.argv[1], sys.argv[1:])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
