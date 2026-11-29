"""Start one unmodified HTTP component via its standard TCP listener."""

import argparse
import importlib
import sys


def main():
    """Import the selected Git snapshot and serve Tracker or Peer routes."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot")
    parser.add_argument("service", choices=("tracker", "peer"))
    parser.add_argument("port", type=int)
    parser.add_argument("username", nargs="?")
    args = parser.parse_args()
    sys.path.insert(0, args.snapshot)
    module = importlib.import_module(f"hybrid_chat.{args.service}_api")
    backend = importlib.import_module("daemon.backend")
    if args.service == "peer":
        module.local_peer_info.update(
            username=args.username, ip="127.0.0.1",
            peer_id=f"peer-{args.username}", port=args.port,
        )
    backend.run_backend_standard("127.0.0.1", args.port, module.app.routes)


if __name__ == "__main__":
    main()
