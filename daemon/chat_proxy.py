"""Route same-origin chat requests using Tracker-issued sessions."""

import json
import time
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from threading import Lock
from urllib.parse import unquote

from .proxy import ProxyError, end_to_end_headers, forward_request


TRACKER_ROUTES = {
    "/login/": "POST",
    "/logout/": "POST",
    "/get-list/": "GET",
    "/add-list/": "POST",
    "/channel-list/": "GET",
    "/submit-message/": "POST",
    "/get-messages/": "POST",
}
PEER_ROUTES = {
    "/connect-peer/": "POST",
    "/send-peer/": "POST",
    "/broadcast-peer/": "POST",
    "/broadcast-channel/": "POST",
    "/messages/": "GET",
}
PAGES = {"/": "login.html", "/index.html": "index.html",
         "/login.html": "login.html", "/chat.html": "chat.html"}
ASSET_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
}


def header_values(headers, name):
    """Return all values for a case-insensitive header name."""
    return [value for key, value in headers if key.lower() == name]


def session_id(values):
    """Read the single Tracker session cookie from the header fields."""
    tokens = []
    for value in values:
        for part in value.split(";"):
            name, separator, _ = part.strip().partition("=")
            if name != "session_id" or not separator:
                continue
            try:
                cookie = SimpleCookie(part.strip())
                tokens.append(cookie["session_id"].value)
            except (CookieError, KeyError):
                return None
    return tokens[0] if len(tokens) == 1 else None


def no_store(result):
    """Prevent cached reuse of an authenticated or private API response."""
    status, headers, body = result
    fields = [(key, value) for key, value in headers
              if key.lower() != "cache-control"]
    fields.append(("Cache-Control", "no-store"))
    return status, fields, body


def decode_json(body, status):
    """Decode an API body and return a gateway error for invalid JSON."""
    try:
        return json.loads(body)
    except (UnicodeError, ValueError) as exc:
        raise ProxyError(status, "Invalid chat JSON") from exc


