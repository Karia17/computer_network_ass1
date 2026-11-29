import ipaddress
import json
import multiprocessing
import os
import socket
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from start_backend import setup_rst_block
import daemon.backend as backend_module
from daemon.streaprous import StreapRous
from streaprous_socket.streaprous_raw_connection import (
    close_connection,
    connect_raw,
    connections as raw_connections,
    connections_lock as raw_connections_lock,
    run_conn_recv,
    run_conn_send,
    get_interface_ip,
)


app = StreapRous()
peer_directory = {}
peer_directory_lock = threading.RLock()
connected_peer = {}          # (peer IP, peer listening port) -> peer + conn_info
_accept_peer_thread = None
_peer_connect_locks = {}
_peer_connect_locks_guard = threading.Lock()
message_queue = []
message_queue_lock = threading.Lock()
local_peer_info = {}
raw_interface = None
local_tracker_url = None
_allocation_lock = threading.RLock()
_allocated_peers = {}       # username -> peer info reserved by this Tracker process
_peer_processes = {}        # username -> spawned peer process
message_sequence = 0        # monotonically increasing outgoing peer message number
message_sequence_lock = threading.Lock()


def _configured_tracker_url():
    url = local_tracker_url or os.environ.get("HYBRID_CHAT_TRACKER_URL")
    if url:
        return url
    interface_name = os.environ.get("HYBRID_CHAT_INTERFACE") or None
    return f"http://{get_interface_ip(interface_name)}:8001"


def _parse_json(body):
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    if not isinstance(body, str):
        raise ValueError("Request body must be JSON")
    value = json.loads(body or "{}")
    if not isinstance(value, dict):
        raise ValueError("JSON body must be a JSON object")
    return value


def _validate_peer(data, peer_list):
    target_user = data.get("target_user")
    target_user = target_user.strip() if isinstance(target_user, str) else ""
    if not target_user:
        raise ValueError("target_user must be a non-empty string\n")
    if not isinstance(peer_list, list):
        raise ValueError("peer_list must be the list returned by Tracker /get-list/\n")
    for peer in peer_list:
        if not isinstance(peer, dict) or peer.get("username") != target_user:
            continue
        if not {"peer_id", "ip", "port"}.issubset(peer):
            raise ValueError("Target peer record is missing required fields\n")
        if not isinstance(peer["ip"], str) or not peer["ip"].strip():
            raise ValueError("Target peer has an invalid IP address\n")
        port = peer["port"]
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("Target peer has an invalid port\n")
        return dict(peer)
    raise ValueError(f"No peer found for target_user: {target_user}\n")


def _parse_response_head(head):
    status_line, *headers = head.split(b"\r\n")
    try:
        status_code = int(status_line.decode("ascii", errors="replace").split()[1])
    except (IndexError, ValueError) as exc:
        raise ValueError("Peer returned an invalid HTTP status line\n") from exc
    for line in headers:
        name, separator, value = line.partition(b":")
        if separator and name.strip().lower() == b"content-length":
            return status_code, int(value.strip())
    return status_code, None


