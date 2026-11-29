"""Tracker APIs for authentication, peer discovery, channel membership."""

import json
import secrets
import threading
import time
import ipaddress

from daemon.streaprous import StreapRous
from daemon.request import Request
from hybrid_chat.peer_api import allocate_peer

app = StreapRous()

peer_list = {}                 # peer_id -> peer record
peer_list_lock = threading.RLock()
channels = {}                  # channel -> set of usernames
channels_lock = threading.RLock()
sessions = {}                  # session_id -> {username, peer_id}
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
    if not _session_username(headers):
        return {
            "status": "error",
            "message": "Missing or invalid session cookie"
        }, 401, {
            "WWW-Authenticate": 'Basic realm="StreapRous"',
            "Cache-Control": "no-store"
        }
    with peer_list_lock:
        return [
            {"peer_id": peer["peer_id"], "username": peer["username"], "ip": peer["ip"], "port": peer["port"], "status": peer["status"]}
            for peer in peer_list.values()
            if peer.get("status") == "online"
        ], 200


@app.route("/add-list/", methods=["POST"])
def add_list(headers, body):
    username = _session_username(headers)
    if not username:
        return {
            "status": "error",
            "message": "Missing or invalid session cookie"
        }, 401, {
            "WWW-Authenticate": 'Basic realm="StreapRous"',
            "Cache-Control": "no-store"
        }
    try:
        data = _json_body(body)
        channel = data.get("channel")
        if "username" in data and data["username"] != username:
            return {
                "status": "error",
                "message": "Username does not match the session"
            }, 403
        if not isinstance(channel, str) or not channel.strip():
            raise ValueError("channel must be a non-empty string")
        channel = channel.strip()
        with channels_lock:
            channels.setdefault(channel, set()).add(username)
        return {"status": "joined", "channel": channel}, 200
    except ValueError as exc:
        return {
            "status": "error",
            "message": str(exc)
        }, 400

@app.route("/channel-list/", methods=["GET"])
def channel_list(headers, body):
    username = _session_username(headers)
    if not username:
        return {
            "status": "error",
            "message": "Missing or invalid session cookie"
        }, 401, {
            "WWW-Authenticate": 'Basic realm="StreapRous"',
            "Cache-Control": "no-store"
        }
    with channels_lock:
        joined = [
            {"channel": name, "members_count": len(members)}
            for name, members in channels.items()
            if username in members
        ]
    return {"channels": joined}, 200


if __name__ == "__main__":
    # Keep the Tracker on StreapRous port 8001 for peer traffic and API requests.
    app.prepare_address("0.0.0.0", 8001)
    app.run()
