# reverse_proxy.py
#
# Copyright (C) 2026 pdnguyen of HCMC University of Technology VNU-HCM.
# All rights reserved.
# This file is part of the CO3093/CO3094 course,
# and is released under the "MIT License Agreement". Please see the LICENSE
# file that should have been included as part of this package.
#
# StreapRous release
#
# The authors hereby grant to Licensee personal permission to use
# and modify the Licensed Source Code for the sole purpose of studying
# while attending the course
#
"""Load virtual hosts and start the StreapRous reverse proxy."""

import argparse
import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit

from daemon.chat_proxy import ChatRoutes
from daemon.proxy import create_proxy


ROOT = Path(__file__).resolve().parent
HOST_BLOCK = re.compile(r'host\s+"([^"]+)"\s*\{([^{}]*)\}')
HOST_FIELD = re.compile(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
COMPATIBLE_DIRECTIVES = {
    ("dist_policy", "round-robin"),
    ("proxy_set_header", "Host", "$host"),
}


def parse_virtual_hosts(config_file):
    """Read fixed or round-robin upstreams from each virtual host block."""
    source = Path(config_file).read_text(encoding="utf-8")
    source = re.sub(r"(?m)#.*$", "", source)
    routes = {}
    position = 0
    for match in HOST_BLOCK.finditer(source):
        if source[position:match.start()].strip():
            raise ValueError("Expected a virtual host block")
        position = match.end()
        host, block = match.groups()
        host = host.lower()
        if not HOST_FIELD.fullmatch(host) or host in routes:
            raise ValueError(f"Invalid or duplicate virtual host {host!r}")

        endpoints = []
        # Older configs omit a semicolon after the distribution policy.
        allowed = re.sub(
            r"(?m)(dist_policy\s+round-robin)[ \t]*$", r"\1;", block,
        )
        for directive in allowed.split(";"):
            fields = directive.split()
            if not fields:
                continue
            if tuple(fields) in COMPATIBLE_DIRECTIVES:
                continue
            if len(fields) != 2 or fields[0] != "proxy_pass":
                raise ValueError(f"Unsupported directive in {host!r}")
            url = urlsplit(fields[1])
            if (url.scheme != "http" or not url.hostname or not url.port
                    or url.username is not None or url.path
                    or url.query or url.fragment):
                raise ValueError(f"Expected HTTP host and port for {host!r}")
            endpoint = url.hostname, url.port
            if endpoint in endpoints:
                raise ValueError(f"Duplicate upstream for {host!r}")
            endpoints.append(endpoint)
        if not endpoints:
            raise ValueError(f"No upstream configured for {host!r}")
        routes[host] = endpoints

    if source[position:].strip() or not routes:
        raise ValueError("Invalid or empty virtual host configuration")
    return routes


def main():
    """Validate the startup options before binding the proxy listener."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-ip", default="127.0.0.1")
    parser.add_argument("--server-port", type=int, default=8080)
    parser.add_argument(
        "--config", type=Path, default=ROOT / "config/proxy.conf",
    )
    parser.add_argument("--chat-host", action="append", default=[],
                        help="Virtual host with the Tracker as its upstream")
    parser.add_argument("--peer-ip", action="append", default=[],
                        help="Allowed IPv4 address for Peer daemons")
    parser.add_argument("--upstream-timeout", type=int, default=18)
    args = parser.parse_args()
    try:
        routes = parse_virtual_hosts(args.config)
        peer_ips = [
            str(ipaddress.IPv4Address(address)) for address in args.peer_ip
        ]
        chat_routes = {}
        for name in args.chat_host:
            host = name.lower()
            if not peer_ips or len(routes.get(host, ())) != 1:
                raise ValueError(
                    f"Chat host {host!r} needs one Tracker and a --peer-ip"
                )
            chat_routes[host] = ChatRoutes(ROOT, peer_ips)
        if not (1 <= args.server_port <= 65535
                and 1 <= args.upstream_timeout <= 120):
            raise ValueError("Invalid listener port or upstream timeout")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    create_proxy(args.server_ip, args.server_port, routes, chat_routes,
                 args.upstream_timeout)


if __name__ == "__main__":
    main()
