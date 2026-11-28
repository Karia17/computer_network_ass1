"""Tracker APIs for authentication, peer discovery, chat channels, message history, and notifications."""

import json
import secrets
import threading
import time
import uuid
import ipaddress
from datetime import datetime

from daemon.streaprous import StreapRous
from daemon.request import Request

app = StreapRous()

peer_list = {}                 # peer_id -> peer record
peer_list_lock = threading.RLock()
channels = {}                  # channel -> {members: set[str], messages: list[dict]}
channels_lock = threading.RLock()
sessions = {}                  # session_id -> {username, peer_id}
notifications = {}             # username -> list[dict]
session_lock = threading.RLock()

# Demo accounts for the lightweight login endpoint.
ACCOUNTS = {
    "user1": "pass1",
    "user2": "pass2",
    "user3": "pass3",
    "user4": "pass4",
    "user5": "pass5",
    "user6": "pass6",
    "user7": "pass7",
}


def _json_body(body):
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    if not isinstance(body, str):
        raise ValueError("Request body must be JSON")
    value = json.loads(body or "{}")
    if not isinstance(value, dict):
        raise ValueError("JSON body must be a JSON object")
    return value


def _username(data):
    name = data.get("username")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("username must be a non-empty string")
    return name.strip()


def _session_username(headers):
    """Resolve username from Cookie: session_id=<token>."""
    #cookie_header = headers.get("cookie", "") if isinstance(headers, dict) else ""
    cookie_header = headers.get("cookie", "") #Vì headers là một đối tượng CaseInsensitiveDict, nên không cần kiểm tra kiểu dữ liệu nữa
    token = None
    for part in cookie_header.split(";"):
        key, separator, value = part.strip().partition("=")
        if separator and key == "session_id":
            token = value
            break
    if not token:
        return None
    with session_lock:
        session = sessions.get(token)
        if session is None:
            return None
        return session["username"]


@app.route("/login/", methods=["POST"])
def login(headers, body):
    """Authenticate a user, allocate a peer, and create a session."""
    auth_headers = {
        "WWW-Authenticate": 'Basic realm="StreapRous"',
        "Cache-Control": "no-store"
    }

    authorization = headers.get("Authorization", "")
    try:
        request = Request()
        username, password = request.prepare_auth(authorization)
    except ValueError:
        return {
            "status": "error",
            "message": "Missing or invalid Basic Authentication"
        }, 401, auth_headers

    if (
        not username
        or not password
        or ACCOUNTS.get(username) != password
    ):
        return {
            "status": "error",
            "message": "Invalid username or password"
        }, 401, auth_headers

    try:
        peer_info = allocate_peer(username)
    except (RuntimeError, OSError) as exc:
        print(f"[Tracker] Peer allocation failed: {exc}")
        return {
            "status": "error",
            "message": "Unable to initialize peer"
        }, 503

    token = secrets.token_urlsafe(24)

    with session_lock:
        sessions[token] = {
            "username": username,
            "peer_id": peer_info["peer_id"],
        }

    return (
        {
            "status": "success",
            "username": username,
            "peer_id": peer_info["peer_id"],
            "ip": peer_info["ip"],
            "port": peer_info["port"]
        },
        200,
        {
            "Set-Cookie": (
                f"session_id={token}; Path=/; HttpOnly; SameSite=Lax"
            ),
            "Cache-Control": "no-store"
        },
    )


@app.route("/submit-info/", methods=["POST"])
def submit_info(headers, body):
    """Register or update a peer's online address at the Tracker."""
    try:
        data = _json_body(body)

        peer_id = data.get("peer_id")
        ip = data.get("ip")
        port = data.get("port")
        username = _username(data)

        if not isinstance(peer_id, str) or not peer_id.strip():
            raise ValueError("peer_id must be a non-empty string")

        peer_id = peer_id.strip()

        if not isinstance(ip, str) or not ip.strip():
            raise ValueError("ip must be a non-empty string")

        ip = ip.strip()

        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            raise ValueError("ip must be a valid IPv4 address")

        if (
            isinstance(port, bool)
            or not isinstance(port, int)
            or not 1 <= port <= 65535
        ):
            raise ValueError("port must be an integer from 1 to 65535")

        if username not in ACCOUNTS:
            raise ValueError("Unknown username")

        with peer_list_lock:
            existing_peer = peer_list.get(peer_id)

            if existing_peer is not None:
                if (
                    existing_peer["username"] != username
                    or existing_peer["ip"] != ip
                    or existing_peer["port"] != port
                ):
                    return {
                        "status": "error",
                        "message": "Peer ID already exists with different information"
                    }, 409

            for other_id, peer in peer_list.items():
                if (
                    other_id != peer_id
                    and peer["ip"] == ip
                    and peer["port"] == port
                    and peer["status"] == "online"
                ):
                    return {
                        "status": "error",
                        "message": "IP address and port are already in use"
                    }, 409

            peer_list[peer_id] = {
                "peer_id": peer_id,
                "ip": ip,
                "port": port,
                "username": username,
                "status": "online",
                "last_seen": time.time(),
            }

        return {
            "status": "registered",
            "message": "Peer đã đăng ký thành công"
        }, 200

    except ValueError as exc:
        return {
            "status": "error",
            "message": str(exc)
        }, 400


