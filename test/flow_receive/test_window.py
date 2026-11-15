"""Separate physical free memory from the agreed sequence-window policy."""
import struct
import unittest
from unittest.mock import patch

from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager
from flow_receive_support import EstablishedReceiverTest


class TestWindowPolicy(unittest.TestCase):
    def test_in_order_free_memory_and_advertised_window_agree(self):
        r = ReceiveBufferManager(8, 100)
        r.on_packet_arrived(100, b"abc")
        self.assertEqual((r.get_rwnd(), r.get_advertised_rwnd()), (5, 5))

    def test_out_of_order_data_keeps_right_edge_while_using_memory(self):
        r = ReceiveBufferManager(8, 100)
        r.on_packet_arrived(106, b"gh")
        self.assertEqual(r.get_rwnd(), 6)
        self.assertEqual(r.get_ack(), 100)
        self.assertEqual(r.get_advertised_rwnd(), 8)
        self.assertEqual(r.get_ack() + r.get_advertised_rwnd(), 108)

    def test_read_moves_right_edge_but_preserves_unread_out_of_order_data(self):
        r = ReceiveBufferManager(8, 100)
        r.on_packet_arrived(106, b"gh")
        r.on_packet_arrived(100, b"ab")
        self.assertEqual(r.get_advertised_rwnd(), 6)
        self.assertEqual(r.read_stream(), b"ab")
        self.assertEqual(r.get_rwnd(), 6)
        self.assertEqual(r.get_advertised_rwnd(), 8)
        r.on_packet_arrived(108, b"ij")
        self.assertEqual(r.get_rwnd(), 4)
        r.on_packet_arrived(102, b"cdef")
        self.assertEqual(r.get_rwnd(), 0)
        self.assertEqual(r.read_stream(), b"cdefghij")

    def test_wire_window_is_limited_to_unsigned_16_bits(self):
        r = ReceiveBufferManager(70000, 100)
        self.assertEqual(r.get_rwnd(), 70000)
        self.assertEqual(r.get_advertised_rwnd(), 65535)
        r.on_packet_arrived(65635, b"outside")
        self.assertEqual(r.get_rwnd(), 70000)


class TestWindowOnPackets(EstablishedReceiverTest):
    def test_tcp_header_can_advertise_closed_and_open_windows(self):
        for window in (0, 1, 8, 65535):
            with self.subTest(window=window):
                header = raw.build_tcp_packet(
                    self.conn.server_ip, self.conn.client_ip,
                    self.conn.server_port, self.conn.client_port,
                    seq=2001, ack_seq=100, ack=1, window=window,
                )
                self.assertEqual(struct.unpack("!H", header[14:16])[0], window)

    def test_ack_advertises_reopened_window_after_application_read(self):
        data = self.receive([self.packet(100, b"abcdefgh")])
        self.assertEqual(data, b"abcdefgh")
        self.assertTrue(self.sock.ack_windows())
        self.assertEqual(self.sock.ack_windows()[-1], (108, 8))

    def test_slow_reader_advertises_zero_then_reopens_on_peer_retry(self):
        # Pause consumption once; a duplicate models a peer retry after window=0.
        read_stream = self.receiver.read_stream
        reads = 0

        def application_read():
            nonlocal reads
            reads += 1
            return b"" if reads == 1 else read_stream()

        with patch.object(self.receiver, "read_stream", side_effect=application_read):
            data = self.receive([
                self.packet(100, b"abcdefgh"),
                self.packet(100, b"abcdefgh"),
            ])
        self.assertEqual(data, b"abcdefgh")
        windows = self.sock.ack_windows()
        self.assertIn((108, 0), windows)
        self.assertEqual(windows[-1], (108, 8))
        self.assertEqual(self.receiver.get_rwnd(), 8)

    def test_new_data_is_accepted_after_window_reopens(self):
        self.assertEqual(self.receive([self.packet(100, b"abcdefgh")]), b"abcdefgh")
        self.assertEqual(self.receive([self.packet(108, b"ij")]), b"ij")
        self.assertEqual(self.sock.ack_windows()[-1], (110, 8))
