"""Tracker APIs for authentication, peer discovery, channel membership."""

import json
import secrets
import threading
import time
import ipaddress

from daemon.streaprous import StreapRous
from daemon.request import Request
from hybrid_chat import peer_api
from hybrid_chat.peer_api import allocate_peer

app = StreapRous()
PEER_TIMEOUT = 30  # seconds
peer_list = {}                 # peer_id -> peer record
peer_list_lock = threading.RLock()
discovery_tokens = {}          # peer_id -> credential for the peer daemon
logged_out_peer_ids = set()    # reject delayed registration requests after logout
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

def _session_token(headers):
    cookie_header = headers.get("cookie", "") #Vì headers là một đối tượng CaseInsensitiveDict, nên không cần kiểm tra kiểu dữ liệu nữa
    token = None
    for part in cookie_header.split(";"):
        key, separator, value = part.strip().partition("=")
        if separator and key == "session_id":
            token = value
            break
    return token

def _session_username(headers):
    token = _session_token(headers)
    with session_lock:
        session = sessions.get(token)
        if session is None:
            return None
        return session["username"]

@app.route("/verify-session/", methods=["GET"])
def verify_session(headers, body):
    response_headers = {"Cache-Control": "no-store"}
    with session_lock:
        session = sessions.get(_session_token(headers))
        if session is None:
            return {
                "status": "error",
                "message": "Missing or invalid session cookie",
            }, 401, response_headers
        return {
            "username": session["username"],
            "peer_id": session["peer_id"],
        }, 200, response_headers

@app.route("/login/", methods=["POST"])
def login(headers, body):
    auth_headers = {
        "WWW-Authenticate": 'Basic realm="StreapRous"',
        "Cache-Control": "no-store"
    }

    # 1. Authenticate user (KEEP ORIGINAL)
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

    # 2. Parse request body
    try:
        data = _json_body(body)

        # CLI sends endpoint, browser does not.
        is_cli_login = "ip" in data or "port" in data

        if is_cli_login:
            ip = str(ipaddress.IPv4Address(data.get("ip", "")))
            port = data.get("port", 9000)

            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("Invalid peer port")

    except ValueError as exc:
        return {
            "status": "error",
            "message": str(exc)
        }, 400

    with session_lock:

        # 3. CLI login: KEEP ORIGINAL ALLOCATION FLOW
        if is_cli_login:
            try:
                peer_info, discovery_token = allocate_peer(
                    username, ip, port
                )
            except (RuntimeError, OSError, ValueError) as exc:
                print(f"[Tracker] Peer allocation failed: {exc}")
                return {
                    "status": "error",
                    "message": "Unable to allocate peer"
                }, 503

        # 4. Browser login: REUSE EXISTING PEER
        else:
            with peer_api._allocation_lock, peer_list_lock:
                peer_info = peer_api._allocated_peers.get(username)

                registered_peer = (
                    peer_list.get(peer_info["peer_id"])
                    if peer_info else None
                )

                if (
                    registered_peer is None
                    or registered_peer["status"] != "online"
                    or time.time() - registered_peer["last_seen"]
                        >= PEER_TIMEOUT
                ):
                    return {
                        "status": "error",
                        "message": "Please start Peer CLI first"
                    }, 409

        # 5. Create session (KEEP ORIGINAL)
        peer_id = peer_info["peer_id"]
        token = secrets.token_urlsafe(24)

        sessions[token] = {
            "username": username,
            "peer_id": peer_id,
        }

    # 6. Build response
    result = {
        "status": "success",
        "username": username,
        "peer_id": peer_id,
        "ip": peer_info["ip"],
        "port": peer_info["port"],
    }

    # Only CLI needs the discovery token.
    if is_cli_login:
        result["peer_token"] = discovery_token

    return (
        result,
        200,
        {
            "Set-Cookie": (
                f"session_id={token}; Path=/; HttpOnly; SameSite=Lax"
            ),
            "Cache-Control": "no-store"
        },
    )

def remove_peer(username, peer_id):
    """Remove a peer and its associated Tracker records."""
    with session_lock, peer_api._allocation_lock:
        allocation = peer_api._allocated_peers.get(username)
        if allocation and allocation["peer_id"] == peer_id:
            peer_api._allocated_peers.pop(username, None)
            with channels_lock:
                for channel, members in list(channels.items()):
                    members.discard(username)

                    if not members:
                        del channels[channel]

        with peer_list_lock:
            peer_list.pop(peer_id, None)
            discovery_tokens.pop(peer_id, None)
            logged_out_peer_ids.add(peer_id)

        for token, record in list(sessions.items()):
            if record["peer_id"] == peer_id:
                del sessions[token]      

