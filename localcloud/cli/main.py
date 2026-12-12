from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import urllib.request

from localcloud.engine import LocalCloudEngine
from localcloud.runtime.containers import ContainerRuntime


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=3) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="localcloud", description="LocalCloud 2.0 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Start the native LocalCloud engine")
    p_start.add_argument("--host", default=os.environ.get("LOCALCLOUD_HOST", "127.0.0.1"))
    p_start.add_argument("--port", type=int, default=int(os.environ.get("LOCALCLOUD_PORT", "4566")))
    p_start.add_argument("--data-dir", default=os.environ.get("LOCALCLOUD_DATA_DIR", ".localcloud-data"))

    sub.add_parser("health", help="Check native engine health")
    sub.add_parser("services", help="List supported native services")
    sub.add_parser("compatibility", help="Show operation compatibility matrix")
    sub.add_parser("doctor", help="Diagnose local environment and runtime")

    args = parser.parse_args(argv)
    endpoint = os.environ.get("LOCALCLOUD_ENDPOINT_URL", "http://127.0.0.1:4566").rstrip("/")

    if args.command == "start":
        engine = LocalCloudEngine(data_dir=args.data_dir, host=args.host, port=args.port)
        print(f"LocalCloud 2.0 native engine listening on http://{args.host}:{args.port}")
        try:
            engine.start(background=False)
        except KeyboardInterrupt:
            engine.stop()
        return 0

    if args.command == "health":
        print(json.dumps(_get_json(f"{endpoint}/_localcloud/health"), indent=2))
        return 0

    if args.command == "services":
        data = _get_json(f"{endpoint}/_localcloud/health")
        print(json.dumps(data.get("services", []), indent=2))
        return 0

    if args.command == "compatibility":
        print(json.dumps(_get_json(f"{endpoint}/_localcloud/compatibility"), indent=2))
        return 0

    if args.command == "doctor":
        rt = ContainerRuntime()
        port_open = False
        try:
            with socket.create_connection(("127.0.0.1", 4566), timeout=1):
                port_open = True
        except OSError:
            port_open = False
        report = {
            "python_version": sys.version.split()[0],
            "docker_available": rt.is_available(),
            "gateway_port_4566_listening": port_open,
            "endpoint": endpoint,
        }
        print(json.dumps(report, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

