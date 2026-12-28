#!/usr/bin/env python3
"""Read-only migration script from legacy B-TQ v1 to B-TQ v2."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from btq_v2.config import load_settings
from btq_v2.db import Database
from btq_v2.importer import import_from_v1_readonly


def main() -> int:
    settings = load_settings()
    db = Database(settings.db_path)
    result = import_from_v1_readonly(settings, db)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
