"""HTTP API hosted by a peer daemon; peer-to-peer HTTP uses StreapRous raw TCP."""

import json
import multiprocessing
import os
import socket
import sys
import threading
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import daemon.backend as backend_module
from daemon.streaprous import StreapRous
from streaprous_socket.streaprous_raw_connection import get_interface_ip
from streaprous_socket.streaprous_raw_connection import (
    close_connection,
    connect_raw,
    connections as raw_connections,
    connections_lock as raw_connections_lock,
    run_conn_recv,
    run_conn_send,
)


app = StreapRous()
peer_directory = {}
peer_directory_lock = threading.RLock()
connected_peer = {}          # (peer IP, peer listening port) -> peer + conn_info
_accept_peer_thread = None
_accept_peer_running = threading.Event()
_peer_connect_locks = {}
_peer_connect_locks_guard = threading.Lock()
message_queue = []
message_queue_lock = threading.Lock()
local_peer_info = {}
raw_interface = None
_allocation_lock = threading.RLock()
_allocated_peers = {}       # username -> peer info reserved by this Tracker process
_peer_processes = {}        # username -> spawned peer process


def _parse_json(body):
    if isinstance(body, bytes):
        body = body.decode("utf-8")
    if not isinstance(body, str):
        raise ValueError("Request body must be JSON")
    value = json.loads(body or "{}")
    if not isinstance(value, dict):
        raise ValueError("JSON body must be a JSON object")
    return value


def _http_response_parts(response):
    head, separator, body = response.partition(b"\r\n\r\n")
    if not separator:
        raise ValueError("Peer returned an invalid HTTP response")
    status_line = head.split(b"\r\n", 1)[0].decode("ascii", errors="replace")
    try:
        status_code = int(status_line.split()[1])
    except (IndexError, ValueError) as exc:
        raise ValueError("Peer returned an invalid HTTP status line") from exc
    return status_code, body


