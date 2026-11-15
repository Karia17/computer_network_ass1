"""Opt-in Linux raw TCP smoke test; never changes firewall/network settings.

Run server with the required raw-socket privileges in an already prepared,
isolated network, and run the standard TCP client in another process.
"""
import argparse
import hashlib
from pathlib import Path
import socket
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from streaprous_socket import streaprous_raw_connection as raw

PAYLOAD = b"small\n" + bytes(range(256)) * 17  # larger than MSS
REPLY = f"{len(PAYLOAD)}:{hashlib.sha256(PAYLOAD).hexdigest()}\n".encode()


def server(ip, port):
    if not sys.platform.startswith("linux"):
        raise RuntimeError("Use an authorized Linux/WSL raw-socket environment")
    sock = raw.create_raw_socket()
    print("READY", flush=True)
    try:
        conn = raw.accept(sock, ip, port)
        data = bytearray()
        while True:
            chunk = raw.run_conn_recv(sock, conn)
            if not chunk:
                break
            data.extend(chunk)
        if bytes(data) != PAYLOAD:
            raise AssertionError(f"Stream mismatch: {len(data)} bytes")
        if raw.run_conn_send(sock, conn, REPLY) != len(REPLY):
            raise AssertionError("Reply send failed")
        raw.close_connection(sock, conn)
        print("PASS: handshake, byte stream, FIN, digest reply", flush=True)
    finally:
        raw.close_all_connections()
        raw.stop_packet_dispatcher()
        sock.close()


def client(ip, port):
    with socket.create_connection((ip, port), timeout=10) as sock:
        # Multiple application writes on the same connection.
        sock.sendall(PAYLOAD[:6])
        sock.sendall(PAYLOAD[6:])
        sock.shutdown(socket.SHUT_WR)
        reply = bytearray()
        while not reply.endswith(b"\n"):
            chunk = sock.recv(1024)
            if not chunk:
                break
            reply.extend(chunk)
        if bytes(reply) != REPLY:
            raise AssertionError(f"Unexpected digest reply: {bytes(reply)!r}")
    print("PASS: native TCP client received matching byte count and SHA-256")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("server", "client"))
    parser.add_argument("--ip", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=22239)
    args = parser.parse_args()
    (server if args.mode == "server" else client)(args.ip, args.port)
