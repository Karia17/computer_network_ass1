#
# Copyright (C) 2026 pdnguyen of HCMC University of Technology VNU-HCM.
# All rights reserved.
# This file is part of the CO3093/CO3094 course.
#
# StreapRous release
#
# The authors hereby grant to Licensee personal permission to use
# and modify the Licensed Source Code for the sole purpose of studying
# while attending the course
#

"""Forward HTTP requests to configured virtual hosts and backend services."""

import http.client
import json
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import urlsplit


MAX_REQUEST_BODY = 1024 * 1024
MAX_RESPONSE_BODY = 16 * 1024 * 1024
FIELD_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade",
}


class ProxyError(Exception):
    """Carry an HTTP error that the proxy can send to its client."""

    def __init__(self, status, message, headers=()):
        """Keep the HTTP status and optional response headers."""
        super().__init__(message)
        self.status = status
        self.headers = headers


def end_to_end_headers(headers):
    """Keep end-to-end header fields, including repeated fields."""
    fields = list(headers)
    connection_fields = {
        name.strip().lower()
        for key, value in fields if key.lower() == "connection"
        for name in value.split(",")
    }
    excluded = HOP_HEADERS | connection_fields | {"content-length"}
    return [(key, value) for key, value in fields
            if key.lower() not in excluded]


def forward_request(endpoint, method, target, headers, body, timeout):
    """Exchange one HTTP request with an upstream and return its response."""
    fields = end_to_end_headers(headers)
    if not any(name.lower() == "host" for name, _ in fields):
        raise ProxyError(400, "Host must be an end-to-end header")
    if any(not FIELD_NAME.fullmatch(name) or "\r" in value or "\n" in value
           for name, value in fields):
        raise ProxyError(400, "Invalid request header")
    fields.extend((
        ("Content-Length", str(len(body))), ("Connection", "close"),
    ))
    head = [f"{method} {target} HTTP/1.1"]
    head.extend(f"{key}: {value}" for key, value in fields)
    wire = ("\r\n".join(head) + "\r\n\r\n").encode("iso-8859-1") + body
    try:
        with socket.create_connection(endpoint, timeout=timeout) as upstream:
            upstream.sendall(wire)
            with http.client.HTTPResponse(upstream, method=method) as response:
                response.begin()
                if response.status < 200:
                    raise ProxyError(502, "Unsupported upstream status")
                fields = response.getheaders()
                declared = response.length
                if declared is not None and declared > MAX_RESPONSE_BODY:
                    raise ProxyError(502, "Upstream response is too large")
                payload = response.read(MAX_RESPONSE_BODY + 1)
                if len(payload) > MAX_RESPONSE_BODY:
                    raise ProxyError(502, "Upstream response is too large")
                if declared is not None and len(payload) != declared:
                    raise ProxyError(502, "Incomplete upstream response")
                return response.status, fields, payload
    except TimeoutError as exc:
        raise ProxyError(504, "Upstream timed out") from exc
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ProxyError(502, "Unavailable or invalid upstream") from exc


class ProxyServer(ThreadingHTTPServer):
    """Own virtual host settings and round-robin cursors for one listener."""

    def __init__(self, address, routes, chat_routes=None, upstream_timeout=18):
        """Initialize the routing table and bind the proxy listener."""
        self.routes = routes
        self.chat_routes = chat_routes or {}
        self.upstream_timeout = upstream_timeout
        self.indices = {}
        self.routing_lock = Lock()
        super().__init__(address, ProxyHandler)

    def resolve_routing_policy(self, host):
        """Return the next configured endpoint for this virtual host."""
        endpoints = self.routes.get(host)
        if endpoints is None:
            name = host.rsplit(":", 1)[0] if ":" in host else host
            endpoints = self.routes.get(name)
            host = name
        if endpoints is None:
            raise ProxyError(404, "Unknown virtual host")
        if len(endpoints) == 1:
            return host, endpoints[0]
        with self.routing_lock:
            index = self.indices.get(host, 0)
            self.indices[host] = (index + 1) % len(endpoints)
        return host, endpoints[index]


