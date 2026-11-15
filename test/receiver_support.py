"""Valid IPv4/TCP fixtures shared by receiver integration tests."""
import queue
import socket
import struct
import time
import unittest
from unittest.mock import patch
import functools
import os
from pathlib import Path
import subprocess
import sys

from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager


def packet(seq, payload=b"", *, port=30000, source="127.0.0.2",
           destination="127.0.0.1", ack=2001, flags=0x10, window=4096,
           options=b""):
    header = struct.pack("!HHLLBBHHH", port, 22239, seq & 0xffffffff,
                         ack & 0xffffffff, (5 + len(options) // 4) << 4,
                         flags, window, 0, 0) + options
    tcp = header + payload
    pseudo = socket.inet_aton(source) + socket.inet_aton(destination)
    pseudo += struct.pack("!BBH", 0, socket.IPPROTO_TCP, len(tcp))
    check = raw.checksum(pseudo + tcp)
    tcp = tcp[:16] + struct.pack("!H", check) + tcp[18:]
    return (raw.build_ip_header(source, destination, socket.IPPROTO_TCP, len(tcp))
            + tcp, (source, 0))


def session(port=30000, initial_seq=100, capacity=10):
    """Create a session and register its separate receive buffer."""
    raw.receive_buffers[("127.0.0.2", port)] = ReceiveBufferManager(capacity, initial_seq)
    return raw.conn_struct("127.0.0.2", port, "127.0.0.1", 22239,
                           "ESTABLISHED", 2001, initial_seq, 2001, 2001,
                           initial_seq, 2001, time.time())


def key(conn):
    return conn.client_ip, conn.client_port


def receiver_for(conn):
    """Read the production receiver table; never emulate transport behavior."""
    return raw.receive_buffers[key(conn)]


class ReceiverTestCase(unittest.TestCase):
    """Restore both production tables even if a test fails or closes a peer."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(raw.connections, {}, clear=True))
        self.enterContext(patch.dict(raw.receive_buffers, {}, clear=True))


def isolated_test(timeout):
    """Bound reentrant-close deadlocks without leaving a locked worker behind."""
    def decorate(function):
        @functools.wraps(function)
        def run(self):
            if os.environ.get("STREAPROUS_ISOLATED_TEST") == self.id():
                return function(self)
            env = os.environ.copy()
            env["STREAPROUS_ISOLATED_TEST"] = self.id()
            command = [sys.executable, "-m", "unittest", "discover", "-s", "test",
                       "-p", self.__module__ + ".py", "-k", function.__name__, "-v"]
            try:
                result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                                        env=env, capture_output=True, text=True,
                                        timeout=timeout)
            except subprocess.TimeoutExpired:
                self.fail(f"Reentrant close did not finish within {timeout}s (possible deadlock)")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return run
    return decorate


def fields(ip_packet):
    ihl = (ip_packet[0] & 15) * 4
    return struct.unpack("!HHLLBBHHH", ip_packet[ihl:ihl + 20])


def payload_checksum(header, source, destination, payload):
    """Return a header whose checksum also covers the supplied payload."""
    header = header[:16] + b"\x00\x00" + header[18:]
    pseudo = socket.inet_aton(source) + socket.inet_aton(destination)
    pseudo += struct.pack("!BBH", 0, socket.IPPROTO_TCP, len(header) + len(payload))
    return header[:16] + struct.pack("!H", raw.checksum(pseudo + header + payload)) + header[18:]


class FakeSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, data, address):
        self.sent.append((data, address))
        return len(data)

    def windows(self):
        return [(fields(data)[3], fields(data)[6]) for data, _ in self.sent]


class FiniteQueue(queue.Queue):
    """All tests must assert exhausted == 0; recv catches ordinary exceptions."""
    def __init__(self, packets=()):
        super().__init__()
        self.exhausted = 0
        for item in packets:
            self.put(item)

    def get(self, block=True, timeout=None):
        try:
            return super().get(block=False)
        except queue.Empty as exc:
            self.exhausted += 1
            raise RuntimeError("Unexpected receive wait") from exc