def _raw_http_request(peer, method, path, payload=None, timeout=8.0):
    """ADDED: send one HTTP request over the StreapRous raw TCP transport."""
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
    request_bytes = (
        "{} {} HTTP/1.1\r\n".format(method, path)
        + "Host: {}:{}\r\n".format(peer["ip"], peer["port"])
        + "Content-Type: application/json; charset=utf-8\r\n"
        + "Content-Length: {}\r\n".format(len(body))
        + "Connection: close\r\n\r\n"
    ).encode("ascii") + body

    connection_key = (peer["ip"], int(peer["port"]))
    with raw_connections_lock:
        conn_info = raw_connections.get(connection_key)
        if conn_info is not None and conn_info.state != "ESTABLISHED":
            conn_info = None
    if conn_info is None:
        conn_info = connect_raw(
            raw_socket,
            local_ip=local_ip,
            remote_ip=peer["ip"],
            remote_port=int(peer["port"]),
            interface_name=raw_interface,
            timeout=timeout,
            # Reuse the sole advertised/listening port; the dispatcher routes
            # packets by that destination port and the remote (IP, port) tuple.
            local_port=local_port,
        )
    try:
        sent = run_conn_send(raw_socket, conn_info, request_bytes)
        if sent != len(request_bytes):
            raise ConnectionError("Raw transport did not send the complete HTTP request")

        response = bytearray()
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
            if b"\r\n\r\n" in response:
                header_bytes, response_body = bytes(response).split(b"\r\n\r\n", 1)
                for line in header_bytes.split(b"\r\n")[1:]:
                    name, sep, value = line.partition(b":")
                    if sep and name.strip().lower() == b"content-length":
                        expected_length = int(value.strip())
                        break
                if expected_length is not None and len(response_body) >= expected_length:
                    break

        status_code, response_body = _http_response_parts(bytes(response))
        if expected_length is not None and len(response_body) < expected_length:
            raise TimeoutError("Timed out while receiving the peer HTTP response body")
        try:
            decoded = json.loads(response_body[:expected_length].decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            decoded = {"body": response_body.decode("utf-8", errors="replace")}
        return status_code, decoded
    finally:
        close_connection(raw_socket, conn_info)


def _validate_peer(data, peer_list):
    target_user = (data.get("target_user") if isinstance(data, dict) else None)
    if not isinstance(target_user, str) or not target_user.strip():
        raise ValueError("target_user must be a non-empty string")
    if not isinstance(peer_list, list):
        raise ValueError("peer_list must be the list returned by Tracker /get-list/")
    for peer in peer_list:
        if (isinstance(peer, dict)
                and peer.get("username") == target_user.strip()):
            required = ("peer_id", "ip", "port", "username")
            if any(field not in peer for field in required):
                raise ValueError("Target peer record is missing required fields")
            if not isinstance(peer["ip"], str) or not peer["ip"].strip():
                raise ValueError("Target peer has an invalid IP address")
            port = peer["port"]
            if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
                raise ValueError("Target peer has an invalid port")
            return dict(peer)
    raise ValueError("No peer found for target_user: {}".format(target_user.strip()))


def _request_peer_list(headers, data):
    """Get the Tracker peer list from the request or the caller's session."""
    peers = data.get("peer_list", data.get("peers"))
    if peers is not None:
        return peers

    cookie = ""
    if isinstance(headers, dict):
        cookie = headers.get("cookie", headers.get("Cookie", ""))
    if not cookie:
        raise ValueError("Provide peer_list or a valid Tracker session cookie")

    tracker_url = os.environ.get("HYBRID_CHAT_TRACKER_URL", "http://127.0.0.1:8001")
    request = Request(
        tracker_url.rstrip("/") + "/get-list/",
        headers={"Cookie": cookie},
        method="GET",
    )
    try:
        with urlopen(request, timeout=5) as response:
            peers = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("Could not retrieve the Tracker peer list: {}".format(exc)) from exc
    return peers


def _peer_connect_lock(endpoint):
    """Get a lock that serializes connection attempts to one peer endpoint."""
    with _peer_connect_locks_guard:
        return _peer_connect_locks.setdefault(endpoint, threading.Lock())


def accept_peer():
    """Track passive raw TCP handshakes accepted by StreapRous' backend.

    The backend's existing accept() loop owns the SYN queue and handshake.
    This monitor records each resulting ConnectionInfo without creating a
    second consumer for the dispatcher's SYN queue.
    """
    _accept_peer_running.set()
    while _accept_peer_running.is_set():
        with raw_connections_lock:
            sessions = list(raw_connections.values())
        live_endpoints = set()
        for conn_info in sessions:
            if conn_info.state != "ESTABLISHED":
                continue
            # connect_raw() stores the remote endpoint in client_ip/client_port
            # on the initiating peer; accept() uses the same fields for the
            # remote initiator. Thus this tuple identifies the other peer on
            # both sides of the raw connection.
            endpoint = (conn_info.client_ip, int(conn_info.client_port))
            live_endpoints.add(endpoint)
            with peer_directory_lock:
                peer = next((dict(record) for record in peer_directory.values()
                            if record.get("ip") == endpoint[0]
                            and record.get("port") == endpoint[1]), None)
                connected_peer[endpoint] = {
                    "peer": peer or {
                        "ip": conn_info.client_ip,
                        "port": conn_info.client_port,
                    },
                    "conn_info": conn_info,
                }

        with peer_directory_lock:
            for endpoint in list(connected_peer):
                if endpoint not in live_endpoints:
                    connected_peer.pop(endpoint, None)
        time.sleep(0.2)


def _ensure_accept_peer_listener():
    """Start the passive-connection monitor once; backend.accept stays the listener."""
    global _accept_peer_thread
    if _accept_peer_thread is None or not _accept_peer_thread.is_alive():
        _accept_peer_thread = threading.Thread(
            target=accept_peer,
            name="peer-connection-monitor",
            daemon=True,
        )
        _accept_peer_thread.start()

def register_with_tracker(tracker_url, peer_info, timeout=5):
    """POST this peer's registration JSON to the Tracker."""
    required = ("peer_id", "ip", "port", "username")
    missing = [field for field in required if field not in peer_info]
    if missing:
        raise ValueError("Missing peer fields: " + ", ".join(missing))

    request = Request(
        tracker_url.rstrip("/") + "/submit-info/",
        data=json.dumps(peer_info).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError("Could not register peer with Tracker: {}".format(exc)) from exc

    if result.get("status") != "registered":
        raise RuntimeError(result.get("message", "Tracker rejected peer registration"))
    return result


def _register_with_retry(tracker_url, peer_info):
    while True:
        try:
            result = register_with_tracker(tracker_url, peer_info)
            print("[Peer] Tracker registration succeeded: {}".format(result))
            return
        except (RuntimeError, ValueError) as exc:
            print("[Peer] Tracker registration failed: {}. Retrying in 5s.".format(exc))
            time.sleep(5)


def _tracker_peer_state():
    """Return the peer registry owned by the importing Tracker process."""
    # Support both `python -m hybrid_chat.tracker_api` and direct script start.
    for module in (sys.modules.get("__main__"),
                   sys.modules.get("hybrid_chat.tracker_api")):
        peer_list = getattr(module, "peer_list", None)
        peer_list_lock = getattr(module, "peer_list_lock", None)
        if isinstance(peer_list, dict) and peer_list_lock is not None:
            return peer_list, peer_list_lock
    raise RuntimeError("allocate_peer must be called from the Tracker process")


def _allocate_peer_port(peer_list):
    """Choose the lowest free peer port from 9000, reusing gaps in the list."""
    occupied = {
        peer.get("port") for peer in peer_list.values()
        if isinstance(peer, dict) and peer.get("status") == "online"
    }
    occupied.update(info["port"] for info in _allocated_peers.values())

    port = 9000
    while port <= 65535:
        if port not in occupied:
            # Avoid selecting a port already bound by another local service.
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                    probe.bind(("0.0.0.0", port))
                return port
            except OSError:
                pass
        port += 1
    raise RuntimeError("No free peer port is available from port 9000 onward")


def allocate_peer(username):
    """Allocate a peer identity for a logged-in user and start its peer process.

    The Tracker's live peer list determines which ports are occupied. The
    lowest available port at or above 9000 is reused, so gaps are reclaimed.
    The returned record contains peer_id, ip, port, and username.
    """
    if not isinstance(username, str) or not username.strip():
        raise ValueError("username must be a non-empty string")
    username = username.strip()
    peer_list, tracker_peer_list_lock = _tracker_peer_state()
    tracker_url = os.environ.get("HYBRID_CHAT_TRACKER_URL", "http://127.0.0.1:8001")
    interface_name = os.environ.get("HYBRID_CHAT_INTERFACE") or None

    with _allocation_lock:
        # Release reservations whose peer process exited and whose peer has
        # disappeared from the Tracker's online list.
        with tracker_peer_list_lock:
            online_usernames = {
                peer.get("username") for peer in peer_list.values()
                if isinstance(peer, dict) and peer.get("status") == "online"
            }
        for allocated_username in list(_allocated_peers):
            allocated_process = _peer_processes.get(allocated_username)
            if (allocated_username not in online_usernames
                    and allocated_username != username
                    and allocated_process is not None
                    and not allocated_process.is_alive()):
                _allocated_peers.pop(allocated_username, None)
                _peer_processes.pop(allocated_username, None)

        existing = _allocated_peers.get(username)
        if existing is not None:
            process = _peer_processes.get(username)
            if process is not None and process.is_alive():
                return dict(existing)
            # Keep the same identity/port for a restarted peer process.
            peer_info = dict(existing)
        else:
            with tracker_peer_list_lock:
                registered = next((dict(peer) for peer in peer_list.values()
                                   if peer.get("username") == username
                                   and peer.get("status") == "online"), None)
                if registered is not None:
                    return registered

                advertise_ip = get_interface_ip(interface_name)
                if not advertise_ip or advertise_ip.startswith("127."):
                    raise RuntimeError("Could not detect a reachable IPv4 address for this peer")
                peer_info = {
                    "peer_id": "peer_" + uuid.uuid4().hex,
                    "username": username,
                    "ip": advertise_ip,
                    "port": _allocate_peer_port(peer_list),
                }
                _allocated_peers[username] = dict(peer_info)

        process = multiprocessing.Process(
            target=main,
            args=(peer_info, interface_name, tracker_url),
            name="peer-{}".format(username),
            daemon=True,
        )
        process.start()
        _peer_processes[username] = process
        return dict(peer_info)

@app.route("/connect-peer/", methods=["POST"])
def connect_peer(headers, body):
    """Actively connect to {target_user}; inbound raw connections are monitored too.

    Request JSON: {"target_user": "..."}; an optional peer_list may be supplied.
    """
    try:
        data = _parse_json(body)
        peer_list = _request_peer_list(headers, data)
        peer = _validate_peer(data, peer_list)
        if (peer["peer_id"] == local_peer_info.get("peer_id")
                or peer.get("username") == local_peer_info.get("username")):
            raise ValueError("A peer cannot connect to itself")

        _ensure_accept_peer_listener()
        peer["ip"] = peer["ip"].strip()
        peer["port"] = int(peer["port"])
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
        with _peer_connect_lock(connection_key):
            conn_info = connect_raw(
                raw_socket,
                local_ip=local_ip,
                remote_ip=peer["ip"],
                remote_port=peer["port"],
                interface_name=raw_interface,
                timeout=8.0,
                local_port=local_port,
            )
            if conn_info is None or conn_info.state != "ESTABLISHED":
                raise ConnectionError("Raw TCP connection was not established")

            # This directory records known peers only after a successful
            # handshake; connected_peer stores the live transport session.
            with peer_directory_lock:
                peer_directory[connection_key] = dict(peer)
                connected_peer[connection_key] = {
                    "peer": dict(peer),
                    "conn_info": conn_info,
                }
        return {
            "status": "connected",
            "peer_id": peer["peer_id"],
            "target_user": peer["username"],
            "ip": peer["ip"],
            "port": peer["port"],
        }
    except (ValueError, RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
        return {"status": "error", "message": str(exc)}

@app.route("/receive-message/", methods=["POST"])
def receive_message(headers, body):
    """Receive one peer HTTP message and append it to the UI queue."""
    try:
        message = _parse_json(body)
        for field in ("msg_id", "sender", "channel", "content", "timestamp"):
            if field not in message:
                raise ValueError("Missing message field: " + field)
        with message_queue_lock:
            # Avoid enqueuing a retry twice when the sender did not receive ACK.
            if not any(item["msg_id"] == message["msg_id"] for item in message_queue):
                message_queue.append(message)
        return {"status": "received", "msg_id": message["msg_id"]}
    except (ValueError, json.JSONDecodeError) as exc:
        return {"status": "error", "message": str(exc)}

@app.route("/messages/", methods=["GET"])
def get_messages(headers, body):
    """Return a snapshot of messages for the UI; messages remain queued."""
    with message_queue_lock:
        return {"messages": [dict(message) for message in message_queue]}


def _new_message(channel, content):
    if not isinstance(channel, str) or not channel.strip():
        raise ValueError("channel must be a non-empty string")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("content must be a non-empty string")
    now = time.localtime()
    msg_id = "msg_{}_{}".format(time.strftime("%Y%m%d_%H%M%S", now), uuid.uuid4().hex[:8])
    return {
        "msg_id": msg_id,
        "sender": local_peer_info.get("username", local_peer_info.get("peer_id", "unknown")),
        "channel": channel.strip(),
        "content": content,
        "timestamp": time.strftime("%H:%M:%S", now),
    }

@app.route("/send-peer/", methods=["POST"])
def send_peer(headers, body):
    """API 6: send {target_port, content} over raw TCP using the agreed schema."""
    try:
        data = _parse_json(body)
        target_port = data.get("target_port")
        target_ip = data.get("target_ip")
        if isinstance(target_port, bool) or not isinstance(target_port, int):
            raise ValueError("target_port must be an integer")
        if not isinstance(target_ip, str) or not target_ip.strip():
            raise ValueError("target_ip must be a non-empty string")
        with peer_directory_lock:
            peer = peer_directory.get((target_ip, target_port))
        if peer is None:
            raise ValueError("Unknown target_port; call /connect-peer/ first")
        message = _new_message(data.get("channel", "general"), data.get("content"))
        status, response = _raw_http_request(peer, "POST", "/receive-message/", message)
        if status != 200 or response.get("status") != "received":
            return {"status": "error", "target_port": target_port, "response": response}
        return {"status": "sent", "msg_id": message["msg_id"]}
    except (ValueError, RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
        return {"status": "error", "message": str(exc)}

@app.route("/broadcast-peer/", methods=["POST"])
def broadcast_peer(headers, body):
    """API 7: broadcast {channel, content} to connected peers in the channel."""
    try:
        data = _parse_json(body)
        channel = data.get("channel")
        message = _new_message(channel, data.get("content"))
        with peer_directory_lock:
            peers = [dict(peer) for peer in peer_directory.values()]
        receivers_count = 0
        for peer in peers:
            # Do not deliver a channel broadcast to a peer that has not joined
            # the channel locally (membership can be synced from the Tracker).
            joined_channels = peer.get("channels")
            if joined_channels is not None and channel not in joined_channels:
                continue
            try:
                status, response = _raw_http_request(
                    peer, "POST", "/receive-message/", message
                )
                if status == 200 and response.get("status") == "received":
                    receivers_count += 1
            except (RuntimeError, ConnectionError, TimeoutError, OSError, ValueError):
                continue
        return {
            "status": "broadcasted",
            "receivers_count": receivers_count,
        }
    except (ValueError, json.JSONDecodeError) as exc:
        return {"status": "error", "message": str(exc)}





def main(peer_info, interface_name=None, tracker_url="http://127.0.0.1:8001"):
    """Run one allocated peer using its single HTTP/raw listening port.

    This is the worker entry point used by :func:`allocate_peer`; network
    identity and port are allocated internally and are never prompted from
    the user.
    """
    required = ("peer_id", "username", "ip", "port")
    if not isinstance(peer_info, dict) or any(key not in peer_info for key in required):
        raise ValueError("peer_info must include peer_id, username, ip, and port")

    local_peer_info.clear()
    local_peer_info.update({key: peer_info[key] for key in required})
    global raw_interface
    raw_interface = interface_name

    # The one selected port serves both peer HTTP and raw TCP traffic.
    from start_backend import setup_rst_block
    setup_rst_block(local_peer_info["ip"], local_peer_info["port"])
    print("[Peer] Starting {} as {} at {}:{}".format(
        local_peer_info["username"], local_peer_info["peer_id"],
        local_peer_info["ip"], local_peer_info["port"],
    ))
    threading.Thread(
        target=_register_with_retry,
        args=(tracker_url, dict(local_peer_info)),
        daemon=True,
    ).start()

    app.prepare_address("0.0.0.0", local_peer_info["port"])
    _ensure_accept_peer_listener()
    app.run()
