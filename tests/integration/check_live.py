"""Check a running Linux chat lab through its Proxy origin."""

import argparse
import base64
import getpass
import json
import time
import uuid
from http.cookiejar import CookieJar
from urllib.error import HTTPError
from urllib.request import (
    HTTPCookieProcessor, ProxyHandler, Request, build_opener,
)


class BrowserSession:
    """Make same-origin HTTP calls with a separate cookie jar."""

    def __init__(self, origin, username):
        """Bind the session to an origin and one lab user."""
        self.origin = origin.rstrip("/")
        self.username = username
        self.peer_id = None
        self.opener = build_opener(
            ProxyHandler({}), HTTPCookieProcessor(CookieJar()),
        )

    def request(self, method, path, body=None, authorization=None):
        """Send one request and return the status and parsed JSON response."""
        headers = {"Accept": "application/json"}
        if self.peer_id:
            headers["X-Chat-Peer-ID"] = self.peer_id
        if authorization:
            headers["Authorization"] = authorization
        if body is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(body, ensure_ascii=False).encode()
        request = Request(self.origin + path, body, headers, method=method)
        try:
            response = self.opener.open(request, timeout=25)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def checked(self, method, path, body=None, expected=None):
        """Require HTTP success and any expected application status."""
        status, data = self.request(method, path, body)
        app_status = data.get("status") if isinstance(data, dict) else None
        if (status != 200 or app_status == "error"
                or (expected and app_status != expected)):
            raise RuntimeError(
                f"{path} returned HTTP {status}, status={app_status}"
            )
        return data

    def login(self, password):
        """Authenticate using Basic Auth and retain the verified identity."""
        credentials = f"{self.username}:{password}".encode()
        basic = "Basic " + base64.b64encode(credentials).decode()
        status, data = self.request("POST", "/login/", authorization=basic)
        if (status != 200 or data.get("username") != self.username
                or not data.get("peer_id")):
            raise RuntimeError(f"/login/ returned HTTP {status}")
        self.peer_id = data["peer_id"]

    def snapshot(self):
        """Return the Peer snapshot selected for this authenticated session."""
        return self.checked("GET", "/messages/")["messages"]


def find_message(snapshot, message_id):
    """Select the rows with the canonical message ID sent by the Peer."""
    return [row for row in snapshot
            if row.get("message_id", row.get("msg_id")) == message_id]


def wait_for_registration(sender, recipients):
    """Wait briefly for each newly spawned worker to register with Tracker."""
    wanted = {recipient.peer_id for recipient in recipients}
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        directory = sender.checked("GET", "/get-list/")
        if wanted.issubset({row["peer_id"] for row in directory}):
            return directory
        time.sleep(1)
    raise RuntimeError("Tracker did not list all three workers")


def check_direct(alice, bob, carol, directory):
    """Send A-to-B and compare two recipient snapshots and C's queue."""
    target = next(row for row in directory if row["peer_id"] == bob.peer_id)
    alice.checked("POST", "/connect-peer/", {"target_user": bob.username},
                  "connected")
    content = f"Kiểm tra <b>🛰️</b> {uuid.uuid4().hex}"
    sent = alice.checked("POST", "/send-peer/", {
        "target_ip": target["ip"], "target_port": target["port"],
        "content": content,
    }, "sent")
    message_id = sent.get("message_id", sent.get("msg_id"))
    if not message_id:
        raise RuntimeError("Direct acknowledgement lacked its message ID")
    for _ in range(2):
        messages = find_message(bob.snapshot(), message_id)
        if len(messages) != 1 or messages[0].get("content") != content:
            raise RuntimeError("B did not receive the message exactly once")
    if find_message(carol.snapshot(), message_id):
        raise RuntimeError("C received A's direct message for B")
    print("PASS direct delivery and repeated snapshot in the live lab")


def check_broadcast(alice, bob, carol):
    """Send to a channel joined by A and B, then check C is excluded."""
    channel = f"qa-{uuid.uuid4().hex[:12]}"
    for member in (alice, bob):
        member.checked("POST", "/add-list/", {"channel": channel}, "joined")
    alice.checked("POST", "/connect-peer/", {"target_user": carol.username},
                  "connected")
    content = "Kênh " + channel
    status, data = alice.request(
        "POST", "/broadcast-peer/", {"channel": channel, "content": content},
    )
    if status == 503:
        raise RuntimeError("Broadcast unavailable (HTTP 503)")
    result = (status, data.get("status"), data.get("receivers_count"))
    if result != (200, "broadcasted", 1):
        raise RuntimeError(f"Expected one broadcast ACK (HTTP {status})")
    for session, count in ((bob, 1), (carol, 0)):
        matching = [
            row for row in session.snapshot()
            if row.get("channel") == channel and row.get("content") == content
        ]
        if len(matching) != count:
            raise RuntimeError("Unexpected broadcast recipients")
    print("PASS live channel broadcast membership")


def main():
    """Run the live auth, discovery, isolation and delivery smoke checks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Proxy origin and virtual host")
    parser.add_argument("users", nargs=3, metavar="USERNAME")
    parser.add_argument(
        "--direct-only", action="store_true",
        help="check login, registration and direct delivery only",
    )
    args = parser.parse_args()
    if len(set(args.users)) != 3:
        parser.error("provide three distinct lab users")
    sessions = [BrowserSession(args.origin, name) for name in args.users]
    try:
        auth_status, _ = sessions[0].request("GET", "/get-list/")
        if auth_status != 401:
            raise RuntimeError(f"Expected HTTP 401, got {auth_status}")
        for session in sessions:
            prompt = f"Password for {session.username}: "
            session.login(getpass.getpass(prompt))
        directory = wait_for_registration(sessions[0], sessions)
        print("PASS live login and discovery for three independent sessions")
        check_direct(*sessions, directory)
        if args.direct_only:
            print("NOT RUN broadcast membership (--direct-only)")
        else:
            check_broadcast(*sessions)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
