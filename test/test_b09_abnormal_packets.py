r"""B09.2 - Integration tests for abnormal packet arrival on the receiver.

Place in test/test_b09_abnormal_packets.py and run from repo root:
    .venv\Scripts\python.exe -m unittest discover -s test -p "test_b09_abnormal_packets.py" -v

Requires the B06-B08 interface: raw.receive_buffers, ReceiveBufferManager,
build_tcp_packet(window=...), and run_conn_recv() with dynamic ACK/window updates.

Packets are synthetic with payload checksums; real-network behavior is untested.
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
    """Record outgoing packets instead of sending them onto the network."""

    def __init__(self):
        self.sent = []

    def sendto(self, packet, address):
        self.sent.append((packet, address))
        return len(packet)


class FinitePacketQueue(queue.Queue):
    """Avoid hanging forever if run_conn_recv() waits for missing test data."""

    def get(self, block=True, timeout=None):
        try:
            return super().get(block=False)
        except queue.Empty as exc:
            raise RuntimeError(
                "Fake queue exhausted; run_conn_recv did not return expected data"
            ) from exc


class TestB09AbnormalPackets(ReceiverTestCase):
    def setUp(self):
        super().setUp()
        self.client_ip = "127.0.0.2"
        self.server_ip = "127.0.0.1"
        self.client_port = 30000
        self.server_port = 22239
        self.client_key = (self.client_ip, self.client_port)
        self.incoming = FinitePacketQueue()
        self.sock = FakeSocket()

        self.receiver = ReceiveBufferManager(capacity=10, initial_seq=100)
        raw.receive_buffers[self.client_key] = self.receiver
        self.session = raw.conn_struct(
            client_ip=self.client_ip,
            client_port=self.client_port,
            server_ip=self.server_ip,
            server_port=self.server_port,
            state="ESTABLISHED",
            server_seq=2001,
            client_seq=100,
            snd_una=2001,
            snd_nxt=2001,
            rcv_nxt=100,
            expected_final_ack=2001,
            last_activity=time.time(),
        )

    def add_packet(self, seq, payload=b"", ack_seq=2001):
        """Queue a synthetic IP+TCP packet with the ACK flag set."""
        tcp = raw.build_tcp_packet(
            self.client_ip,
            self.server_ip,
            self.client_port,
            self.server_port,
            seq=seq,
            ack_seq=ack_seq,
            ack=1,
        )
        tcp = payload_checksum(tcp, self.client_ip, self.server_ip, payload)
        ip = raw.build_ip_header(
            self.client_ip,
            self.server_ip,
            socket.IPPROTO_TCP,
            len(tcp) + len(payload),
        )
        self.incoming.put((ip + tcp + payload, (self.client_ip, 0)))

    def ack_windows(self):
        """Extract (cumulative ACK, advertised TCP window) from outgoing ACKs."""
        values = []
        for packet, _ in self.sock.sent:
            ihl = (packet[0] & 0x0F) * 4
            fields = struct.unpack("!HHLLBBHHH", packet[ihl:ihl + 20])
            self.assertTrue(fields[5] & 0x10, "Outgoing packet lacks ACK flag")
            values.append((fields[3], fields[6]))
        return values

    def run_receives(self, count=1):
        """Run the REAL receive function, swapping in test-only queues/socket."""
        with patch.object(raw, "get_packet_queue", return_value=self.incoming):
            with patch.dict(raw.connections, {self.client_key: self.session}, clear=True):
                outputs = [raw.run_conn_recv(self.sock, self.session) for _ in range(count)]
                latest_ack = raw.connections[self.client_key].rcv_nxt
                remaining = self.receiver.get_rwnd()
        return outputs, latest_ack, remaining

    def test_01_out_of_order_then_gap_is_filled(self):
        self.add_packet(104, b"ef")
        self.add_packet(100, b"abcd")

        outputs, ack, free = self.run_receives()

        self.assertEqual(outputs, [b"abcdef"])
        self.assertEqual(ack, 106)
        self.assertEqual(free, 10)
        self.assertEqual(self.ack_windows(), [(100, 10), (106, 10)])

    def test_02_duplicate_out_of_order_segment(self):
        self.add_packet(104, b"ef")
        self.add_packet(104, b"ef")  # Duplicate; should not consume bytes twice.
        self.add_packet(100, b"abcd")

        outputs, ack, free = self.run_receives()

        self.assertEqual(outputs, [b"abcdef"])
        self.assertEqual(ack, 106)
        self.assertEqual(free, 10)
        self.assertEqual(
            self.ack_windows(),
            [(100, 10), (100, 10), (106, 10)],
        )

    def test_03_overlapping_segments_deliver_once(self):
        self.add_packet(100, b"abcd")
        self.add_packet(102, b"cdef")  # 'cd' have already been delivered.

        outputs, ack, free = self.run_receives(count=2)

        self.assertEqual(outputs, [b"abcd", b"ef"])
        self.assertEqual(b"".join(outputs), b"abcdef")
        self.assertEqual(ack, 106)
        self.assertEqual(free, 10)
        self.assertEqual(
            self.ack_windows(),
            [(104, 10), (106, 10)],
        )

    def test_04_far_out_of_window_segment_is_ignored(self):
        self.add_packet(115, b"zz")  # Valid byte positions are initially 100..109.
        self.add_packet(100, b"abc")

        outputs, ack, free = self.run_receives()

        self.assertEqual(outputs, [b"abc"])
        self.assertEqual(ack, 103)
        self.assertEqual(free, 10)
        self.assertEqual(
            self.ack_windows(),
            [(100, 10), (103, 10)],
        )

    def test_05_partial_segment_needs_suffix_retransmission(self):
        # First segment fits only seq 108..109 in the 100..109 receive window.
        self.add_packet(108, b"wxyz")
        self.add_packet(100, b"abcdefgh")
        self.add_packet(110, b"yz")  # Sender retransmits the omitted suffix.

        outputs, ack, free = self.run_receives(count=2)

        self.assertEqual(outputs, [b"abcdefghwx", b"yz"])
        self.assertEqual(ack, 112)
        self.assertEqual(free, 10)
        self.assertEqual(
            self.ack_windows(),
            [(100, 10), (110, 10), (112, 10)],
        )

    def test_06_retransmission_after_application_read(self):
        self.add_packet(100, b"ab")
        self.add_packet(100, b"ab")  # Already delivered to application.
        self.add_packet(102, b"cd")

        outputs, ack, free = self.run_receives(count=2)

        self.assertEqual(outputs, [b"ab", b"cd"])
        self.assertEqual(ack, 104)
        self.assertEqual(free, 10)
        self.assertEqual(
            self.ack_windows(),
            [(102, 10), (102, 10), (104, 10)],
        )

    def test_07_pure_ack_does_not_advance_receive_ack(self):
        # This only checks that a pure ACK does not change the RECEIVE side.
        # It does not validate the sender's ACK processing rules.
        self.add_packet(100, b"", ack_seq=999999)
        self.add_packet(100, b"ab")

        outputs, ack, free = self.run_receives()

        self.assertEqual(outputs, [b"ab"])
        self.assertEqual(ack, 102)
        self.assertEqual(free, 10)
        self.assertEqual(self.ack_windows(), [(102, 10)])


if __name__ == "__main__":
    unittest.main()