def _raw_http_request(peer, method, path, payload=None, timeout=8.0, headers=None,
                      connect_if_needed=True):
    """Send one HTTP request through the project's StreapRous raw transport."""
    raw_socket = backend_module.raw_socket_server
    if raw_socket is None:
        raise RuntimeError("Peer raw server is not running")
    local_ip = local_peer_info.get("ip")
    if not local_ip:
        raise RuntimeError("This daemon has no advertised local peer IP")
    local_port = local_peer_info.get("port")
    if isinstance(local_port, bool) or not isinstance(local_port, int) or not 1 <= local_port <= 65535:
        raise RuntimeError("This daemon has no valid peer listening port")

    body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    header_lines = [
        f"{method} {path} HTTP/1.1",
        f"Host: {peer['ip']}:{peer['port']}",
        "Content-Type: application/json; charset=utf-8",
        f"Content-Length: {len(body)}",
        "Connection: close", ]
    
    for name, value in (headers or {}).items():
        if (not isinstance(name, str) or not isinstance(value, str)
                or not name or ":" in name or "\r" in name or "\n" in name
                or "\r" in value or "\n" in value):
            raise ValueError("Invalid additional HTTP header")
        if name.lower() in {"host", "content-type", "content-length", "connection"}:
            raise ValueError("Cannot override a reserved HTTP header")
        header_lines.append(f"{name}: {value}")
    request_bytes = ("\r\n".join(header_lines) + "\r\n\r\n").encode("ascii") + body

    connection_key = (peer["ip"], int(peer["port"]))
    with raw_connections_lock:
        conn_info = raw_connections.get(connection_key)
        if conn_info is not None and conn_info.state != "ESTABLISHED":
            conn_info = None
    if conn_info is None:
        if not connect_if_needed:
            raise ConnectionError("Peer connection is not established")
        conn_info = connect_raw(
            raw_socket,
            local_ip=local_ip,
            remote_ip=peer["ip"],
            remote_port=int(peer["port"]),
            interface_name=raw_interface,
            timeout=timeout,
            local_port=local_port,
        )
    if conn_info is None or conn_info.state != "ESTABLISHED":
        raise ConnectionError("Peer connection is not established")
    try:
        sent = run_conn_send(raw_socket, conn_info, request_bytes)
        if sent != len(request_bytes):
            raise ConnectionError("Raw transport did not send the complete HTTP request")

        response = bytearray()
        status_code = None
        expected_length = None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = run_conn_recv(
                raw_socket, conn_info,
                timeout=max(0.01, deadline - time.monotonic()),
            )
            if not chunk:
                break
            response.extend(chunk)
            if status_code is None:
                end = response.find(b"\r\n\r\n")
                if end < 0:
                    continue
                status_code, expected_length = _parse_response_head(response[:end])
                del response[:end + 4]
            if expected_length is not None and len(response) >= expected_length:
                break

        if status_code is None:
            raise ValueError("Peer returned an invalid HTTP response\n")
        if expected_length is not None and len(response) < expected_length:
            raise TimeoutError("Timed out while receiving the peer HTTP response body\n")
        try:
            decoded = json.loads(response[:expected_length].decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            decoded = {"body": response.decode("utf-8", errors="replace")}
        return status_code, decoded
    finally:
        # The HTTP adapter closes each raw connection after one request.
        close_connection(raw_socket, conn_info)


def _request_peer_list(headers, data):
    """Get the Tracker peer list from the request or the caller's session."""
    peers = data.get("peer_list", data.get("peers"))
    if peers is not None:
        return peers

    headers = headers if isinstance(headers, dict) else {}
    cookie = headers.get("cookie", headers.get("Cookie"))
    if not cookie:
        raise ValueError("Provide peer_list or a valid Tracker session cookie\n")

    tracker_peer = _tracker_endpoint(_configured_tracker_url())
    try:
        status, peers = _raw_http_request(
            tracker_peer, "GET", "/get-list/", timeout=5, headers={"Cookie": cookie}
        )
    except (RuntimeError, OSError, ValueError) as exc:
        raise RuntimeError("Could not retrieve the Tracker peer list: {}\n".format(exc)) from exc
    if status != 200:
        raise RuntimeError("Tracker rejected the peer-list request: {}\n".format(peers))
    return peers


def _tracker_endpoint(tracker_url):
    """Parse the project's plain-HTTP Tracker URL into a raw-peer endpoint."""
    scheme, separator, address = tracker_url.partition("://")
    if not separator or scheme.lower() != "http":
        raise ValueError("Raw StreapRous transport supports Tracker URLs using http://\n")
    authority = address.split("/", 1)[0]
    if not authority or "@" in authority or authority.startswith("["):
        raise ValueError("Tracker URL must contain an IPv4 address or hostname\n")
    host_part, separator, port_part = authority.rpartition(":")
    hostname = host_part if separator else authority
    try:
        port = int(port_part) if separator else 80
    except ValueError as exc:
        raise ValueError("Tracker URL has an invalid port\n") from exc
    if not hostname or not 1 <= port <= 65535:
        raise ValueError("Tracker URL has an invalid host or port\n")
    try:
        ip = socket.gethostbyname(hostname)
    except OSError as exc:
        raise RuntimeError("Could not resolve Tracker host {}: {}".format(hostname, exc)) from exc
    return {"ip": ip, "port": port}


def accept_peer():
    """Track established sessions; the backend owns the handshake."""
    while True:
        with peer_directory_lock:
            with raw_connections_lock:
                live = {
                    (conn.client_ip, int(conn.client_port)): conn
                    for conn in raw_connections.values() if conn.state == "ESTABLISHED"
                }
            for endpoint in connected_peer.keys() - live.keys():
                del connected_peer[endpoint]
            for endpoint, conn in live.items():
                peer = peer_directory.setdefault(endpoint, {"ip": endpoint[0], "port": endpoint[1]})
                previous = connected_peer.get(endpoint, {})
                connected_peer[endpoint] = {
                    "peer": dict(peer),
                    "conn_info": conn,
                    "created_by": (previous.get("created_by") if previous.get("conn_info") is conn
                                   else "accept-peer"),
                }
        time.sleep(0.2)


def _ensure_accept_peer_listener():
    """Start the passive-connection monitor once; backend.accept stays the listener."""
    global _accept_peer_thread
    with peer_directory_lock:
        if _accept_peer_thread is None or not _accept_peer_thread.is_alive():
            _accept_peer_thread = threading.Thread(
                target=accept_peer,
                name="peer-connection-monitor",
                daemon=True, )
            _accept_peer_thread.start()


def register_with_tracker(tracker_url, peer_info, timeout=5):
    """Register this peer with the Tracker over StreapRous raw TCP."""
    required = ("peer_id", "ip", "port", "username")
    missing = [field for field in required if field not in peer_info]
    if missing:
        raise ValueError("Missing peer fields: " + ", ".join(missing))

    try:
        status, result = _raw_http_request(
            _tracker_endpoint(tracker_url), "POST", "/submit-info/", peer_info, timeout=timeout
        )
    except (RuntimeError, OSError, ValueError) as exc:
        raise RuntimeError(f"Could not register peer with Tracker: {exc}") from exc

    if isinstance(result, dict):
        if status == 200 and result.get("status") == "registered":
            return result
        if result.get("message"):
            raise RuntimeError(result["message"])
    raise RuntimeError("Tracker rejected peer registration")


def _register_with_retry(tracker_url, peer_info):
    while True:
        try:
            result = register_with_tracker(tracker_url, peer_info)
            print(f"[Peer] Tracker registration succeeded: {result}")
            return
        except (RuntimeError, ValueError) as exc:
            print(f"[Peer] Tracker registration failed: {exc}. Retrying in 5s.")
            time.sleep(5)


def _allocate_peer_port(peer_list):
    """Choose the lowest free peer port from 9000, reusing gaps in the list."""
    occupied = {
        peer.get("port") for peer in peer_list.values()
        if isinstance(peer, dict) and peer.get("status") == "online"
    }
    occupied.update(info["port"] for info in _allocated_peers.values())

    for port in range(9000, 65536):
        if port in occupied:
            continue
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("0.0.0.0", port))
        except OSError:
            continue
        return port
    raise RuntimeError("No free peer port is available from port 9000 onward")


