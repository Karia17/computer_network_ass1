import ipaddress
import json
import multiprocessing
import os
import secrets
import socket
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from start_backend import setup_rst_block
import daemon.backend as daemon_backend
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
peer_list = {}               # peer_id -> discovery record and local contact status
_departed_peer_ids = set()
connected_peer_lock = threading.RLock()
peer_discovery_lock = threading.Lock()
_peer_connect_locks = {}    # {connection_key: lock}
_peer_connect_locks_guard = threading.Lock()
message_queue = []
message_queue_lock = threading.Lock()
local_peer_info = {}
raw_interface = None
_tracker_url = None
_allocation_lock = threading.RLock()
_allocated_peers = {}       # username -> peer info reserved by this Tracker process
_peer_processes = {}        # username -> spawned peer process
message_sequence = 0        # monotonically increasing outgoing peer message number
message_sequence_lock = threading.Lock()
DEFAULT_TRACKER_PORT = 8001

def _configured_tracker_url(): #ok
    global _tracker_url
    url = ((_tracker_url or "").strip() or os.environ.get("HYBRID_CHAT_TRACKER_URL", "").strip())
    if not url:
        raise ValueError("[_configured_tracker_url] Tracker URL is not configured. Please set HYBRID_CHAT_TRACKER_URL.")
    if any(ch.isspace() for ch in url):
        raise ValueError("[_configured_tracker_url] Tracker URL contains invalid characters.")
    parsed = urlsplit(url)
    if parsed.scheme != "http":
        raise ValueError("[_configured_tracker_url]Invalid tracker scheme or hostname.")
    try:
        ip = ipaddress.IPv4Address(parsed.hostname)
    except ValueError as exc:
        raise ValueError("[_configured_tracker_url]Invalid tracker IPv4 address.") from exc
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise ValueError("[_configured_tracker_url] Tracker URL must use a valid unicast destination address.")
    if parsed.port != DEFAULT_TRACKER_PORT:
        raise ValueError( f"[_configured_tracker_url] Tracker URL must specify a valid port : {DEFAULT_TRACKER_PORT}")
    _tracker_url = f"http://{ip}:{parsed.port}"
    return _tracker_url


def _parse_json(body): #ok
    if not isinstance(body, (str, bytes, bytearray)):
        raise ValueError("[_parse_json] Request body must be JSON")
    try:
        value = json.loads(body)
    except ValueError as exc:
        raise ValueError(f"[_parse_json] {exc}")
    if not isinstance(value, dict):
        raise ValueError("[_parse_json] JSON body must be a JSON object")
    return value


def _parse_response_head(head):
    status_line, *headers = head.split(b"\r\n")
    try:
        status_code = int(status_line.decode("ascii", errors="replace").split()[1])
    except (IndexError, ValueError):
        return {"status": "error", "message": "[_parse_response_head] Peer returned an invalid HTTP status line\n"}, 502
    for line in headers:
        name, separator, value = line.partition(b":")
        if separator and name.strip().lower() == b"content-length":
            try:
                length = int(value.strip())
            except ValueError:
                return {"status": "error", "message": "[_parse_response_head] Peer returned an invalid Content-Length"}, 502
            if length < 0:
                return {"status": "error", "message": "[_parse_response_head] Peer returned a negative Content-Length"}, 502
            return status_code, length
    return status_code, None

def _get_per_peer_connect_lock(connection_key): #ok
    with _peer_connect_locks_guard:
        return _peer_connect_locks.setdefault(
            connection_key,
            threading.Lock()
        )

