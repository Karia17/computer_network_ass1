import ipaddress, json, os, secrets, socket, sys, threading, time, uuid

from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from start_backend import setup_rst_block
import daemon.backend as daemon_backend
from daemon.streaprous import StreapRous
from streaprous_socket.streaprous_raw_connection import (
    close_connection, connect_raw, 
    connections as raw_connections,
    connections_lock as raw_connections_lock, 
    run_conn_recv, run_conn_send, get_interface_ip,)

app = StreapRous()
peer_list = {}               # peer_id -> discovery record and local contact status
_departed_peer_ids = set()
connected_peer_lock = threading.RLock()
peer_discovery_lock = threading.Lock()
_peer_connect_locks = {}    # {connection_key: lock}
_peer_connect_locks_guard = threading.Lock()
message_queue = deque(maxlen=1000)
message_queue_lock = threading.Lock()
local_peer_info = {}
raw_interface = None
_tracker_url = None
received_message_ids = set()  
_allocation_lock = threading.RLock()
_allocated_peers = {}       # username -> peer info reserved by this Tracker process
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

def _parse_response_head(head): #ok
    status_line, *headers = head.split(b"\r\n")
    try:
        status_code = int(status_line.decode("ascii", errors="replace").split()[1])
    except (IndexError, ValueError):
        raise ValueError(f"[_parse_response_head] Peer returned an invalid HTTP status line")
    for line in headers:
        name, separator, value = line.partition(b":")
        if separator and name.strip().lower() == b"content-length":
            try:
                length = int(value.strip())
            except ValueError:
                raise ValueError(f"[_parse_response_head] Peer returned an invalid Content-Length")
            if length < 0:
                raise ValueError(f"[_parse_response_head] Peer returned a negative Content-Length")
            return status_code, length
    return status_code, None

def _get_per_peer_connect_lock(connection_key): #ok
    with _peer_connect_locks_guard:
        return _peer_connect_locks.setdefault(connection_key, threading.Lock())