def allocate_peer(username):
    """Allocate a peer identity for a logged-in user and start its peer process.
    """
    if not isinstance(username, str) or not username.strip():
        raise ValueError("username must be a non-empty string")
    username = username.strip()
    for name in ("__main__", "hybrid_chat.tracker_api"):
        module = sys.modules.get(name)
        peer_list = getattr(module, "peer_list", None)
        tracker_peer_list_lock = getattr(module, "peer_list_lock", None)
        if isinstance(peer_list, dict) and tracker_peer_list_lock is not None:
            break
    else:
        raise RuntimeError("allocate_peer must be called from the Tracker process")

    tracker_url = _configured_tracker_url()
    interface_name = os.environ.get("HYBRID_CHAT_INTERFACE") or None

    with _allocation_lock:
        # Release reservations whose peer process exited and whose peer has
        # disappeared from the Tracker's online list.
        with tracker_peer_list_lock:
            online_usernames = {
                peer.get("username") for peer in peer_list.values()
                if isinstance(peer, dict) and peer.get("status") == "online"
            }
        for name in _allocated_peers.keys() - online_usernames - {username}:
            process = _peer_processes.get(name)
            if process is not None and not process.is_alive():
                del _allocated_peers[name], _peer_processes[name]

        peer_info = _allocated_peers.get(username)
        if peer_info is not None:
            process = _peer_processes.get(username)
            if process is not None and process.is_alive():
                return dict(peer_info)
        else:
            with tracker_peer_list_lock:
                registered = next((dict(peer) for peer in peer_list.values()
                                   if peer.get("username") == username
                                   and peer.get("status") == "online"), None)
                if registered is not None:
                    return registered

                peer_info = {
                    "peer_id": "peer_" + uuid.uuid4().hex,
                    "username": username,
                    "ip": get_interface_ip(interface_name),
                    "port": _allocate_peer_port(peer_list), }

        process = multiprocessing.Process(
            target=main,
            args=(peer_info, interface_name, tracker_url),
            name=f"peer-{username}",
            daemon=True, )
        
        process.start()
        _allocated_peers[username] = peer_info
        _peer_processes[username] = process
        return dict(peer_info)

