"""python -m counter"""

from __future__ import annotations

import logging
import sys

from .env import ConfigError, load
from .server import make_server


def main() -> int:
    try:
        config = load()
    except ConfigError as exc:
        print("counter: %s" % exc, file=sys.stderr)
        return 2

    logging.basicConfig(level=getattr(logging, config.log_level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        stream=sys.stderr)

    server = make_server(config)
    bind, port = server.server_address[:2]
    print("BIND=%s" % bind, flush=True)
    print("PORT=%s" % port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