def _raw_http_request(peer, method, path, payload=None, timeout=8.0, headers=None): #continue fix
    """Send one HTTP request through the project's StreapRous raw transport."""
    raw_socket = daemon_backend.raw_socket_server
    if raw_socket is None:
        return {"status": "error", "message": "[_raw_http_request] Peer raw server is not running"}, 503
    local_ip = local_peer_info.get("ip")
    if not local_ip:
        return {"status": "error", "message": "[_raw_http_request] This peer has no advertised local peer IP"}, 503
    local_port = local_peer_info.get("port")
    if not isinstance(local_port, int) or not 1 <= local_port <= 65535:
        return {"status": "error", "message": "[_raw_http_request] This peer has no valid peer listening port"}, 503

    body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    header_lines = [
    f"{method} {path} HTTP/1.1",
    f"Host: {peer['ip']}:{peer['port']}",
    f"Content-Length: {len(body)}",
    "Connection: close",
    ]

    if payload is not None:
        header_lines.append(
            "Content-Type: application/json; charset=utf-8"
        )
    
    for name, value in (headers or {}).items():
        if (not isinstance(name, str) or not isinstance(value, str)
                or not name or ":" in name or "\r" in name or "\n" in name
                or "\r" in value or "\n" in value):
            return {"status": "error", "message": "[_raw_http_request] Invalid additional HTTP header"}, 400
        if name.lower() in {"host", "content-type", "content-length", "connection"}:
            return {"status": "error", "message": "[_raw_http_request] Cannot override a reserved HTTP header"}, 400
        header_lines.append(f"{name}: {value}")
    request_bytes = ("\r\n".join(header_lines) + "\r\n\r\n").encode("ascii") + body

    connection_key = (peer["ip"], int(peer["port"]))
    with _get_per_peer_connect_lock(connection_key):
        with connected_peer_lock:
            if peer.get("peer_id") in _departed_peer_ids:
                return {"status": "error", "message": "[_raw_http_request] Target peer has logged out"}, 502
        conn_info = connect_raw(
            raw_socket, local_ip=local_ip, remote_ip=peer["ip"],
            remote_port=peer["port"], interface_name=raw_interface,
            timeout=timeout, local_port=local_port,
        )
        if conn_info is None or conn_info.state != "ESTABLISHED":
            return {"status": "error", "message": "[_raw_http_request] Peer connection is not established"}, 502
        try:
            sent = run_conn_send(raw_socket, conn_info, request_bytes)
            if sent != len(request_bytes):
                return {"status": "error", "message": "[_raw_http_request] Raw transport did not send the complete HTTP request"}, 502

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
                    if isinstance(status_code, dict):
                        return status_code, expected_length
                    del response[:end + 4]
                if expected_length is not None and len(response) >= expected_length:
                    break

            if status_code is None:
                return {"status": "error", "message": "[_raw_http_request] Peer returned an invalid HTTP response\n"}, 502
            if expected_length is not None and len(response) < expected_length:
                return {"status": "error", "message": "[_raw_http_request] Timed out while receiving the peer HTTP response body\n"}, 504
            try:
                decoded = json.loads(response[:expected_length].decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                decoded = {"body": response.decode("utf-8", errors="replace")}
            return decoded, status_code
        finally:
            # The HTTP adapter closes each raw connection after one request.
            close_connection(raw_socket, conn_info)

def _sync_peer_list(records):
    """Apply an authoritative Tracker snapshot and release departed peers' connections."""
    online = {p["peer_id"]: p for p in records}
    with connected_peer_lock:
        departed = [peer_list[key] for key in peer_list.keys() - online.keys()]
        _departed_peer_ids.update(p["peer_id"] for p in departed)
        _departed_peer_ids.difference_update(online)
        for peer in departed:
            del peer_list[peer["peer_id"]]
        for peer_id, record in online.items():
            previous = peer_list.get(peer_id, {})
            updated = dict(record)
            updated["_contact"] = previous.get("_contact", False)
            if updated["_contact"] and "channels" in previous:
                updated.setdefault("channels", previous["channels"])
            peer_list[peer_id] = updated
    for peer in departed:
        endpoint = (peer.get("ip"), peer.get("port"))
        if not isinstance(endpoint[0], str) or type(endpoint[1]) is not int:
            continue
        with _get_per_peer_connect_lock(endpoint), connected_peer_lock:
            if _find_peer_by_endpoint(endpoint, peer_list) is not None:
                continue
            with raw_connections_lock:
                conn = raw_connections.get(endpoint)
            if conn is not None:
                try:
                    close_connection(daemon_backend.raw_socket_server, conn)
                except OSError:
                    pass  # close_connection releases the transport state in its finally block.


def _tracker_endpoint(): #ok
    parsed = urlsplit(_configured_tracker_url())
    return {
        "ip": parsed.hostname,
        "port": parsed.port
    }

def _validate_peer(data): #ok
    target_user = data.get("target_user")
    target_user = target_user.strip() if isinstance(target_user, str) else ""
    if not target_user or not isinstance(target_user, str):
        raise ValueError("[_validate_peer] target_user must be a non-empty string") 
    for peer in peer_list.values():
        if peer.get("username") != target_user:
            continue
        return dict(peer)
    raise ValueError(f"[connect-peer] No peer found for target_user: {target_user}")


def _find_peer_by_endpoint(endpoint, peer_list): #ok
    for peer in peer_list.values():
        peer_endpoint = (peer["ip"], peer["port"])
        if peer_endpoint == endpoint:
            return dict(peer)
    return None

def monitor_accept_peer(): #continue fix
    """Track established sessions; the backend owns the handshake."""
    while True:
        with connected_peer_lock:
            with raw_connections_lock:
                live = {
                    (conn.client_ip, int(conn.client_port)): conn
                    for conn in raw_connections.values() if conn.state == "ESTABLISHED"
                }
            for endpoint in live:
                peer = _find_peer_by_endpoint(endpoint, peer_list)
                if peer is None:
                    continue
                peer_list[peer["peer_id"]]["_contact"] = True
        time.sleep(0.2)


def register_with_tracker(peer_info, timeout=5, discovery_token=None):
    """Register this peer with the Tracker over StreapRous raw TCP."""
    required = ("peer_id", "ip", "port", "username")
    missing = [field for field in required if field not in peer_info]
    if missing:
        return {"status": "error", "message": "[register_with_tracker] Missing peer fields: " + ", ".join(missing)}, 400

    try:
        result, status = _raw_http_request(
            _tracker_endpoint(), "POST", "/submit-info/", peer_info, timeout=timeout,
            headers={"peer_token": discovery_token} if discovery_token else None,
        )
    except TimeoutError as exc:
        return {"status": "error", "message": f"[register_with_tracker] {exc}"}, 504
    except (RuntimeError, OSError, ValueError) as exc:
        return {"status": "error", "message": f"[register_with_tracker] Could not register peer with Tracker: {exc}"}, 502

    if isinstance(result, dict):
        if status == 200 and result.get("status") == "registered":
            if result.get("message"):
                result = {**result, "message": f"[register_with_tracker] {result['message']}"}
            return result
        if result.get("message"):
            return {"status": "error", "message": f"[register_with_tracker] {result['message']}"}, status if 400 <= status < 600 else 502
    return {"status": "error", "message": "[register_with_tracker] Tracker rejected peer registration"}, status if 400 <= status < 600 else 502


def _register_with_retry(peer_info):
    token = secrets.token_urlsafe(32)
    while True:
        try:
            result = register_with_tracker(peer_info, discovery_token=token)
            if isinstance(result, tuple):
                print(f"[_register_with_retry] Tracker registration failed: {result[0]['message']}. Retrying in 5s.")
                time.sleep(5)
                continue
            print(f"[_register_with_retry] Tracker registration succeeded: {result}")
            break
        except (RuntimeError, ValueError) as exc:
            print(f"[_register_with_retry] Tracker registration failed: {exc}. Retrying in 5s.")
            time.sleep(5)


    headers = {"peer_id": peer_info["peer_id"], "peer_token": token}
    while True:
        try:
            records, status = _raw_http_request(
                _tracker_endpoint(), "GET", "/get-list/", headers=headers
            )
            with peer_discovery_lock:
                if status == 200 and isinstance(records, list):
                    _sync_peer_list(records)
                elif status == 401:
                    _sync_peer_list([])
                    return
        except (RuntimeError, ValueError, OSError) as exc:
            print(f"[_register_with_retry] Could not refresh peer list: {exc}")
        time.sleep(2)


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
    return {"status": "error", "message": "[login] No free peer port is available from port 9000 onward"}, 503


def allocate_peer(username):
    """Allocate a peer identity for a logged-in user and start its peer process.
    """
    if not isinstance(username, str) or not username.strip():
        return {"status": "error", "message": "[login] username must be a non-empty string"}, 400
    username = username.strip()
    for name in ("__main__", "hybrid_chat.tracker_api"):
        module = sys.modules.get(name)
        peer_list = getattr(module, "peer_list", None)
        tracker_peer_list_lock = getattr(module, "peer_list_lock", None)
        if isinstance(peer_list, dict) and tracker_peer_list_lock is not None:
            break
    else:
        return {"status": "error", "message": "[login] allocate_peer must be called from the Tracker process"}, 503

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

                port = _allocate_peer_port(peer_list)
                if isinstance(port, tuple):
                    return port
                peer_info = {
                    "peer_id": "peer_" + uuid.uuid4().hex,
                    "username": username,
                    "ip": get_interface_ip(interface_name),
                    "port": port, }

        process = multiprocessing.Process(
            target=main,
            args=(peer_info, interface_name, tracker_url),
            name=f"peer-{username}",
            daemon=True, )
        
        process.start()
        _allocated_peers[username] = peer_info
        _peer_processes[username] = process
        return dict(peer_info)

#call get-list
def _request_peer_list(headers): #ok
    """Get the Tracker peer list from the request or the caller's session."""
    cookies = {
        k: v 
        for k, v in (headers or {}).items() 
        if k.lower() == "cookie"
    }
    with peer_discovery_lock:
        peers, status = _raw_http_request( _tracker_endpoint(), "GET", "/get-list/", headers=cookies)
        if status != 200:
            return status
        if not isinstance(peers, list):
            return 502
        _sync_peer_list(peers)
    return status

@app.route("/connect-peer/", methods=["POST"])
def connect_peer(headers, body):
    """Connect to target_user using the supplied peer list or the Tracker."""
    try:
        raw_socket = daemon_backend.raw_socket_server
        if raw_socket is None:
            return {"status": "error", "message": "[connect-peer] No raw socket created for this peer"}, 503
        
        data = _parse_json(body)
        request_status = _request_peer_list(headers)
        if request_status != 200:
            return {
                "status": "error",
                "message": f"[connect-peer] Failed to retrieve peer list"
            }, request_status
        peer = _validate_peer(data)

        local_ip = local_peer_info.get("ip")
        local_port = local_peer_info.get("port")
        if not local_ip or not isinstance(local_port,int) or not 1 <= local_port <= 65535:
           return {"status": "error", "message": "[connect-peer] This daemon has no valid local peer address"}, 503
        
        #Avoid self-connected
        if (peer["peer_id"] == local_peer_info.get("peer_id") 
            or (peer["ip"] == local_ip and peer["port"] == local_port)):
            return {"status": "error", "message": "[connect-peer] A peer cannot connect to itself"}, 400

        connection_key = (peer["ip"], peer["port"])

        # Access lock dictionary of peers and take per-peer lock
        with _get_per_peer_connect_lock(connection_key):
            with connected_peer_lock:
                if peer["peer_id"] in _departed_peer_ids:
                    return {"status": "error", "message": "[connect-peer] Target peer has logged out"}, 502
            #hand-shake using connect_raw (actively send syn)
            conn_info = connect_raw(
                raw_socket,
                local_ip=local_ip,
                remote_ip=peer["ip"],
                remote_port=peer["port"],
                interface_name=raw_interface,
                timeout=8.0,
                local_port=local_port, )
            if conn_info is None or conn_info.state != "ESTABLISHED":
                return {"status": "error", "message": "[connect-peer] Raw TCP connection with target user can not establish"}, 502
            close_connection(raw_socket, conn_info)
            with connected_peer_lock:
                if peer["peer_id"] not in peer_list:
                    return {"status": "error", "message": "[connect-peer] Target peer has logged out"}, 502
                peer_list[peer["peer_id"]]["_contact"] = True
        return {"status": "connected", "target_peer": peer}
    except ValueError as exc:
        return {"status": "error", "message": f"[connect-peer] {exc}"}, 400
    except TimeoutError as exc:
        return {"status": "error", "message": f"[connect-peer] {exc}"}, 504
    except (RuntimeError, OSError) as exc:
        return {"status": "error", "message": f"[connect-peer] {exc}"}, 502

@app.route("/receive-message/", methods=["POST"])
def receive_message(headers, body):
    """Queue and display a message as soon as it arrives from another peer."""
    try:
        message = _parse_json(body)
        if isinstance(message, tuple):
            return message
        required_fields = (
            "message_id", "sender", "receiver", "channel",
            "type", "content", "timestamp", )
        for field in required_fields:
            if field not in message:
                return {"status": "error", "message": f"[receive-message] Missing message field: {field}"}, 400

        for field in required_fields:
            if field == "type":
                continue  # Checked against the allowed message types below.
            value = message[field]
            if not isinstance(value, str) or not value.strip():
                return {"status": "error", "message": f"[receive-message] {field} must be a non-empty string"}, 400

        message_type = message["type"]
        if message_type not in ("direct", "broadcast"):
            return {"status": "error", "message": "[receive-message] type must be 'direct' or 'broadcast'"}, 400

        receiver = message["receiver"]
        if message_type == "direct":
            if receiver == "all":
                return {"status": "error", "message": "[receive-message] Direct message cannot target 'all'"}, 400
            if receiver != local_peer_info.get("username"):
                return {"status": "error", "message": "[receive-message] Message receiver does not match this peer"}, 400
        elif receiver != "all":
            return {"status": "error", "message": "[receive-message] Broadcast receiver must be 'all'"}, 400

        message_id = message["message_id"]
        ack = {"status": "received", "message_id": message_id}
        with message_queue_lock:
            if any(item["message_id"] == message_id for item in message_queue):
                return ack
            message_queue.append(message)
        print(
            f"[receive-message] Peer {local_peer_info.get('username')!r} From {message['sender']!r} "
            f"in {message['channel']!r}: {message['content']!r}",
            flush=True, )
        return ack
    except ValueError as exc:
        return {"status": "error", "message": f"[receive-message] {exc}"}, 400

@app.route("/messages/", methods=["GET"])
def get_messages(headers, body):
    """Return queued messages only to the owner of this peer."""
    response_headers = {"Cache-Control": "no-store"}
    invalid_session = {"status": "error", "message": "Missing or invalid session cookie"}
    cookies = {key: value for key, value in headers.items() if key.lower() == "cookie"}
    if not any(cookies.values()):
        return invalid_session, 401, response_headers

    try:
        session, status = _raw_http_request(
            _tracker_endpoint(), "GET", "/verify-session/", headers=cookies,
        )
    except (OSError, RuntimeError, ValueError):
        session, status = None, 503

    if status in (400, 401):
        return invalid_session, 401, response_headers
    if (
        status != 200
        or not isinstance(session, dict)
        or not isinstance(session.get("username"), str)
        or not session["username"]
        or not isinstance(session.get("peer_id"), str)
        or not session["peer_id"]
    ):
        return {"status": "error", "message": "Unable to verify session"}, 503, response_headers
    if (
        session["username"] != local_peer_info.get("username")
        or session["peer_id"] != local_peer_info.get("peer_id")
    ):
        return {"status": "error", "message": "Session does not own this peer"}, 403, response_headers

    with message_queue_lock:
        return {"messages": [dict(message) for message in message_queue]}, 200, response_headers


def _new_message(channel, content, receiver, message_type):
    if not isinstance(channel, str) or not channel.strip():
        return {"status": "error", "message": "[_new_message] channel must be a non-empty string"}, 400
    if not isinstance(content, str) or not content.strip():
        return {"status": "error", "message": "[_new_message] content must be a non-empty string"}, 400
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
        if isinstance(data, tuple):
            return data
        target_port = data.get("target_port")
        target_ip = data.get("target_ip")
        if isinstance(target_port, bool) or not isinstance(target_port, int):
            return {"status": "error", "message": "[send-peer] target_port must be an integer"}, 400
        if not isinstance(target_ip, str) or not target_ip.strip():
            return {"status": "error", "message": "[send-peer] target_ip must be a non-empty string"}, 400
        with connected_peer_lock:
            peer = _find_peer_by_endpoint((target_ip, target_port), peer_list)
        if peer is None or not peer.get("_contact"):
            return {
                "status": "error",
                "message": "[send-peer] Unknown target_port; call /connect-peer/ first",
            }, 409
        receiver_peer_id = peer.get("peer_id")
        message = _new_message(
            data.get("channel", "general"), data.get("content"),
            peer.get("username", receiver_peer_id), "direct",
        )
        if isinstance(message, tuple):
            return message
        sender_peer_id = local_peer_info.get("peer_id")
        if not sender_peer_id or not receiver_peer_id:
            return {"status": "error", "message": "[send-peer] Sender and receiver peer IDs are required"}, 500
        message["message_id"] = _next_message_id(sender_peer_id, receiver_peer_id)
    except ValueError as exc:
        return {"status": "error", "message": f"[send-peer] {exc}"}, 400

    try:
        response, status = _raw_http_request(
            peer, "POST", "/receive-message/", message,
        )
    except TimeoutError as exc:
        return {"status": "error", "message": f"[send-peer] {exc}"}, 504
    except (ValueError, RuntimeError, OSError) as exc:
        return {"status": "error", "message": f"[send-peer] {exc}"}, 502

    if isinstance(response, dict) and response.get("status") == "error" and 400 <= status < 600:
        return response, status
    if not _received_ack(status, response):
        return {"status": "error", "message": f"[send-peer] Peer did not acknowledge the message: {response}"}, 502
    return {"status": "sent", "msg_id": message["message_id"]}

@app.route("/broadcast-peer/", methods=["POST"])
def broadcast_peer(headers, body):
    try:
        data = _parse_json(body)
        if isinstance(data, tuple):
            return data
        message = _new_message(data.get("channel"), data.get("content"), "all", "broadcast")
        if isinstance(message, tuple):
            return message
        sender_peer_id = local_peer_info.get("peer_id")
        if not sender_peer_id:
            return {"status": "error", "message": "[broadcast-peer] Sender peer ID is required"}, 500
        message["message_id"] = _next_message_id(sender_peer_id, "all")
        local_endpoint = (
            str(local_peer_info.get("ip", "")).strip(),
            local_peer_info.get("port"),)
        candidates = []
        with connected_peer_lock:
            for record in peer_list.values():
                if not record.get("_contact") or (record.get("ip"), record.get("port")) == local_endpoint:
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
                response, status = _raw_http_request(peer, "POST", "/receive-message/", message)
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
    except ValueError as exc:
        return {"status": "error", "message": f"[broadcast-peer] {exc}"}, 400
    except TimeoutError as exc:
        return {"status": "error", "message": f"[broadcast-peer] {exc}"}, 504
    except (RuntimeError, OSError) as exc:
        return {"status": "error", "message": f"[broadcast-peer] {exc}"}, 502

def main(peer_info, interface_name=None, tracker_url=None):
    """Run an allocated peer on its shared HTTP and raw TCP port."""
    global _tracker_url, raw_interface

    if not isinstance(peer_info, dict):
        return {"status": "error", "message": "[main] peer_info must be a dictionary"}, 400
    text_fields = ("peer_id", "username", "ip")
    missing = [key for key in (*text_fields, "port") if key not in peer_info]
    if missing:
        return {"status": "error", "message": "[main] Missing peer fields: " + ", ".join(missing)}, 400

    validated_peer_info = {}
    for field in text_fields:
        value = peer_info[field]
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            return {"status": "error", "message": f"[main] {field} must be a non-empty string"}, 400
        validated_peer_info[field] = value

    try:
        ipaddress.IPv4Address(validated_peer_info["ip"])
    except ValueError:
        return {"status": "error", "message": "[main] ip must be a valid IPv4 address"}, 400

    port = peer_info["port"]
    if isinstance(port, bool) or not isinstance(port, int):
        return {"status": "error", "message": "[main] port must be an integer"}, 400
    if not 1 <= port <= 65535:
        return {"status": "error", "message": "[main] port must be between 1 and 65535"}, 400
    validated_peer_info["port"] = port

    local_peer_info.clear()
    local_peer_info.update(validated_peer_info)
    _tracker_url = tracker_url or _configured_tracker_url()
    raw_interface = interface_name

    setup_rst_block(validated_peer_info["ip"], port)
    print("[main] Starting {username} as {peer_id} at {ip}:{port}".format(**validated_peer_info)) 
    port = peer_info["port"]
    if isinstance(port, bool) or not isinstance(port, int):
        return {"status": "error", "message": "[main] port must be an integer"}, 400
    if not 1 <= port <= 65535:
        return {"status": "error", "message": "[main] port must be between 1 and 65535"}, 400
    validated_peer_info["port"] = port

    local_peer_info.clear()
    local_peer_info.update(validated_peer_info)
    _tracker_url = _tracker_url or _configured_tracker_url()
    raw_interface = interface_name

    setup_rst_block(validated_peer_info["ip"], port)
    print("[main] Starting {username} as {peer_id} at {ip}:{port}".format(**validated_peer_info))
    threading.Thread(
        target=_register_with_retry, args=(validated_peer_info), daemon=True,
    ).start()

    app.prepare_address("0.0.0.0", port)
    threading.Thread(
        target=monitor_accept_peer,
        name="peer-connection-monitor",
        daemon=True,
    ).start()
    app.run()