def _raw_http_request(peer, method, path, payload=None, timeout=8.0, headers=None): #ok
    """Send one HTTP request through StreapRous raw transport."""
    raw_socket = daemon_backend.raw_socket_server
    if raw_socket is None:
        return {"status": "error", "message": "[_raw_http_request] Peer raw server is not running"}, 503
    local_ip = local_peer_info.get("ip")
    if not local_ip:
        return {"status": "error", "message": "[_raw_http_request] This peer has no advertised local peer IP"}, 503
    local_port = local_peer_info.get("port")
    if not isinstance(local_port, int) or not 1 <= local_port <= 65535:
        return {"status": "error",
            "message": "[_raw_http_request] This peer has no valid peer listening port"}, 503

    # Build HTTP body
    body = (b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    # Build HTTP headers
    header_lines = [f"{method} {path} HTTP/1.1", f"Host: {peer['ip']}:{peer['port']}",
                    f"Content-Length: {len(body)}", "Connection: close",]
    if payload is not None:
        header_lines.append("Content-Type: application/json; charset=utf-8")

    for name, value in (headers or {}).items():
        if name.lower() in {"host", "content-type", "content-length", "connection"}:
            return {"status": "error",
                "message": "[_raw_http_request] Cannot override a reserved HTTP header"}, 400
        header_lines.append(f"{name}: {value}")
    request_bytes = ("\r\n".join(header_lines) + "\r\n\r\n").encode("ascii") + body
    connection_key = (peer["ip"], int(peer["port"]))

    # Serialize outgoing requests to the same endpoint
    with _get_per_peer_connect_lock(connection_key):
        with connected_peer_lock:
            if peer.get("peer_id") in _departed_peer_ids:
                return {"status": "error", "message": "[_raw_http_request] Target peer has logged out"}, 502

        # Establish raw TCP connection
        conn_info = connect_raw(raw_socket, local_ip=local_ip, remote_ip=peer["ip"], remote_port=peer["port"],
                                interface_name=raw_interface, timeout=timeout, local_port=local_port+10000,)

        try:
            # Send complete HTTP request
            sent = run_conn_send(raw_socket, conn_info, request_bytes)
            if sent != len(request_bytes):
                return {"status": "error",
                    "message": "[_raw_http_request] Incomplete HTTP request transmission"}, 502

            # Receive HTTP response as a byte stream
            response = bytearray()
            status_code = None
            expected_length = None
            deadline = time.monotonic() + timeout

            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("[_raw_http_request] Timed out receiving HTTP response")
                chunk = run_conn_recv(raw_socket, conn_info, timeout=remaining)
                if not chunk:
                    break
                response.extend(chunk)

                # Parse HTTP response headers once
                if status_code is None:
                    end = response.find(b"\r\n\r\n")
                    if end < 0:
                        continue

                    try:
                        status_code, expected_length = (_parse_response_head(response[:end]))
                    except ValueError as exc:
                        return {"status": "error", "message": str(exc)}, 502
                    if expected_length is None:
                        return {"status": "error", "message": "[_raw_http_request] Missing Content-Length"}, 502
                    del response[:end + 4]

                # Stop when the complete body has arrived
                if len(response) >= expected_length:
                    break
            if status_code is None:
                return {"status": "error", "message": "[_raw_http_request] Invalid HTTP response"}, 502
            if len(response) < expected_length:
                return {"status": "error", "message": "[_raw_http_request] Incomplete HTTP response body"}, 502

            # Decode only the declared HTTP body
            response_body = response[:expected_length]

            try:
                decoded = json.loads(response_body.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                decoded = {"body": response_body.decode("utf-8", errors="replace")}
            return decoded, status_code

        finally:
            # Always release the raw connection
            try:
                close_connection(raw_socket, conn_info)
            except OSError as exc:
                print(f"[_raw_http_request] " f"Failed to close connection: {exc}")

def _sync_peer_list(records): #ok
    """Apply an authoritative Tracker snapshot
    and release departed peers' connections."""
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
            peer_list[peer_id] = updated

    for peer in departed:
        endpoint = (peer.get("ip"), peer.get("port"))
        if (not isinstance(endpoint[0], str) or type(endpoint[1]) is not int):
            continue

        # Do not block discovery on an active transaction.
        lock = _get_per_peer_connect_lock(endpoint)
        if not lock.acquire(blocking=False):
            continue

        try:
            with connected_peer_lock:
                if _find_peer_by_endpoint(endpoint, peer_list) is not None:
                    continue

            with raw_connections_lock:
                conn = raw_connections.get(endpoint)
            if conn is not None:
                try:
                    close_connection(daemon_backend.raw_socket_server, conn)
                except OSError:
                    pass

        finally:
            lock.release()

def _tracker_endpoint(): #ok
    parsed = urlsplit(_configured_tracker_url())
    return {"ip": parsed.hostname, "port": parsed.port}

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

def monitor_accept_peer():
    """Track established sessions; the backend owns the handshake."""
    while True:
        with raw_connections_lock:
            live = {(conn.client_ip, int(conn.client_port))
                for conn in raw_connections.values() if conn.state == "ESTABLISHED"}

        with connected_peer_lock:
            for endpoint in live:
                peer = _find_peer_by_endpoint(endpoint, peer_list)
                if peer is None:
                    ip, port = endpoint
                    peer = _find_peer_by_endpoint((ip, port - 10000), peer_list)
                if peer is None:
                    continue
                peer_list[peer["peer_id"]]["_contact"] = True
        time.sleep(0.2)

def register_with_tracker(peer_info, timeout=5, discovery_token=None):
    """Register this peer with the Tracker over StreapRous raw TCP."""
    required = ("peer_id", "ip", "port", "username")
    missing = [field for field in required if field not in peer_info]
    if missing:
        raise ValueError("[register_with_tracker] Missing peer fields: " + ", ".join(missing))
    try:
        result, status = _raw_http_request(_tracker_endpoint(), "POST", "/submit-info/", peer_info, timeout=timeout,
            headers={"peer_token": discovery_token} if discovery_token else None,)
    except TimeoutError as exc:
        raise TimeoutError(f"[register_with_tracker] {exc}") from exc
    except (RuntimeError, OSError, ValueError) as exc:
        raise RuntimeError(f"[register_with_tracker] Could not register peer with Tracker: {exc}") from exc
    if isinstance(result, dict):
        if status == 200 and result.get("status") == "registered":
            if result.get("message"):
                result = {**result, "message": f"[register_with_tracker] {result['message']}"}
            return result
        if result.get("message"):
            error = f"[register_with_tracker] {result['message']}"
            if status in (400, 401, 403, 409, 410):
                raise ValueError(error)
            raise RuntimeError(error)
    raise RuntimeError("[register_with_tracker] Tracker rejected peer registration")

def _register_with_retry(peer_info, token): #ok
    while True:
        try:
            result = register_with_tracker(peer_info, discovery_token=token)
            print(f"[_register_with_retry] " f"Tracker registration succeeded: {result}")
            break
        except ValueError as exc:
            print(f"[_register_with_retry] Registration rejected: {exc}")
            return
        except (RuntimeError, OSError) as exc:
            print(f"[_register_with_retry] " f"Tracker registration failed: " f"{exc}. Retrying in 5s.")
            time.sleep(5)
    headers = {"peer_id": peer_info["peer_id"], "peer_token": token}

    while True:
        try:
            with peer_discovery_lock:
                records, status = _raw_http_request(_tracker_endpoint(), "GET", "/get-list/", headers=headers)
                if status == 200 and isinstance(records, list):
                    _sync_peer_list(records)
                elif status == 401:
                    _sync_peer_list([])
                    return
        except (RuntimeError, ValueError, OSError, KeyError, TypeError) as exc:
            print(f"[_register_with_retry] " f"Could not refresh peer list: {exc}")
        time.sleep(1)

#call get-list
def _request_peer_list(headers): #ok
    """Get the Tracker peer list from the request or the caller's session."""
    cookies = {k: v for k, v in (headers or {}).items() if k.lower() == "cookie"}
    with peer_discovery_lock:
        peers, status = _raw_http_request( _tracker_endpoint(), "GET", "/get-list/", headers=cookies)
        if status != 200:
            return status
        if not isinstance(peers, list):
            return 502
        _sync_peer_list(peers)
    return status

@app.route("/connect-peer/", methods=["POST"])
def connect_peer(headers, body): #ok
    """Connect to target_user using the supplied peer list or the Tracker."""
    try:
        raw_socket = daemon_backend.raw_socket_server
        if raw_socket is None:
            return {"status": "error", "message": "[connect-peer] No raw socket created for this peer"}, 503
        data = _parse_json(body)
        request_status = _request_peer_list(headers)
        if request_status != 200:
            return {"status": "error", "message": f"[connect-peer] Failed to retrieve peer list"}, request_status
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
            conn_info = connect_raw(raw_socket, local_ip=local_ip, remote_ip=peer["ip"], remote_port=peer["port"],
                interface_name=raw_interface, timeout=8.0, local_port=local_port+10000, )
            if conn_info is None or conn_info.state != "ESTABLISHED":
                return {"status": "error", "message": "[connect-peer] Raw TCP connection with target user can not establish"}, 502
            time.sleep(0.5)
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

        required_fields = (
            "message_id", "sender", "receiver",
            "channel", "type", "content", "timestamp",
        )

        # 1. Validate required fields
        for field in required_fields:
            if field not in message:
                return {"status": "error",
                    "message": f"[receive-message] Missing message field: {field}"}, 400

        # 2. Validate field values
        for field in required_fields:
            if field in ("type", "channel"):
                continue

            value = message[field]

            if not isinstance(value, str) or not value.strip():
                return {"status": "error",
                    "message": f"[receive-message] {field} must be a non-empty string"}, 400

        # 3. Validate message type
        message_type = message["type"]

        if message_type not in ("direct", "broadcast", "channel"):
            return {"status": "error",
                "message": "[receive-message] Invalid message type"}, 400

        # 4. Validate receiver and channel
        receiver = message["receiver"]
        channel = message["channel"]

        if message_type == "direct":

            if receiver != local_peer_info.get("username"):
                return {"status": "error",
                    "message": "[receive-message] Message receiver must match this peer"}, 400

            if channel is not None:
                return {"status": "error",
                    "message": "[receive-message] Direct message must have a null channel"}, 400

        elif message_type == "broadcast":

            if receiver != "all":
                return {"status": "error",
                    "message": "[receive-message] Broadcast receiver must be 'all'"}, 400

            if channel is not None:
                return {"status": "error",
                    "message": "[receive-message] Broadcast message must have a null channel"}, 400

        else:

            if receiver != "all":
                return {"status": "error",
                    "message": "[receive-message] Channel message receiver must be 'all'"}, 400

            if not isinstance(channel, str) or not channel.strip():
                return {"status": "error",
                    "message": "[receive-message] Channel must be a non-empty string"}, 400

            channel = channel.strip()
            message["channel"] = channel

            # Check local channel membership
            with connected_peer_lock:

                local_peer = peer_list.get(
                    local_peer_info.get("peer_id"), {}
                )

                if channel not in local_peer.get("channels", []):
                    return {"status": "error",
                        "message": "[receive-message] This peer is not a member of the channel"}, 403

        # 5. Prepare acknowledgment
        message_id = message["message_id"]

        ack = {
            "status": "received",
            "message_id": message_id,
        }

        # 6. Check duplicate and store message
        with message_queue_lock:

            if message_id in received_message_ids:
                return ack

            message_queue.append(message)
            received_message_ids.add(message_id)

        # 7. Display received message
        if message_type == "direct":
            print(
                f"[receive-message] Peer {local_peer_info.get('username')!r} "
                f"Direct message from {message['sender']!r}: "
                f"{message['content']!r}",
                flush=True,
            )

        elif message_type == "broadcast":
            print(
                f"[receive-message] Peer {local_peer_info.get('username')!r} "
                f"Broadcast message from {message['sender']!r}: "
                f"{message['content']!r}",
                flush=True,
            )

        else:
            print(
                f"[receive-message] Peer {local_peer_info.get('username')!r} "
                f"Channel {message['channel']!r} "
                f"message from {message['sender']!r}: "
                f"{message['content']!r}",
                flush=True,
            )

        # 8. Return acknowledgment
        return ack

    except ValueError as exc:
        return {"status": "error",
            "message": f"[receive-message] {exc}"}, 400

@app.route("/messages/", methods=["GET"])
def get_messages(headers, body):
    """Return queued messages only to the owner of this peer."""
    response_headers = {"Cache-Control": "no-store"}
    invalid_session = {"status": "error", "message": "Missing or invalid session cookie"}
    cookies = {key: value for key, value in headers.items() if key.lower() == "cookie"}
    if not any(cookies.values()):
        return invalid_session, 401, response_headers
    try:
        session, status = _raw_http_request(_tracker_endpoint(), "GET", "/verify-session/", headers=cookies,)
    except (OSError, RuntimeError, ValueError):
        session, status = None, 503
    if status in (400, 401):
        return invalid_session, 401, response_headers
    if (status != 200 or not isinstance(session, dict) or not isinstance(session.get("username"), str)
        or not session["username"] or not isinstance(session.get("peer_id"), str) or not session["peer_id"]):
        return {"status": "error", "message": "Unable to verify session"}, 503, response_headers
    if (session["username"] != local_peer_info.get("username") or session["peer_id"] != local_peer_info.get("peer_id")):
        return {"status": "error", "message": "Session does not own this peer"}, 403, response_headers
    with message_queue_lock:
        return {"messages": [dict(message) for message in message_queue]}, 200, response_headers

def _verify_peer_owner(headers):
    cookies = {k: v for k, v in headers.items() if k.lower() == "cookie"}
    if not any(cookies.values()):
        return 401

    try:
        session, status = _raw_http_request(_tracker_endpoint(), "GET", "/verify-session/", headers=cookies,)
    except (OSError, RuntimeError, ValueError):
        return 503
    if status in (400, 401):
        return 401
    if status != 200 or not isinstance(session, dict) or not all(isinstance(session.get(k), str) and session[k] for k in ("username", "peer_id")):
        return 503
    if any(session[k] != local_peer_info.get(k) for k in ("username", "peer_id")):
        return 403
    return 200


@app.route("/send-peer/", methods=["POST"])
def send_peer(headers, body):
    """Send a direct message to a known peer at (target_ip, target_port)."""
    status = _verify_peer_owner(headers)
    if status != 200:
        return {"status": "error", "message": "Unauthorized peer"}, status

    try:
        data = _parse_json(body)
        target_port = data.get("target_port")
        target_ip = data.get("target_ip")

        if isinstance(target_port, bool) or not isinstance(target_port, int):
            return {"status": "error", "message": "[send-peer] target_port must be an integer"}, 400

        if not isinstance(target_ip, str) or not target_ip.strip():
            return {"status": "error", "message": "[send-peer] target_ip must be a non-empty string"}, 400

        request_status = _request_peer_list(headers)
        if request_status != 200:
            return {"status": "error", "message": "[send-peer] Failed to retrieve peer list"}, request_status

        with connected_peer_lock:
            peer = _find_peer_by_endpoint((target_ip, target_port), peer_list)

        if peer is None or not peer.get("_contact"):
            return {"status": "error", "message": "[send-peer] Unknown target_port; call /connect-peer/ first"}, 409

        receiver_peer_id = peer.get("peer_id")

        # CHANGED: Direct messages do not require a channel
        content = data.get("content")

        if not isinstance(content, str) or not content.strip():
            return {"status": "error", "message": "[send-peer] content must be a non-empty string"}, 400

        # CHANGED: No channel membership validation
        message = {
            "sender": local_peer_info.get("username"),
            "receiver": peer.get("username", receiver_peer_id),
            "channel": None,
            "type": "direct",
            "content": content,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }

        sender_peer_id = local_peer_info.get("peer_id")

        if not sender_peer_id or not receiver_peer_id:
            return {"status": "error", "message": "[send-peer] Sender and receiver peer IDs are required"}, 500

        message["message_id"] = f"msg_{uuid.uuid4().hex}"

    except ValueError as exc:
        return {"status": "error", "message": f"[send-peer] {exc}"}, 400

    try:
        response, status = _raw_http_request(
            peer, "POST", "/receive-message/", message,
        )

    except TimeoutError as exc:
        return {"status": "error", "message": f"[send-peer] {exc}"}, 504

    except (RuntimeError, OSError) as exc:
        return {"status": "error", "message": f"[send-peer] {exc}"}, 502

    if not isinstance(response, dict):
        return {"status": "error", "message": "[send-peer] Invalid peer response"}, 502

    if response.get("status") == "error" and 400 <= status < 600:
        return response, status

    if not (
        status == 200
        and response.get("status") == "received"
        and response.get("message_id") == message["message_id"]
    ):
        return {"status": "error", "message": f"[send-peer] Peer did not acknowledge the message: {response}"}, 502

    with message_queue_lock:
        message_queue.append(message)
        received_message_ids.add(message["message_id"])

    return {"status": "sent", "msg_id": message["message_id"]}



@app.route("/broadcast-channel/", methods=["POST"])
def broadcast_channel(headers, body):
    """Broadcast a message to all connected peers in a specific channel."""

    status = _verify_peer_owner(headers)
    if status != 200:
        return {"status": "error", "message": "Unauthorized peer"}, status

    try:
        data = _parse_json(body)
        channel = data.get("channel")
        content = data.get("content")

        # 1. Validate input
        if not isinstance(channel, str) or not channel.strip():
            return {"status": "error",
                "message": "[broadcast-channel] channel must be a non-empty string"}, 400

        if not isinstance(content, str) or not content.strip():
            return {"status": "error",
                "message": "[broadcast-channel] content must be a non-empty string"}, 400

        channel = channel.strip()

        # 2. Build message
        message = {
            "sender": local_peer_info.get("username"),
            "receiver": "all",
            "channel": channel,
            "type": "channel",
            "content": content,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }

        sender_peer_id = local_peer_info.get("peer_id")

        if not sender_peer_id:
            return {"status": "error",
                "message": "[broadcast-channel] Sender peer ID is required"}, 500

        message["message_id"] = f"msg_{uuid.uuid4().hex}"

        # 3. Refresh peer list before broadcast
        request_status = _request_peer_list(headers)

        if request_status != 200:
            return {"status": "error",
                "message": "[broadcast-channel] Failed to retrieve peer list"}, request_status

        local_endpoint = (
            str(local_peer_info.get("ip", "")).strip(),
            local_peer_info.get("port"),
        )

        candidates = []

        with connected_peer_lock:

            # Check sender channel membership
            sender_peer = peer_list.get(sender_peer_id, {})

            if channel not in sender_peer.get("channels", []):
                return {"status": "error",
                    "message": "[broadcast-channel] Sender is not a member of this channel"}, 403

            # Select connected peers in the same channel
            for record in peer_list.values():

                # Skip unconnected peers and sender
                if (
                    not record.get("_contact")
                    or (record.get("ip"), record.get("port")) == local_endpoint
                ):
                    continue

                # Check receiver channel membership
                if channel not in record.get("channels", []):
                    continue

                peer = dict(record)

                # Validate peer IP
                if not isinstance(peer.get("ip"), str) or not peer["ip"].strip():
                    continue

                # Validate peer port
                try:
                    port = int(peer["port"])
                except (KeyError, TypeError, ValueError):
                    continue

                if not 1 <= port <= 65535:
                    continue

                peer["ip"] = peer["ip"].strip()
                peer["port"] = port

                # Do not send the message to itself
                if (
                    peer.get("peer_id") == sender_peer_id
                    or peer.get("username") == local_peer_info.get("username")
                ):
                    continue

                candidates.append(peer)

        # 4. Check whether any eligible peers exist
        target_count = len(candidates)

        if target_count == 0:
            return {
                "status": "error",
                "message": "[broadcast-channel] No eligible peers in this channel",
                "receivers_count": 0,
                "target_count": 0,
                "failed_count": 0,
            }, 409

        # 5. Deliver message to one peer
        def deliver(peer):
            try:
                response, status = _raw_http_request(
                    peer, "POST", "/receive-message/", message
                )
            except (RuntimeError, OSError, ValueError):
                return False

            return (
                status == 200
                and isinstance(response, dict)
                and response.get("status") == "received"
                and response.get("message_id") == message["message_id"]
            )

        # 6. Broadcast concurrently
        with ThreadPoolExecutor(
            max_workers=min(16, target_count)
        ) as executor:
            receivers_count = sum(executor.map(deliver, candidates))

        failed_count = target_count - receivers_count

        # 7. No successful acknowledgment
        if receivers_count == 0:
            return {
                "status": "error",
                "message": "[broadcast-channel] No peer acknowledged the message",
                "receivers_count": 0,
                "target_count": target_count,
                "failed_count": failed_count,
            }, 502

        with message_queue_lock:
            message_queue.append(message)
            received_message_ids.add(message["message_id"])

        # 8. Partial or complete success
        return {
            "status": "broadcasted",
            "channel": channel,
            "receivers_count": receivers_count,
            "target_count": target_count,
            "failed_count": failed_count,
            "partial": receivers_count < target_count,
        }, 200

    except ValueError as exc:
        return {"status": "error",
            "message": f"[broadcast-channel] {exc}"}, 400

    except (RuntimeError, OSError) as exc:
        return {"status": "error",
            "message": f"[broadcast-channel] {exc}"}, 502

@app.route("/broadcast-peer/", methods=["POST"])
def broadcast_peer(headers, body):
    """Broadcast a message to all connected peers."""

    status = _verify_peer_owner(headers)
    if status != 200:
        return {"status": "error", "message": "Unauthorized peer"}, status

    try:
        data = _parse_json(body)
        content = data.get("content")

        # 1. Validate input
        if not isinstance(content, str) or not content.strip():
            return {"status": "error", "message": "[broadcast-peer] content must be a non-empty string"}, 400

        # 2. Build message
        message = {
            "sender": local_peer_info.get("username"),
            "receiver": "all",
            "channel": None,
            "type": "broadcast",
            "content": content,
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }

        sender_peer_id = local_peer_info.get("peer_id")
        if not sender_peer_id:
            return {"status": "error", "message": "[broadcast-peer] Sender peer ID is required"}, 500

        message["message_id"] = f"msg_{uuid.uuid4().hex}"

        # 3. Refresh peer list before broadcast
        request_status = _request_peer_list(headers)
        if request_status != 200:
            return {"status": "error", "message": "[broadcast-peer] Failed to retrieve peer list"}, request_status

        local_endpoint = (
            str(local_peer_info.get("ip", "")).strip(),
            local_peer_info.get("port"),
        )

        candidates = []

        with connected_peer_lock:

            # Select all connected peers regardless of channel
            for record in peer_list.values():

                if (
                    not record.get("_contact")
                    or (record.get("ip"), record.get("port")) == local_endpoint
                ):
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

                if (
                    peer.get("peer_id") == sender_peer_id
                    or peer.get("username") == local_peer_info.get("username")
                ):
                    continue

                candidates.append(peer)

        # 4. Check whether any eligible peers exist
        target_count = len(candidates)

        if target_count == 0:
            return {
                "status": "error",
                "message": "[broadcast-peer] No eligible peers to receive the message",
                "receivers_count": 0,
                "target_count": 0,
                "failed_count": 0,
            }, 409

        # 5. Deliver message to one peer
        def deliver(peer):
            try:
                response, status = _raw_http_request(
                    peer, "POST", "/receive-message/", message
                )
            except (RuntimeError, OSError, ValueError):
                return False

            return (
                status == 200
                and isinstance(response, dict)
                and response.get("status") == "received"
                and response.get("message_id") == message["message_id"]
            )

        # 6. Broadcast concurrently
        with ThreadPoolExecutor(
            max_workers=min(16, target_count)
        ) as executor:
            receivers_count = sum(executor.map(deliver, candidates))

        failed_count = target_count - receivers_count

        # 7. No successful acknowledgment
        if receivers_count == 0:
            return {
                "status": "error",
                "message": "[broadcast-peer] No peer acknowledged the message",
                "receivers_count": 0,
                "target_count": target_count,
                "failed_count": failed_count,
            }, 502

        with message_queue_lock:
            message_queue.append(message)
            received_message_ids.add(message["message_id"])

        # 8. Partial or complete success
        return {
            "status": "broadcasted",
            "receivers_count": receivers_count,
            "target_count": target_count,
            "failed_count": failed_count,
            "partial": receivers_count < target_count,
        }, 200

    except ValueError as exc:
        return {"status": "error", "message": f"[broadcast-peer] {exc}"}, 400

    except (RuntimeError, OSError) as exc:
        return {"status": "error", "message": f"[broadcast-peer] {exc}"}, 502

def allocate_peer(username, ip, port=9000): #ok
    """Allocate a peer identity without starting a peer process."""

    # 1. Validate username
    if not isinstance(username, str) or not username.strip():
        raise ValueError("[allocate_peer] username must be a non-empty string")
    username = username.strip()

    # 2. Validate IPv4 address
    if not isinstance(ip, str) or not ip.strip():
        raise ValueError("[allocate_peer] IP must be a non-empty string")
    try:
        address = ipaddress.IPv4Address(ip.strip())
    except ValueError as exc:
        raise ValueError("[allocate_peer] Invalid IPv4 address") from exc
    if (address.is_unspecified or address.is_loopback or address.is_multicast or address.is_reserved):
        raise ValueError("[allocate_peer] Invalid peer IP")
    ip = str(address)

    # 3. Validate port
    if type(port) is not int or not 9000 <= port <= 9999:
        raise ValueError("[allocate_peer] Invalid peer port")

    # 4. Find the Tracker module
    for name in ("__main__", "hybrid_chat.tracker_api"):
        module = sys.modules.get(name)
        peer_list = getattr(module, "peer_list", None)
        tracker_peer_list_lock = getattr(module, "peer_list_lock", None)
        if (isinstance(peer_list, dict) and tracker_peer_list_lock is not None
            and getattr(module, "session_lock", None) is not None and isinstance(
                getattr(module, "discovery_tokens", None), dict) and callable(getattr(module, "remove_peer", None))):
            break
    else:
        raise RuntimeError("[allocate_peer] allocate_peer must be called " "from the Tracker process")

    # 5. Allocate peer identity
    with module.session_lock, _allocation_lock, tracker_peer_list_lock:
        old_peer = _allocated_peers.get(username)
        old_peer_id = (old_peer["peer_id"] if old_peer is not None else None)
        # Check other allocated endpoints
        for owner, info in _allocated_peers.items():
            if owner == username:
                continue
            if info["ip"] == ip and info["port"] == port:
                raise ValueError("[allocate_peer] Peer endpoint is already allocated")
        # Check other registered endpoints
        for peer_id, info in peer_list.items():
            if peer_id == old_peer_id:
                continue
            if info["ip"] == ip and info["port"] == port:
                raise ValueError("[allocate_peer] Peer endpoint is already registered")
        # Generate new peer identity
        peer_info = {"peer_id": "peer_" + uuid.uuid4().hex, "username": username, "ip": ip, "port": port,}
        # Generate discovery token
        token = secrets.token_urlsafe(32)
        # Remove previous peer only after validation succeeds
        if old_peer is not None:
            module.remove_peer(username, old_peer_id)
        # Save new allocation
        _allocated_peers[username] = peer_info
        # Save discovery token
        module.discovery_tokens[peer_info["peer_id"]] = token
        return dict(peer_info), token

def main(peer_info, interface_name=None, tracker_url=None, token=None): #ok
    """Run an allocated peer on its shared HTTP and raw TCP port."""
    global _tracker_url, raw_interface
    import re
    from start_backend import detect_interface

    # 1. Validate discovery token
    if (not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None):
        raise ValueError("[main] Invalid discovery token")

    # 2. Validate peer information
    if not isinstance(peer_info, dict):
        raise ValueError("[main] peer_info must be a dictionary")
    required = ("peer_id", "username", "ip", "port")
    missing = [key for key in required if key not in peer_info]
    if missing:
        raise ValueError(f"[main] Missing required peer fields: " f"{', '.join(missing)}")
    validated_peer_info = {}
    for field in ("peer_id", "username", "ip"):
        value = peer_info[field]
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"[main] {field} must be a non-empty string")
        validated_peer_info[field] = value.strip()

    # 3. Validate IPv4 address
    try:
        ip = ipaddress.IPv4Address(validated_peer_info["ip"])
    except ValueError as exc:
        raise ValueError("[main] ip must be a valid IPv4 address") from exc
    if (ip.is_unspecified or ip.is_multicast or ip.is_reserved or ip.is_loopback):
        raise ValueError("[main] ip must be a valid unicast address")
    validated_peer_info["ip"] = str(ip)

    # 4. Validate port
    port = peer_info["port"]
    if type(port) is not int or not 9000 <= port <= 9999:
        raise ValueError("[main] Invalid peer port")
    validated_peer_info["port"] = port

    # 5. Validate network interface
    if interface_name is None:
        interface_name = detect_interface(str(ip))
    elif (not isinstance(interface_name, str) or not interface_name.strip()):
        raise ValueError("[main] Invalid network interface")
    interface_name = interface_name.strip()
    # Check whether the interface exists
    try:
        socket.if_nametoindex(interface_name)
    except OSError as exc:
        raise ValueError(f"[main] Interface {interface_name} does not exist") from exc
    # Check local IP
    actual_ip = get_interface_ip(interface_name)
    if actual_ip != str(ip):
        raise ValueError(f"[main] Allocated IP {ip} does not match " f"local interface IP {actual_ip}")

    # 6. Validate Tracker URL
    if tracker_url is not None and not isinstance(tracker_url, str):
        raise ValueError("[main] tracker_url must be a string")
    previous_tracker_url = _tracker_url

    try:
        _tracker_url = tracker_url
        _configured_tracker_url()
    except ValueError:
        _tracker_url = previous_tracker_url
        raise

    # 7. Configure RST blocking
    setup_rst_block(str(ip), port)
    setup_rst_block(str(ip), port + 10000)

    # 8. Initialize local peer state
    local_peer_info.clear()
    local_peer_info.update(validated_peer_info)
    raw_interface = interface_name
    print("[main] Starting {username} as {peer_id} " "at {ip}:{port}".format(**validated_peer_info))

    # 9. Backend readiness callback
    def on_ready(server, local_ip, listen_port):
        if server is None:
            raise RuntimeError("[main] Raw socket server is not initialized")
        if local_ip != validated_peer_info["ip"]:
            raise RuntimeError("[main] Backend IP does not match allocated peer IP")
        if listen_port != validated_peer_info["port"]:
            raise RuntimeError("[main] Backend port does not match allocated peer port")
        # Register with Tracker
        threading.Thread(target=_register_with_retry, args=(dict(validated_peer_info), token),
            name="peer-tracker-registration", daemon=True,).start()
        # Monitor established connections
        threading.Thread(target=monitor_accept_peer, name="peer-connection-monitor", daemon=True,).start()

    # 10. Start backend
    app.prepare_address(validated_peer_info["ip"], port)
    app.run(on_ready=on_ready, interface=interface_name)

if __name__ == "__main__": 
    import argparse
    import base64
    import urllib.request
    from getpass import getpass

    # 1. Parse command-line arguments
    parser = argparse.ArgumentParser(description="Start StreapRous Hybrid Chat Peer")
    parser.add_argument("--interface", type=str, required=True, help="Network interface name")
    parser.add_argument("--tracker-url", type=str, required=True, help="Tracker server URL")
    parser.add_argument("--port", type=int, default=9000, help="Peer listening port (default: 9000)")
    args = parser.parse_args()
    interface_name = args.interface
    tracker_url = args.tracker_url
    port = args.port

    # 2. Validate network interface
    try:
        socket.if_nametoindex(interface_name)
    except OSError:
        parser.error(f"Interface {interface_name} does not exist")

    # 3. Validate port
    if not 1 <= port <= 65535:
        parser.error("Port must be between 1 and 65535")

    # 4. Validate and normalize Tracker URL
    _tracker_url = tracker_url

    try:
        tracker_url = _configured_tracker_url()
    except ValueError as exc:
        parser.error(str(exc))

    # 5. Get local IP address
    ip = get_interface_ip(interface_name)

    # 6. Get user credentials
    username = input("Username: ")
    password = getpass("Password: ")

    # 7. Create Basic Authentication
    credentials = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")

    # 8. Send local endpoint to Tracker
    payload = json.dumps({"ip": ip, "port": port}).encode("utf-8")
    request = urllib.request.Request(f"{tracker_url}/login/", data=payload, headers={
            "Authorization": f"Basic {credentials}", "Content-Type": "application/json"}, method="POST")

    # 9. Receive allocated peer information
    with urllib.request.urlopen(request, timeout=15) as response:
        result = json.loads(response.read())
    peer_info = {"peer_id": result["peer_id"], "username": result["username"], "ip": result["ip"],
        "port": result["port"]}
    token = result["peer_token"]

    # 10. Start Peer daemon
    main(peer_info, interface_name=interface_name, tracker_url=tracker_url, token=token)