@app.route("/connect-peer/", methods=["POST"])
def connect_peer(headers, body):
    """Connect to target_user using the supplied peer list or the Tracker."""
    try:
        data = _parse_json(body)
        peer_list = _request_peer_list(headers, data)
        peer = _validate_peer(data, peer_list)
        if (peer["peer_id"] == local_peer_info.get("peer_id")
                or peer.get("username") == local_peer_info.get("username")):
            raise ValueError("A peer cannot connect to itself")

        _ensure_accept_peer_listener()
        peer["ip"] = peer["ip"].strip()
        connection_key = (peer["ip"], peer["port"])

        raw_socket = backend_module.raw_socket_server
        if raw_socket is None:
            raise RuntimeError("Peer raw server is not running")
        local_ip = local_peer_info.get("ip")
        local_port = local_peer_info.get("port")
        if (not local_ip or isinstance(local_port, bool)
                or not isinstance(local_port, int) or not 1 <= local_port <= 65535):
            raise RuntimeError("This daemon has no valid local peer address")

        # Serialize concurrent API requests to this endpoint. connect_raw()
        # itself reuses an existing ESTABLISHED ConnectionInfo.
        with _peer_connect_locks_guard:
            connect_lock = _peer_connect_locks.setdefault(connection_key, threading.Lock())
        with connect_lock:
            conn_info = connect_raw(
                raw_socket,
                local_ip=local_ip,
                remote_ip=peer["ip"],
                remote_port=peer["port"],
                interface_name=raw_interface,
                timeout=8.0,
                local_port=local_port, )
            if conn_info is None or conn_info.state != "ESTABLISHED":
                raise ConnectionError("Raw TCP connection was not established")

            # This directory records known peers only after a successful
            # handshake; connected_peer stores the live transport session.
            with peer_directory_lock:
                peer_directory[connection_key] = peer
                connected_peer[connection_key] = {
                    "peer": dict(peer),
                    "conn_info": conn_info,
                    "created_by": "connect-peer", }
        return {"status": "connected", "target_port": peer["port"]}
    except (ValueError, RuntimeError, OSError) as exc:
        return {"status": "error", "message": str(exc)}

