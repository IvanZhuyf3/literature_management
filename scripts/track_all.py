#!/usr/bin/env python3
"""Run configured literature watches and report actionable changes."""

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lit.watch import run


def main() -> int:
    result = run()
    if result["new_candidates"] or result["status"] != "ok":
        print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] in {"failed", "error", "unavailable", "partial"})


if __name__ == "__main__":
    raise SystemExit(main())