@app.route("/logout/", methods=["POST"])
def logout(headers, body):
    response_headers = {
        "Set-Cookie": "session_id=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax",
        "Cache-Control": "no-store",
    }
    with session_lock:
        session = sessions.get(_session_token(headers))
        if session is None:
            return {"status": "error", "message": "Missing or invalid session cookie"}, 401, response_headers
        username, peer_id = session["username"], session["peer_id"]
        remove_peer(username, peer_id)
    return {"status": "success"}, 200, response_headers


@app.route("/submit-info/", methods=["POST"])
def submit_info(headers, body):
    try:
        data = _json_body(body)

        peer_id = data.get("peer_id")
        ip = data.get("ip")
        port = data.get("port")
        username = _username(data)
        discovery_token = headers.get("peer_token")
        if discovery_token is not None and (not discovery_token.isascii() or len(discovery_token) < 32):
            raise ValueError("Invalid peer discovery token")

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

        with peer_api._allocation_lock, peer_list_lock:
            if peer_id in logged_out_peer_ids:
                return {"status": "error", "message": "Peer has logged out"}, 410
            
            if peer_id not in discovery_tokens or not secrets.compare_digest(
                discovery_tokens[peer_id], discovery_token or ""):
                return {"status": "error", "message": "Invalid peer discovery token"}, 403
            allocated = peer_api._allocated_peers.get(username)

            if (allocated is None or allocated["peer_id"] != peer_id or allocated["ip"] != ip or allocated["port"] != port):
                return { "status": "error", "message": "Peer information does not match allocation" }, 403

            existing_peer = peer_list.get(peer_id)
            if existing_peer is not None:
                if (existing_peer["username"] != username or existing_peer["ip"] != ip
                    or existing_peer["port"] != port):
                    return {"status": "error", "message": "Peer ID already exists with different information"}, 409

            for other_id, peer in peer_list.items():
                if (
                    other_id != peer_id and peer["ip"] == ip and peer["port"] == port and peer["status"] == "online"):
                    return {
                        "status": "error",
                        "message": "IP address and port are already in use"
                    }, 409

            if discovery_token:
                discovery_tokens[peer_id] = discovery_token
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
            "message": "Peer successfully registered with the Tracker"
        }, 200

    except ValueError as exc:
        return {
            "status": "error",
            "message": str(exc)
        }, 400


@app.route("/get-list/", methods=["GET"])
def get_list(headers, body):

    with session_lock, peer_api._allocation_lock, peer_list_lock:

        # 1. Remove inactive peers
        now = time.time()

        for peer_id, peer in list(peer_list.items()):
            if now - peer["last_seen"] >= PEER_TIMEOUT:
                remove_peer(peer["username"], peer_id)
                print(f"[Tracker] Peer timed out: {peer['username']}")

        # 2. Authenticate browser session
        authenticated = _session_username(headers)

        # 3. Authenticate peer and update heartbeat
        peer_id = headers.get("peer_id")
        expected = discovery_tokens.get(peer_id)
        supplied = headers.get("peer_token", "")

        if (
            expected
            and supplied.isascii()
            and secrets.compare_digest(expected, supplied)
            and peer_id in peer_list
        ):
            authenticated = True
            peer_list[peer_id]["last_seen"] = time.time()

        # 4. Reject unauthorized requests
        if not authenticated:
            return {
                "status": "error",
                "message": "Missing or invalid credentials"
            }, 401, {
                "WWW-Authenticate": 'Basic realm="StreapRous"',
                "Cache-Control": "no-store"
            }

        # 5. Return online peers
        with channels_lock:
            return [{
                "peer_id": peer["peer_id"],
                "username": peer["username"],
                "ip": peer["ip"],
                "port": peer["port"],
                "status": peer["status"],
                "channels": [
                    name
                    for name, members in channels.items()
                    if peer["username"] in members
                ],
            }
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
        with session_lock, channels_lock:
            if _session_username(headers) != username:
                return {"status": "error", "message": "Missing or invalid session cookie"}, 401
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


def start_tracker(ip="0.0.0.0", port=8000):

    from start_backend import (
        setup_rst_block,
        detect_interface
    )

    interface = detect_interface(ip)

    setup_rst_block(ip, port)

    app.prepare_address(ip, port)
    app.run(interface=interface)