@app.route("/get-list/", methods=["GET"])
def get_list(headers, body):
    """API 3: return an array of active peer records; requires session Cookie."""
    if not _session_username(headers):
        return {"status": "error", "message": "Missing or invalid session cookie"}
    with peer_list_lock:
        # Public contract intentionally omits internal status/last_seen fields.
        return [
            {key: peer[key] for key in ("peer_id", "ip", "port", "username")}
            for peer in peer_list.values()
            if peer.get("status") == "online"
        ]


@app.route("/add-list/", methods=["POST"])
def add_list(headers, body):
    """API 4: create a channel if needed and add the user as a member."""
    try:
        data = _json_body(body)
        channel = data.get("channel")
        username = _username(data)
        if not isinstance(channel, str) or not channel.strip():
            raise ValueError("channel must be a non-empty string")
        channel = channel.strip()
        with channels_lock:
            record = channels.setdefault(channel, {"members": set(), "messages": []})
            record["members"].add(username)
        return {"status": "joined", "channel": channel}
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"status": "error", "message": str(exc)}


@app.route("/channel-list/", methods=["GET"])
def channel_list(headers, body):
    """List channels joined by the username authenticated by the session Cookie."""
    username = _session_username(headers)
    if not username:
        return {"status": "error", "message": "Missing or invalid session cookie"}
    with channels_lock:
        joined = [
            {"channel": name, "members_count": len(record["members"])}
            for name, record in channels.items()
            if username in record["members"]
        ]
    return {"channels": joined}


@app.route("/submit-message/", methods=["POST"])
def submit_message(headers, body):
    """Store an immutable channel message and queue notifications for members.

    P2P live delivery remains the responsibility of the peer APIs. This
    Tracker endpoint provides channel history/notification support for the UI.
    """
    try:
        data = _json_body(body)
        username = _session_username(headers)
        if not username:
            raise ValueError("Missing or invalid session cookie")
        if data.get("username") and data["username"] != username:
            raise ValueError("username does not match the session")
        channel = data.get("channel")
        content = data.get("content")
        if not isinstance(channel, str) or not channel.strip():
            raise ValueError("channel must be a non-empty string")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("content must be a non-empty string")
        channel = channel.strip()
        with channels_lock:
            record = channels.get(channel)
            if record is None or username not in record["members"]:
                raise ValueError("User must join the channel before sending messages")
            now = datetime.now()
            message = {
                "msg_id": "msg_{}_{}".format(now.strftime("%Y%m%d_%H%M%S"), uuid.uuid4().hex[:8]),
                "sender": username,
                "channel": channel,
                "content": content,
                "timestamp": now.strftime("%H:%M:%S"),
            }
            # Messages are append-only; there are intentionally no edit/delete APIs.
            record["messages"].append(message)
            with session_lock:
                for member in record["members"]:
                    if member != username:
                        notifications.setdefault(member, []).append({
                            "type": "new_message",
                            "channel": channel,
                            "message": dict(message),
                        })
        return {"status": "sent", "message": message}
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"status": "error", "message": str(exc)}


@app.route("/get-messages/", methods=["POST"])
def get_messages(headers, body):
    """Return the channel history for the scrollable UI message window."""
    try:
        data = _json_body(body)
        username = _session_username(headers)
        if not username:
            raise ValueError("Missing or invalid session cookie")
        if data.get("username") and data["username"] != username:
            raise ValueError("username does not match the session")
        channel = data.get("channel")
        if not isinstance(channel, str) or not channel.strip():
            raise ValueError("channel must be a non-empty string")
        channel = channel.strip()
        with channels_lock:
            record = channels.get(channel)
            if record is None or username not in record["members"]:
                raise ValueError("User must join the channel before reading messages")
            # Return copies; callers cannot mutate the Tracker's append-only log.
            return {"channel": channel, "messages": [dict(item) for item in record["messages"]]}
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {"status": "error", "message": str(exc)}


@app.route("/notifications/", methods=["GET"])
def get_notifications(headers, body):
    """Poll and consume pending new-message notifications for this session."""
    username = _session_username(headers)
    if not username:
        return {"status": "error", "message": "Missing or invalid session cookie"}
    with session_lock:
        pending = notifications.pop(username, [])
    return {"notifications": pending}


if __name__ == "__main__":
    app.prepare_address("0.0.0.0", 8001)
    app.run()
