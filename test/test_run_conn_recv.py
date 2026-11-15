r"""Integration tests for ReceiveBufferManager + run_conn_recv (B07/B08).

Run from the repository root:
    .venv\Scripts\python.exe -m unittest discover -s test -p "test_run_conn_recv.py" -v

These tests simulate raw TCP packets. They do not validate real network behavior.
"""

import queue
import socket
import struct
import time
import unittest
from unittest.mock import patch

from receiver_support import ReceiverTestCase, receiver_for, key
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager
from receiver_support import payload_checksum


class FakeSocket:
    """Capture packets instead of sending them over the network."""

    def __init__(self):
        self.sent = []

    def sendto(self, packet, address):
        self.sent.append((packet, address))
        return len(packet)


class FinitePacketQueue(queue.Queue):
    """Fail quickly if run_conn_recv keeps waiting after our fake packets."""

    def get(self, block=True, timeout=None):
        try:
            return super().get(block=False)
        except queue.Empty as exc:
            raise RuntimeError(
                "Fake packet queue exhausted before run_conn_recv returned data"
            ) from exc


class TestRunConnRecv(ReceiverTestCase):
    def setUp(self):
        super().setUp()
        self.client_ip = "127.0.0.2"
        self.server_ip = "127.0.0.1"
        self.client_port = 30000
        self.server_port = 22239
        self.client_key = (self.client_ip, self.client_port)
        self.packet_queue = FinitePacketQueue()
        self.sock = FakeSocket()

    def make_session(self, capacity=10, initial_seq=100):
        receiver = ReceiveBufferManager(capacity, initial_seq)
        raw.receive_buffers[self.client_key] = receiver
        return raw.conn_struct(
            client_ip=self.client_ip,
            client_port=self.client_port,
            server_ip=self.server_ip,
            server_port=self.server_port,
            state="ESTABLISHED",
            server_seq=2001,
            client_seq=initial_seq,
            snd_una=2001,
            snd_nxt=2001,
            rcv_nxt=initial_seq,
            expected_final_ack=2001,
            last_activity=time.time(),
        )

    def queue_packet(self, seq, payload):
        # Build a valid TCP datagram including the payload checksum.
        tcp_header = raw.build_tcp_packet(
            self.client_ip,
            self.server_ip,
            self.client_port,
            self.server_port,
            seq=seq,
            ack_seq=2001,
            ack=1,
        )
        tcp_header = payload_checksum(tcp_header, self.client_ip, self.server_ip, payload)
        ip_header = raw.build_ip_header(
            self.client_ip,
            self.server_ip,
            socket.IPPROTO_TCP,
            len(tcp_header) + len(payload),
        )
        self.packet_queue.put((ip_header + tcp_header + payload, (self.client_ip, 0)))

    def sent_ack_windows(self):
        """Extract (ACK number, TCP window) from packets sent by FakeSocket."""
        results = []
        for packet, _address in self.sock.sent:
            ihl = (packet[0] & 0x0F) * 4
            fields = struct.unpack("!HHLLBBHHH", packet[ihl:ihl + 20])
            ack_number = fields[3]
            window = fields[6]
            results.append((ack_number, window))
        return results

    def test_01_out_of_order_and_window_updates(self):
        session = self.make_session(capacity=10, initial_seq=100)
        self.queue_packet(104, b"ef")
        self.queue_packet(100, b"ab")
        self.queue_packet(102, b"cd")

        with patch.object(raw, "get_packet_queue", return_value=self.packet_queue):
            with patch.dict(raw.connections, {self.client_key: session}, clear=True):
                first = raw.run_conn_recv(self.sock, session)
                second = raw.run_conn_recv(self.sock, session)

                self.assertEqual(first, b"ab")
                self.assertEqual(second, b"cdef")
                self.assertEqual(raw.connections[self.client_key].rcv_nxt, 106)
                self.assertEqual(receiver_for(session).get_rwnd(), 10)

        # One ACK per packet, using the window after reading contiguous bytes.
        self.assertEqual(
            self.sent_ack_windows(),
            [(100, 10), (102, 10), (106, 10)],
        )

    def test_02_zero_window_then_reopen(self):
        session = self.make_session(capacity=4, initial_seq=100)
        self.queue_packet(100, b"abcd")

        with patch.object(raw, "get_packet_queue", return_value=self.packet_queue):
            with patch.dict(raw.connections, {self.client_key: session}, clear=True):
                data = raw.run_conn_recv(self.sock, session)
                self.assertEqual(data, b"abcd")
                self.assertEqual(raw.connections[self.client_key].rcv_nxt, 104)
                self.assertEqual(receiver_for(session).get_rwnd(), 4)

        # B04 reads the full segment before sending its ACK: window=4.
        self.assertEqual(self.sent_ack_windows(), [(104, 4)])

    def test_03_duplicate_does_not_consume_extra_buffer(self):
        session = self.make_session(capacity=10, initial_seq=100)
        self.queue_packet(104, b"ef")
        self.queue_packet(104, b"ef")  # Duplicate segment
        self.queue_packet(100, b"ab")
        self.queue_packet(102, b"cd")

        with patch.object(raw, "get_packet_queue", return_value=self.packet_queue):
            with patch.dict(raw.connections, {self.client_key: session}, clear=True):
                self.assertEqual(raw.run_conn_recv(self.sock, session), b"ab")
                self.assertEqual(raw.run_conn_recv(self.sock, session), b"cdef")
                self.assertEqual(receiver_for(session).get_rwnd(), 10)

        self.assertEqual(
            self.sent_ack_windows(),
            [(100, 10), (100, 10), (102, 10), (106, 10)],
        )

    def test_04_tcp_header_has_dynamic_window_field(self):
        tcp_header = raw.build_tcp_packet(
            self.server_ip,
            self.client_ip,
            self.server_port,
            self.client_port,
            seq=2001,
            ack_seq=106,
            ack=1,
            window=7,
        )
        fields = struct.unpack("!HHLLBBHHH", tcp_header)
        self.assertEqual(fields[3], 106)
        self.assertEqual(fields[6], 7)
        self.assertEqual(fields[5] & 0x10, 0x10)


if __name__ == "__main__":
    unittest.main()
