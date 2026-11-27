"""HTTP API hosted by a peer daemon; peer-to-peer HTTP uses StreapRous raw TCP."""

import argparse
import json
import threading
import time
import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import daemon.backend as backend_module
from daemon.streaprous import StreapRous
from streaprous_socket.streaprous_raw_connection import (
    close_connection,
    connect_raw,
    run_conn_recv,
    run_conn_send,
)


app = StreapRous()
peer_directory = {}
peer_directory_lock = threading.RLock()
message_queue = []
message_queue_lock = threading.Lock()
local_peer_info = {}
raw_interface = None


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


def _validate_peer(peer):
    ip = peer.get("target_ip", peer.get("ip"))
    port = peer.get("target_port", peer.get("port"))
    if not isinstance(ip, str) or not ip.strip():
        raise ValueError("target_ip must be a non-empty string")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("target_port must be an integer from 1 to 65535")
    # The agreed API 5 body has no peer_id, so target_port is its local key.
    peer_id = peer.get("peer_id", "{}:{}".format(ip.strip(), port))
    return {"peer_id": peer_id, "ip": ip.strip(), "port": port}


@app.route("/connect-peer", methods=["POST"])
@app.route("/connect-peer/", methods=["POST"])
def connect_peer(headers, body):
    """API 5: connect using {target_ip, target_port} and raw HTTP health probe."""
    try:
        peer = _validate_peer(_parse_json(body))
        if peer["peer_id"] == local_peer_info.get("peer_id"):
            raise ValueError("A peer cannot connect to itself")
        status, result = _raw_http_request(peer, "GET", "/peer-health/")
        if status != 200 or result.get("status") != "online":
            return {"status": "error", "peer_id": peer["peer_id"], "response": result}
        with peer_directory_lock:
            peer_directory[peer["port"]] = peer
        return {"status": "connected", "target_port": peer["port"]}
    except (ValueError, RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
        return {"status": "error", "message": str(exc)}


@app.route("/peer-health", methods=["GET"])
@app.route("/peer-health/", methods=["GET"])
def peer_health(headers, body):
    """Internal HTTP endpoint used to confirm raw P2P reachability."""
    return {"status": "online", "peer_id": local_peer_info.get("peer_id")}


@app.route("/receive-message", methods=["POST"])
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


@app.route("/messages", methods=["GET"])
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


@app.route("/send-peer", methods=["POST"])
@app.route("/send-peer/", methods=["POST"])
def send_peer(headers, body):
    """API 6: send {target_port, content} over raw TCP using the agreed schema."""
    try:
        data = _parse_json(body)
        target_port = data.get("target_port")
        if isinstance(target_port, bool) or not isinstance(target_port, int):
            raise ValueError("target_port must be an integer")
        with peer_directory_lock:
            peer = peer_directory.get(target_port)
        if peer is None:
            raise ValueError("Unknown target_port; call /connect-peer/ first")
        message = _new_message(data.get("channel", "general"), data.get("content"))
        status, response = _raw_http_request(peer, "POST", "/receive-message/", message)
        if status != 200 or response.get("status") != "received":
            return {"status": "error", "target_port": target_port, "response": response}
        return {"status": "sent", "msg_id": message["msg_id"]}
    except (ValueError, RuntimeError, ConnectionError, TimeoutError, OSError) as exc:
        return {"status": "error", "message": str(exc)}


@app.route("/broadcast-peer", methods=["POST"])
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start a peer daemon")
    parser.add_argument("--peer-id", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--advertise-ip", required=True,
                        help="IPv4 address other peers can reach")
    parser.add_argument("--port", type=int, default=9001)
    parser.add_argument("--listen-ip", default="0.0.0.0")
    parser.add_argument("--interface", default=None)
    parser.add_argument("--tracker-url", default="http://127.0.0.1:8001")
    args = parser.parse_args()

    local_peer_info.update({
        "peer_id": args.peer_id,
        "username": args.username,
        "ip": args.advertise_ip,
        "port": args.port,
    })
    raw_interface = args.interface
    peer_info_for_tracker = dict(local_peer_info)
    # ADDED: raw TCP needs the host kernel's automatic RST blocked on the
    # peer's listening port; this reuses the project's existing Linux/macOS
    # setup from start_backend.py.
    from start_backend import setup_rst_block
    setup_rst_block(args.advertise_ip, args.port)
    threading.Thread(
        target=_register_with_retry,
        args=(args.tracker_url, peer_info_for_tracker),
        daemon=True,
    ).start()

    app.prepare_address(args.listen_ip, args.port)
    app.run()
