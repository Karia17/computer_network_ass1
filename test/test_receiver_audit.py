"""B10.3 regression cases discovered during the receiver audit."""
import socket
import struct
import random
import unittest
from unittest.mock import patch

from receiver_support import FakeSocket, FiniteQueue, fields, key, packet, session
from receiver_support import ReceiverTestCase, receiver_for
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager


class TestReceiverAudit(ReceiverTestCase):
    def receive_after_invalid(self, bad):
        conn = session()
        incoming = FiniteQueue([bad, packet(100, b"ok")])
        sock = FakeSocket()
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            with patch.object(raw, "get_packet_queue", return_value=incoming):
                self.assertEqual(raw.run_conn_recv(sock, conn), b"ok")
                self.assertEqual(receiver_for(conn).get_ack(), 102)
        self.assertEqual(incoming.exhausted, 0)
        return sock

    def test_empty_packet_does_not_abort_receive(self):
        self.receive_after_invalid((b"", ("127.0.0.2", 0)))

    def test_wrong_source_ip_is_ignored(self):
        self.receive_after_invalid(packet(100, b"bad", source="127.0.0.3"))

    def test_wrong_destination_ip_is_ignored(self):
        self.receive_after_invalid(packet(100, b"bad", destination="127.0.0.4"))

    def test_invalid_tcp_checksum_is_ignored(self):
        data, addr = packet(100, b"bad")
        self.receive_after_invalid((data[:-1] + bytes([data[-1] ^ 1]), addr))

    def test_invalid_ip_checksum_is_ignored(self):
        data, addr = packet(100, b"bad")
        self.receive_after_invalid((data[:8] + b"\x01" + data[9:], addr))

    def test_truncated_ipv4_total_length_is_ignored(self):
        data, addr = packet(100, b"bad")
        self.receive_after_invalid((data[:-1], addr))

    def test_ip_trailing_bytes_are_not_payload(self):
        conn = session()
        data, addr = packet(100, b"ok")
        incoming = FiniteQueue([(data + b"trailing", addr)])
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            with patch.object(raw, "get_packet_queue", return_value=incoming):
                self.assertEqual(raw.run_conn_recv(FakeSocket(), conn), b"ok")
        self.assertEqual(incoming.exhausted, 0)

    def test_out_of_window_rst_does_not_discard_valid_data(self):
        self.receive_after_invalid(packet(99999, flags=0x14))

    def test_options_and_odd_payload_have_valid_outgoing_checksums(self):
        conn = session()
        sock = FakeSocket()
        incoming = FiniteQueue([packet(100, b"odd", options=b"\x01" * 4)])
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            with patch.object(raw, "get_packet_queue", return_value=incoming):
                self.assertEqual(raw.run_conn_recv(sock, conn), b"odd")
        for data, _ in sock.sent:
            self.assertEqual(raw.checksum(data[:20]), 0)
            pseudo = data[12:20] + struct.pack("!BBH", 0, socket.IPPROTO_TCP, len(data) - 20)
            self.assertEqual(raw.checksum(pseudo + data[20:]), 0)
            self.assertEqual(fields(data)[3], 103)
        self.assertEqual(incoming.exhausted, 0)

    def test_receive_sequence_wraparound(self):
        conn = session(initial_seq=0xfffffffe)
        incoming = FiniteQueue([packet(0, b"cd"), packet(0xfffffffe, b"ab")])
        sock = FakeSocket()
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            with patch.object(raw, "get_packet_queue", return_value=incoming):
                self.assertEqual(raw.run_conn_recv(sock, conn), b"abcd")
                self.assertEqual(raw.connections[key(conn)].rcv_nxt, 2)
        self.assertEqual(sock.windows()[-1], (2, 10))
        self.assertEqual(incoming.exhausted, 0)

    def test_fin_wraparound(self):
        r = ReceiveBufferManager(8, 0xfffffffe)
        r.on_fin_arrived(1)
        r.on_packet_arrived(0xfffffffe, b"abc")
        self.assertTrue(r.fin_received)
        self.assertEqual(r.get_ack(), 2)
        self.assertEqual(r.read_stream(), b"abc")

    def test_integer_capacity_validation(self):
        for cap in (True, 1.5, "10"):
            with self.subTest(cap=cap), self.assertRaises(ValueError):
                ReceiveBufferManager(cap, 100)

    def test_out_of_order_bytes_do_not_shrink_right_window_edge(self):
        r = ReceiveBufferManager(10, 100)
        r.on_packet_arrived(108, b"ij")
        self.assertEqual(r.get_rwnd(), 8)
        self.assertEqual(r.get_ack() + r.get_advertised_rwnd(), 110)
        r.on_packet_arrived(100, b"abcd")
        self.assertEqual(r.get_ack() + r.get_advertised_rwnd(), 110)
        self.assertEqual(r.read_stream(), b"abcd")
        self.assertEqual(r.get_ack() + r.get_advertised_rwnd(), 114)

    def test_large_capacity_clamps_wire_window(self):
        conn = session(capacity=70000)
        sock = FakeSocket()
        incoming = FiniteQueue([packet(100, b"ok")])
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            with patch.object(raw, "get_packet_queue", return_value=incoming):
                self.assertEqual(raw.run_conn_recv(sock, conn), b"ok")
        self.assertEqual(sock.windows()[-1], (102, 65535))

    def test_large_capacity_does_not_accept_beyond_wire_window(self):
        r = ReceiveBufferManager(70000, 100)
        self.assertEqual(r.on_packet_arrived(100 + 65535, b"bad")[0], "OUT_OF_WINDOW")
        self.assertEqual(r.get_ack(), 100)

    def test_single_ack_needs_no_separate_window_update(self):
        conn = session(capacity=4)
        incoming = FiniteQueue([packet(100, b"abcd")])
        sock = FakeSocket()
        with patch.dict(raw.connections, {key(conn): conn}, clear=True), patch.object(raw, "get_packet_queue", return_value=incoming), patch.object(sock, "sendto", side_effect=[40, OSError("unexpected second ACK")]) as send:
            self.assertEqual(raw.run_conn_recv(sock, conn), b"abcd")
            self.assertEqual(send.call_count, 1)
        self.assertEqual(receiver_for(conn).get_rwnd(), 4)
        self.assertEqual(incoming.exhausted, 0)

    def test_failed_first_ack_retains_bytes_for_next_read(self):
        conn = session()
        incoming = FiniteQueue([packet(100, b"abcd")])
        sock = FakeSocket()
        with patch.dict(raw.connections, {key(conn): conn}, clear=True), patch.object(raw, "get_packet_queue", return_value=incoming):
            with patch.object(sock, "sendto", side_effect=OSError("ACK failed")):
                self.assertEqual(raw.run_conn_recv(sock, conn), b"")
            self.assertEqual(raw.run_conn_recv(sock, conn), b"abcd")
        self.assertEqual(incoming.exhausted, 0)

    def test_bounded_stream_survives_seeded_loss_overlap_and_reordering(self):
        expected = bytes(range(200)) * 3
        for seed in range(5):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                r = ReceiveBufferManager(17, 100)
                delivered = bytearray()
                edge = 117
                for turn in range(2000):
                    # Guarantee periodic gap retransmission; interleave old,
                    # overlapping, and out-of-window segments around it.
                    offset = r.rcv_nxt - 100
                    if turn % 3:
                        offset = max(0, offset + rng.randrange(-10, 25))
                    r.on_packet_arrived(100 + offset, expected[offset:offset + rng.randrange(1, 12)])
                    if turn % 4 == 0:
                        delivered.extend(r.read_stream())
                        self.assertEqual(delivered, expected[:len(delivered)])
                    self.assertLessEqual(len(r.rcv_buffer), 17)
                    self.assertGreaterEqual(r.get_ack() + r.get_advertised_rwnd(), edge)
                    edge = r.get_ack() + r.get_advertised_rwnd()
                    if len(delivered) == len(expected):
                        break
                self.assertEqual(delivered, expected)
                self.assertEqual(r.get_rwnd(), 17)


if __name__ == "__main__":
    unittest.main()
