from __future__ import annotations

import sys
import uvicorn

from btq_v2.app import create_app
from btq_v2.config import load_settings


def main() -> int:
    settings = load_settings()
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else settings.port
    if port != settings.port:
        settings = settings.__class__(**{**settings.__dict__, "port": port})
    app = create_app(settings)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        log_level="info",
        timeout_graceful_shutdown=2,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