@app.route("/receive-message/", methods=["POST"])
def receive_message(headers, body):
    """Queue and display a message as soon as it arrives from another peer."""
    try:
        message = _parse_json(body)
        required_fields = (
            "message_id", "sender", "receiver", "channel",
            "type", "content", "timestamp", )
        for field in required_fields:
            if field not in message:
                raise ValueError("Missing message field: " + field)

        for field in required_fields:
            if field == "type":
                continue  # Checked against the allowed message types below.
            value = message[field]
            if not isinstance(value, str) or not value.strip():
                raise ValueError("{} must be a non-empty string".format(field))

        message_type = message["type"]
        if message_type not in ("direct", "broadcast"):
            raise ValueError("type must be 'direct' or 'broadcast'")

        receiver = message["receiver"]
        if message_type == "direct":
            if receiver == "all":
                raise ValueError("Direct message cannot target 'all'")
            if receiver != local_peer_info.get("username"):
                raise ValueError("Message receiver does not match this peer")
        elif receiver != "all":
            raise ValueError("Broadcast receiver must be 'all'")

        message_id = message["message_id"]
        ack = {"status": "received", "message_id": message_id}
        with message_queue_lock:
            if any(item["message_id"] == message_id for item in message_queue):
                return ack
            message_queue.append(message)
        print(
            f"[Peer {local_peer_info.get('username')!r}] From {message['sender']!r} "
            f"in {message['channel']!r}: {message['content']!r}",
            flush=True, )
        return ack
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}

@app.route("/messages/", methods=["GET"])
def get_messages(headers, body):
    """Return a snapshot of messages for the UI; messages remain queued."""
    with message_queue_lock:
        return {"messages": [dict(message) for message in message_queue]}


def _new_message(channel, content, receiver, message_type):
    if not isinstance(channel, str) or not channel.strip():
        raise ValueError("channel must be a non-empty string")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("content must be a non-empty string")
    return {
        "sender": local_peer_info.get("username", "unknown"),
        "receiver": receiver,
        "channel": channel.strip(),
        "type": message_type,
        "content": content,
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),}


def _next_message_id(sender_peer_id, receiver_peer_id):
    global message_sequence
    with message_sequence_lock:
        message_sequence += 1
        return f"msg_{sender_peer_id}_{receiver_peer_id}_{message_sequence}"


def _received_ack(status, response):
    return status == 200 and isinstance(response, dict) and response.get("status") == "received"


@app.route("/send-peer/", methods=["POST"])
def send_peer(headers, body):
    """Send a direct message to a known peer at (target_ip, target_port)."""
    try:
        data = _parse_json(body)
        target_port = data.get("target_port")
        target_ip = data.get("target_ip")
        if isinstance(target_port, bool) or not isinstance(target_port, int):
            raise ValueError("target_port must be an integer")
        if not isinstance(target_ip, str) or not target_ip.strip():
            raise ValueError("target_ip must be a non-empty string")
        with peer_directory_lock:
            peer = peer_directory.get((target_ip.strip(), target_port))
        if peer is None:
            return {
                "status": "error",
                "message": "Unknown target_port; call /connect-peer/ first",
            }, 409
        receiver_peer_id = peer.get("peer_id")
        message = _new_message(
            data.get("channel", "general"), data.get("content"),
            peer.get("username", receiver_peer_id), "direct",
        )
        sender_peer_id = local_peer_info.get("peer_id")
        if not sender_peer_id or not receiver_peer_id:
            return {"status": "error", "message": "Sender and receiver peer IDs are required"}, 500
        message["message_id"] = _next_message_id(sender_peer_id, receiver_peer_id)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}, 400

    try:
        status, response = _raw_http_request(peer, "POST", "/receive-message/", message)
    except TimeoutError as exc:
        return {"status": "error", "message": str(exc)}, 504
    except (ValueError, RuntimeError, OSError) as exc:
        return {"status": "error", "message": str(exc)}, 502

    if not _received_ack(status, response):
        return {"status": "error", "target_port": target_port, "response": response}, 502
    return {"status": "sent", "msg_id": message["message_id"]}