class ChatRoutes:
    """Keep Tracker identity mapped to the same approved Peer daemon."""

    def __init__(self, root, peer_ips):
        """Set the public directory and allowed Peer deployment addresses."""
        self.root = Path(root)
        self.peer_ips = set(peer_ips)
        self.sessions = {}
        self.lock = Lock()

    def serve_asset(self, path):
        """Serve the checked-in UI and public assets from the Proxy origin."""
        if path in PAGES:
            file = self.root / "www" / PAGES[path]
        else:
            public = (self.root / "static").resolve()
            file = (public / unquote(path.removeprefix("/static/"))).resolve()
            if not file.is_relative_to(public) or file.name == "mock-api.js":
                raise ProxyError(404, "Unknown chat asset")
        mime = ASSET_TYPES.get(file.suffix.lower())
        if not mime:
            raise ProxyError(404, "Unknown chat asset")
        try:
            return 200, [("Content-Type", mime)], file.read_bytes()
        except OSError as exc:
            raise ProxyError(404, "Unknown chat asset") from exc

    def record_login(self, result):
        """Pin a successful Tracker login to its identity and endpoint."""
        status, fields, body = result
        if status != 200:
            return
        data = decode_json(body, 502)
        if not isinstance(data, dict) or data.get("status") != "success":
            return
        cookies = header_values(end_to_end_headers(fields), "set-cookie")
        token = session_id(value.split(";", 1)[0] for value in cookies)
        peer_id, username = data.get("peer_id"), data.get("username")
        endpoint = self.peer_endpoint(data)
        valid_identity = all(isinstance(value, str) and value
                             for value in (peer_id, username))
        if not token or not endpoint or not valid_identity:
            raise ProxyError(502, "Tracker returned an invalid login mapping")
        with self.lock:
            self.sessions[token] = (peer_id, username, endpoint)

    def peer_endpoint(self, row):
        """Allow dialling only peers on explicitly configured lab addresses."""
        address, port = row.get("ip"), row.get("port")
        if (isinstance(address, str) and address in self.peer_ips
                and type(port) is int and 9000 <= port <= 65535):
            return address, port
        return None

    def dispatch(self, tracker, method, target, path, headers, body, timeout):
        """Dispatch public assets, Tracker APIs and session-bound Peer APIs."""
        expected_method = TRACKER_ROUTES.get(path) or PEER_ROUTES.get(path)
        if path in PAGES or path.startswith("/static/"):
            if method not in ("GET", "HEAD"):
                raise ProxyError(
                    405, "Method not allowed", [("Allow", "GET, HEAD")],
                )
            return self.serve_asset(path)
        if expected_method is None:
            raise ProxyError(404, "Unknown chat route")
        if method != expected_method:
            raise ProxyError(
                405, "Method not allowed", [("Allow", expected_method)],
            )

        fields = end_to_end_headers(headers)
        expected_peer = header_values(fields, "x-chat-peer-id")
        token = session_id(header_values(fields, "cookie"))
        internal_headers = {"x-chat-peer-id", "peer_id", "peer_token"}
        fields = [(key, value) for key, value in fields
                  if key.lower() not in internal_headers]

        with self.lock:
            identity = self.sessions.get(token)
        if path != "/login/" and (path in PEER_ROUTES or expected_peer):
            if not identity or (
                expected_peer and expected_peer != [identity[0]]
            ):
                raise ProxyError(401, "Sign in again to confirm the session")

        if path in TRACKER_ROUTES:
            result = forward_request(
                tracker, method, target, fields, body, timeout,
            )
            if path == "/login/":
                self.record_login(result)
            elif path == "/logout/":
                status, _, payload = result
                session_ended = status == 401
                if status == 200:
                    data = decode_json(payload, 502)
                    session_ended = (
                        isinstance(data, dict)
                        and data.get("status") == "success"
                    )
                if session_ended:
                    with self.lock:
                        self.sessions.pop(token, None)
            return no_store(result)

        return self.dispatch_peer(
            tracker, identity, method, target, path, fields, body, timeout,
        )

    def dispatch_peer(self, tracker, identity, method, target, path, headers,
                      body, timeout):
        """Validate the session with Tracker before dispatching to its Peer."""
        deadline = time.monotonic() + timeout
        lookup_headers = [(key, value) for key, value in headers
                          if key.lower() in ("host", "cookie")]
        result = forward_request(
            tracker, "GET", "/get-list/", lookup_headers, b"", timeout,
        )
        if result[0] != 200:
            return no_store(result)
        peers = decode_json(result[2], 502)
        if (not isinstance(peers, list)
                or any(not isinstance(row, dict) for row in peers)):
            raise ProxyError(502, "Invalid Tracker peer registry")
        peer_id, username, endpoint = identity
        registered = []
        own_peer_online = False
        for row in peers:
            address = self.peer_endpoint(row)
            if address is None:
                continue
            registered.append(row)
            if (row.get("peer_id"), row.get("username"), address) == (
                peer_id, username, endpoint
            ):
                own_peer_online = True
        if not own_peer_online:
            raise ProxyError(503, "Your peer is not registered or unavailable")

        if path == "/broadcast-peer/":
            raise ProxyError(503, "Broadcast needs verified membership")
        if path == "/connect-peer/":
            data = decode_json(body, 400)
            if not isinstance(data, dict):
                raise ProxyError(400, "Expected a chat JSON object")
            body = json.dumps({"target_user": data.get("target_user"),
                               "peer_list": registered}).encode()
        # Newer Peers use the cookie to verify ownership with the Tracker.
        # Basic Auth is only sent to the Tracker.
        headers = [(key, value) for key, value in headers
                   if key.lower() != "authorization"]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProxyError(504, "Peer routing timed out")
        return no_store(forward_request(
            endpoint, method, target, headers, body, remaining,
        ))
