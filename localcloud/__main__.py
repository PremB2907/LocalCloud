from __future__ import annotations

import os
import signal
import sys

from localcloud.engine import LocalCloudEngine


def main() -> None:
    host = os.environ.get("LOCALCLOUD_HOST", "127.0.0.1")
    port = int(os.environ.get("LOCALCLOUD_PORT", "4566"))
    data_dir = os.environ.get("LOCALCLOUD_DATA_DIR", ".localcloud-data")

    engine = LocalCloudEngine(data_dir=data_dir, host=host, port=port)

    def _shutdown(_sig, _frame):
        engine.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print(f"LocalCloud 2.0 native engine listening on http://{host}:{port}")
    engine.start(background=False)


if __name__ == "__main__":
    main()

