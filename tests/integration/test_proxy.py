"""Exercise the reverse proxy over TCP, with optional teammate components."""

import base64
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
LOOPBACK = "127.0.0.1"


def free_port():
    """Choose a loopback port for the next child process."""
    with socket.socket() as listener:
        listener.bind((LOOPBACK, 0))
        return listener.getsockname()[1]


def request(port, method, path, headers=None, body=None):
    """Return a real HTTP response with all repeated response headers."""
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=7)
    with closing(connection) as conn:
        conn.request(method, path, body=body, headers=headers or {})
        with conn.getresponse() as response:
            return response.status, response.getheaders(), response.read()


def field_values(fields, name):
    """Return all values for a given response field."""
    return [value for key, value in fields if key.lower() == name]


class EchoUpstream(BaseHTTPRequestHandler):
    """Record forwarding through an independent fixture upstream."""

    def log_message(self, format, *args):
        """Keep fixture credentials and body out of logs."""

    def do_POST(self):
        """Echo selected headers, method, URL and UTF-8 body for assertions."""
        payload = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if self.path == "/unavailable":
            return
        if self.path == "/slow":
            time.sleep(1.5)
        data = json.dumps({
            "upstream": self.server.server_port,
            "method": self.command,
            "path": self.path,
            "host": self.headers.get("Host"),
            "type": self.headers.get("Content-Type"),
            "authorization": self.headers.get("Authorization"),
            "cookie": self.headers.get("Cookie"),
            "hop": self.headers.get("X-Hop"),
            "body": payload.decode(),
        }).encode()
        try:
            self.send_response(401)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Type", "application/json")
            self.send_header("Connection", "close, X-Upstream-Hop")
            self.send_header("X-Upstream-Hop", "private protocol option")
            self.send_header("Set-Cookie", "fixture=a; HttpOnly")
            self.send_header("Set-Cookie", "other=b; Path=/")
            self.send_header("WWW-Authenticate", 'Basic realm="fixture"')
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:
            pass