@app.route("/broadcast-peer/", methods=["POST"])
def broadcast_peer(headers, body):
    try:
        data = _parse_json(body)
        message = _new_message(data.get("channel"), data.get("content"), "all", "broadcast")
        sender_peer_id = local_peer_info.get("peer_id")
        if not sender_peer_id:
            raise ValueError("Sender peer ID is required")
        message["message_id"] = _next_message_id(sender_peer_id, "all")
        local_endpoint = (
            str(local_peer_info.get("ip", "")).strip(),
            local_peer_info.get("port"),)
        candidates = []
        with peer_directory_lock:
            for endpoint, record in peer_directory.items():
                if endpoint == local_endpoint:
                    continue
                peer = dict(record)
                if not isinstance(peer.get("ip"), str) or not peer["ip"].strip():
                    continue
                try:
                    port = int(peer["port"])
                except (TypeError, ValueError):
                    continue
                if not 1 <= port <= 65535:
                    continue
                peer["ip"] = peer["ip"].strip()
                peer["port"] = port
                if (peer.get("peer_id") == sender_peer_id
                        or peer.get("username") == local_peer_info.get("username")):
                    continue
                joined_channels = peer.get("channels")
                if joined_channels is not None and message["channel"] not in joined_channels:
                    continue
                candidates.append(peer)

        def deliver(peer):
            try:
                status, response = _raw_http_request(peer, "POST", "/receive-message/", message)
            except (RuntimeError, OSError, ValueError):
                return False
            return _received_ack(status, response)

        receivers_count = 0
        if candidates:
            with ThreadPoolExecutor(max_workers=min(16, len(candidates))) as executor:
                receivers_count = sum(executor.map(deliver, candidates))
        return {
            "status": "broadcasted",
            "receivers_count": receivers_count,
        }
    except (ValueError, RuntimeError, OSError) as exc:
        return {"status": "error", "message": str(exc)}


def main(peer_info, interface_name=None, tracker_url=None):
    """Run an allocated peer on its shared HTTP and raw TCP port."""
    global local_tracker_url, raw_interface

    if not isinstance(peer_info, dict):
        raise ValueError("peer_info must be a dictionary")
    text_fields = ("peer_id", "username", "ip")
    missing = [key for key in (*text_fields, "port") if key not in peer_info]
    if missing:
        raise ValueError("Missing peer fields: " + ", ".join(missing))

    validated_peer_info = {}
    for field in text_fields:
        value = peer_info[field]
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            raise ValueError(f"{field} must be a non-empty string")
        validated_peer_info[field] = value

    try:
        ipaddress.ip_address(validated_peer_info["ip"])
    except ValueError as exc:
        raise ValueError("ip must be a valid IPv4 or IPv6 address") from exc

    port = peer_info["port"]
    if isinstance(port, bool) or not isinstance(port, int):
        raise ValueError("port must be an integer")
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    validated_peer_info["port"] = port

    local_peer_info.clear()
    local_peer_info.update(validated_peer_info)
    local_tracker_url = tracker_url or _configured_tracker_url()
    raw_interface = interface_name

    setup_rst_block(validated_peer_info["ip"], port)
    print("[Peer] Starting {username} as {peer_id} at {ip}:{port}".format(**validated_peer_info))
    threading.Thread(
        target=_register_with_retry, args=(local_tracker_url, validated_peer_info), daemon=True,
    ).start()

    app.prepare_address("0.0.0.0", port)
    _ensure_accept_peer_listener()
    app.run()