class ProxyHandler(BaseHTTPRequestHandler):
    """Process a single framed request and close the browser connection."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        """Keep paths, headers and bodies out of proxy logs."""

    def handle(self):
        """Bound idle client sockets and quietly close disconnected clients."""
        self.connection.settimeout(10)
        try:
            super().handle()
        except ConnectionError:
            pass

    def read_request_body(self):
        """Read exactly the declared body length from the browser."""
        if self.headers.get_all("Transfer-Encoding"):
            raise ProxyError(501, "Use Content-Length for request bodies")
        lengths = self.headers.get_all("Content-Length", [])
        if not lengths:
            return b""
        length, *extra = lengths
        if extra or not length.isascii() or not length.isdecimal():
            raise ProxyError(400, "Invalid Content-Length")
        if len(length) > 10 or int(length) > MAX_REQUEST_BODY:
            raise ProxyError(413, "Request body is too large")
        size = int(length)
        body = self.rfile.read(size)
        if len(body) != size:
            raise ProxyError(400, "Incomplete request body")
        return body

    def relay(self):
        """Select a virtual host, then dispatch the framed request."""
        self.close_connection = True
        try:
            hosts = self.headers.get_all("Host", [])
            if len(hosts) != 1 or not hosts[0] or any(
                char.isspace() or char in "/,@?#" for char in hosts[0]
            ):
                raise ProxyError(400, "Provide exactly one valid Host header")
            try:
                target = urlsplit(self.path)
            except ValueError as exc:
                raise ProxyError(400, "Invalid HTTP target") from exc
            valid_target = self.path.startswith("/") and not target.netloc
            visible_ascii = all(33 <= ord(char) < 127 for char in self.path)
            if not valid_target or "#" in self.path or not visible_ascii:
                raise ProxyError(400, "Send an origin-form HTTP target")
            host, endpoint = self.server.resolve_routing_policy(
                hosts[0].lower()
            )
            body = self.read_request_body()
            chat = self.server.chat_routes.get(host)
            if chat is None:
                result = forward_request(
                    endpoint, self.command, self.path, self.headers.items(),
                    body, self.server.upstream_timeout,
                )
            else:
                result = chat.dispatch(
                    endpoint, self.command, self.path, target.path,
                    self.headers.items(), body, self.server.upstream_timeout,
                )
        except TimeoutError:
            result = self.error_response(ProxyError(408, "Request timed out"))
        except ProxyError as exc:
            result = self.error_response(exc)
        self.send_result(*result)

    @staticmethod
    def error_response(error):
        """Serialize a proxy-generated JSON error response."""
        headers = [
            ("Content-Type", "application/json; charset=utf-8"),
            ("Cache-Control", "no-store"),
            *error.headers,
        ]
        body = json.dumps({"status": "error", "message": str(error)}).encode()
        return error.status, headers, body

    def send_result(self, status, headers, body):
        """Write upstream status, headers and body with downstream framing."""
        self.send_response_only(status)
        for key, value in end_to_end_headers(headers):
            self.send_header(key, value)
        has_framing = status >= 200 and status not in (204, 304)
        if has_framing:
            length = str(len(body))
            if self.command == "HEAD":
                lengths = [value for key, value in headers
                           if key.lower() == "content-length"]
                if (len(lengths) == 1 and lengths[0].isascii()
                        and lengths[0].isdecimal()):
                    length = lengths[0]
            self.send_header("Content-Length", length)
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD" and has_framing:
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PUT = relay
    do_PATCH = do_DELETE = do_OPTIONS = relay


def create_proxy(ip, port, routes, chat_routes=None, upstream_timeout=18):
    """Run the reverse proxy until interrupted."""
    address = (ip, port)
    with ProxyServer(address, routes, chat_routes, upstream_timeout) as proxy:
        address, bound_port = proxy.server_address
        print(f"[Proxy] Listening on {address}:{bound_port}", flush=True)
        try:
            proxy.serve_forever()
        except KeyboardInterrupt:
            pass