class ProcessTest(unittest.TestCase):
    """Launch short-lived child processes and clean up only those children."""

    def start_process(self, script, port, *args):
        """Start a Python entry point and wait for its loopback port."""
        child = subprocess.Popen(
            [sys.executable, "-B", str(script), *map(str, args)], cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.stop_process, child)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if child.poll() is not None:
                self.fail(f"{script.name} exited with {child.returncode}")
            try:
                with socket.create_connection((LOOPBACK, port), timeout=0.2):
                    return child
            except OSError:
                time.sleep(0.04)
        self.fail(f"{script.name} did not listen on port {port}")

    @staticmethod
    def stop_process(child):
        """Terminate and reap the process started by this test."""
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=2)

    def proxy(self, config, *args):
        """Start the real proxy CLI using an isolated config and port."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "proxy.conf"
        path.write_text(config, encoding="utf-8")
        port = free_port()
        self.start_process(
            ROOT / "start_proxy.py", port, "--server-port", port,
            "--config", path, "--upstream-timeout", 1, *args,
        )
        return port


class TestForwarding(ProcessTest):
    """Verify reverse-proxy behavior with real HTTP fixture servers."""

    def upstream(self):
        """Start a dedicated upstream listener."""
        server = ThreadingHTTPServer((LOOPBACK, 0), EchoUpstream)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_wire_headers_round_robin_and_errors(self):
        """Check host selection, full bodies, fields and failure responses."""
        first, second = self.upstream(), self.upstream()
        proxy = self.proxy(f'''
host "fixed.local" {{ proxy_pass http://127.0.0.1:{first}; }}
host "app2.local" {{
    proxy_pass http://127.0.0.1:{first};
    proxy_pass http://127.0.0.1:{second};
    dist_policy round-robin
}}
''')
        body = ("Unicode tiếng Việt 🛰️" * 100).encode()
        headers = {
            "Host": "App2.Local:8080", "Content-Type": "application/json",
            "Authorization": "Basic fixture", "Cookie": "demo=fixture",
            "Connection": "keep-alive, X-Hop", "X-Hop": "discard",
        }
        received = []
        for _ in range(6):
            status, fields, data = request(
                proxy, "POST", "/test?q=a%20b", headers, body,
            )
            self.assertEqual(status, 401)
            self.assertEqual(field_values(fields, "set-cookie"),
                             ["fixture=a; HttpOnly", "other=b; Path=/"])
            self.assertEqual(field_values(fields, "www-authenticate"),
                             ['Basic realm="fixture"'])
            self.assertFalse(field_values(fields, "x-upstream-hop"))
            echo = json.loads(data)
            received.append(echo.pop("upstream"))
            self.assertEqual(echo, {
                "method": "POST", "path": "/test?q=a%20b",
                "host": headers["Host"], "type": headers["Content-Type"],
                "authorization": headers["Authorization"],
                "cookie": headers["Cookie"], "hop": None,
                "body": body.decode(),
            })
        self.assertEqual(received, [first, second] * 3)
        for host, path, expected in (
            ("unknown.local", "/", 404),
            ("fixed.local", "/unavailable", 502),
            ("fixed.local", "/slow", 504),
        ):
            self.assertEqual(
                request(proxy, "POST", path, {"Host": host})[0], expected,
            )
        with socket.create_connection((LOOPBACK, proxy), timeout=4) as client:
            client.sendall(b"GET / HTTP/1.1\r\nConnection: close\r\n\r\n")
            self.assertIn(b" 400 ", client.recv(1024).split(b"\r\n", 1)[0])


@unittest.skipUnless(os.getenv("CO3094_BACKEND_SNAPSHOT"), "needs snapshot")
class TestTrackerPeerComponents(ProcessTest):
    """Run the real Tracker and three independent Peer HTTP components."""

    @staticmethod
    def json_request(port, method, path, value, headers=None):
        """Build a JSON request for a teammate API handler."""
        return request(port, method, path,
                       {"Content-Type": "application/json", **(headers or {})},
                       json.dumps(value, ensure_ascii=False).encode())

    @staticmethod
    def seed_component(port, path, value):
        """Feed one complete fixture request to the standard TCP adapter."""
        body = json.dumps(value, ensure_ascii=False).encode()
        head = (
            f"POST {path} HTTP/1.1\r\nHost: localhost\r\n"
            "Content-Type: application/json\r\nConnection: close\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        ).encode()
        with socket.create_connection((LOOPBACK, port), timeout=4) as peer:
            peer.sendall(head + body)
            with http.client.HTTPResponse(peer) as response:
                response.begin()
                return response.status, json.load(response)

    def test_sessions_registration_snapshot_and_static(self):
        """Test same-origin auth and isolation in five processes."""
        snapshot = os.environ["CO3094_BACKEND_SNAPSHOT"]
        script = Path(__file__).with_name("backend_component.py")
        tracker = free_port()
        self.start_process(script, tracker, snapshot, "tracker", tracker)
        names = ("user1", "user2", "user3")
        peers = {}
        for username in names:
            port = free_port()
            self.start_process(script, port, snapshot, "peer", port, username)
            peers[username] = port
            record = {"peer_id": f"peer-{username}", "username": username,
                      "ip": LOOPBACK, "port": port}
            status, data = self.seed_component(
                tracker, "/submit-info/", record,
            )
            self.assertEqual((status, data["status"]), (200, "registered"))
        upstream = f"http://127.0.0.1:{tracker}"
        config = f'host "chat.local" {{ proxy_pass {upstream}; }}'
        proxy = self.proxy(
            config, "--chat-host", "chat.local", "--peer-ip", LOOPBACK,
        )
        host = {"Host": "chat.local"}
        assets = (
            ("/login.html", "text/html"), ("/chat.html", "text/html"),
            ("/static/css/chat.css", "text/css"),
            ("/static/js/app.js", "text/javascript"),
            ("/static/js/chat.js", "text/javascript"),
        )
        for path, mime in assets:
            status, fields, _ = request(proxy, "GET", path, host)
            self.assertEqual(status, 200)
            content_type, = field_values(fields, "content-type")
            self.assertTrue(content_type.startswith(mime))
        for method, path in (
            ("POST", "/submit-info/"), ("POST", "/receive-message/"),
            ("GET", "/static/js/mock-api.js"),
        ):
            self.assertEqual(request(proxy, method, path, host)[0], 404)
        for credentials in ({}, {"Authorization": "Basic invalid"}):
            status, fields, _ = request(
                proxy, "POST", "/login/", {**host, **credentials},
            )
            self.assertEqual(status, 401)
            self.assertTrue(field_values(fields, "www-authenticate"))
        for path in ("/get-list/", "/messages/"):
            self.assertEqual(request(proxy, "GET", path, host)[0], 401)
            bogus = {**host, "Cookie": "session_id=invalid"}
            self.assertEqual(request(proxy, "GET", path, bogus)[0], 401)

        sessions = {}
        for index, username in enumerate(names, 1):
            credentials = f"{username}:pass{index}".encode()
            basic = "Basic " + base64.b64encode(credentials).decode()
            status, fields, data = request(
                proxy, "POST", "/login/", {**host, "Authorization": basic},
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(data)["peer_id"], f"peer-{username}")
            cookie, = field_values(fields, "set-cookie")
            self.assertIn("HttpOnly", cookie)
            sessions[username] = {**host, "Cookie": cookie.partition(";")[0],
                                  "X-Chat-Peer-ID": f"peer-{username}"}
        cookies = {session["Cookie"] for session in sessions.values()}
        self.assertEqual(len(cookies), 3)
        alice, bob, carol = (sessions[name] for name in names)
        swapped = {**alice, "Cookie": bob["Cookie"]}
        for path in ("/get-list/", "/messages/"):
            self.assertEqual(request(proxy, "GET", path, swapped)[0], 401)
        status, fields, data = request(proxy, "GET", "/get-list/", alice)
        self.assertEqual(status, 200)
        self.assertEqual(field_values(fields, "cache-control"), ["no-store"])
        self.assertEqual({peer["username"] for peer in json.loads(data)},
                         set(names))
        channel = {"channel": "qa"}
        for headers in (alice, bob):
            status, _, data = self.json_request(
                proxy, "POST", "/add-list/", channel, headers,
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(data)["status"], "joined")
        alice_channels = request(proxy, "GET", "/channel-list/", alice)[2]
        carol_channels = request(proxy, "GET", "/channel-list/", carol)[2]
        self.assertEqual(json.loads(alice_channels),
                         {"channels": [{"channel": "qa", "members_count": 2}]})
        self.assertEqual(json.loads(carol_channels), {"channels": []})
        blocked = self.json_request(
            proxy, "POST", "/broadcast-peer/", channel, alice,
        )
        self.assertEqual(blocked[0], 503)

        seeded = {
            "message_id": "component-1",
            "sender": "user1", "receiver": "user2", "channel": "general",
            "type": "direct", "content": "Gửi <b>🛰️</b>",
            "timestamp": "2026-11-29T12:00:00",
        }
        # Drive the receive handler directly for the snapshot check.
        for _ in range(2):
            status, data = self.seed_component(
                peers["user2"], "/receive-message/", seeded,
            )
            self.assertEqual((status, data["status"]), (200, "received"))
        for headers in (alice, bob, carol, bob):
            status, fields, data = request(proxy, "GET", "/messages/", headers)
            expected = [seeded] if headers is bob else []
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(data), {"messages": expected})
            self.assertEqual(field_values(fields, "cache-control"),
                             ["no-store"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
