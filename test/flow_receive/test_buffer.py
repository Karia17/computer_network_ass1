"""Receiver capacity, byte-based sequence numbers and ordered stream delivery."""
import unittest

from streaprous_socket.flow_buffer import ReceiveBufferManager


class TestReceiveCapacity(unittest.TestCase):
    def setUp(self):
        self.r = ReceiveBufferManager(8, 100)

    def test_initial_buffer_is_empty(self):
        self.assertEqual(self.r.get_rwnd(), 8)
        self.assertEqual(self.r.get_ack(), 100)
        self.assertEqual(self.r.read_stream(), b"")

    def test_received_bytes_occupy_memory_until_application_reads(self):
        self.r.on_packet_arrived(100, b"abc")
        self.assertEqual(self.r.get_ack(), 103)
        self.assertEqual(self.r.get_rwnd(), 5)
        self.assertEqual(self.r.read_stream(), b"abc")
        self.assertEqual(self.r.get_rwnd(), 8)
        self.assertEqual(self.r.get_ack(), 103)

    def test_out_of_order_bytes_occupy_memory_without_advancing_ack(self):
        self.r.on_packet_arrived(104, b"ef")
        self.assertEqual(self.r.get_rwnd(), 6)
        self.assertEqual(self.r.get_ack(), 100)
        self.assertEqual(self.r.read_stream(), b"")
        self.assertEqual(self.r.get_rwnd(), 6)

    def test_filling_gap_releases_one_ordered_byte_stream(self):
        self.r.on_packet_arrived(104, b"ef")
        self.r.on_packet_arrived(100, b"ab")
        self.assertEqual(self.r.get_ack(), 102)
        self.r.on_packet_arrived(102, b"cd")
        self.assertEqual(self.r.get_ack(), 106)
        self.assertEqual(self.r.read_stream(), b"abcdef")
        self.assertEqual(self.r.read_stream(), b"")

    def test_duplicate_bytes_do_not_consume_memory_twice(self):
        self.r.on_packet_arrived(104, b"ef")
        self.r.on_packet_arrived(104, b"ef")
        self.assertEqual(self.r.get_rwnd(), 6)
        self.assertEqual(self.r.get_ack(), 100)

    def test_overlap_only_stores_new_bytes(self):
        self.r.on_packet_arrived(100, b"abcd")
        self.r.on_packet_arrived(102, b"cdef")
        self.assertEqual(self.r.get_rwnd(), 2)
        self.assertEqual(self.r.read_stream(), b"abcdef")

    def test_retransmission_of_read_bytes_is_not_delivered_again(self):
        self.r.on_packet_arrived(100, b"abcd")
        self.assertEqual(self.r.read_stream(), b"abcd")
        self.r.on_packet_arrived(100, b"abcd")
        self.assertEqual(self.r.get_rwnd(), 8)
        self.assertEqual(self.r.get_ack(), 104)
        self.assertEqual(self.r.read_stream(), b"")

    def test_segment_outside_window_does_not_change_buffer(self):
        self.r.on_packet_arrived(108, b"outside")
        self.assertEqual(self.r.get_rwnd(), 8)
        self.assertEqual(self.r.get_ack(), 100)

    def test_partial_segment_is_clipped_at_window_boundary(self):
        self.r.on_packet_arrived(106, b"ghij")
        self.assertEqual(self.r.get_rwnd(), 6)
        self.r.on_packet_arrived(100, b"abcdef")
        self.assertEqual(self.r.read_stream(), b"abcdefgh")
        self.assertEqual(self.r.get_ack(), 108)
        self.r.on_packet_arrived(108, b"ij")
        self.assertEqual(self.r.read_stream(), b"ij")

    def test_full_buffer_rejects_new_bytes_until_read(self):
        self.r.on_packet_arrived(100, b"abcdefgh")
        self.assertEqual(self.r.get_rwnd(), 0)
        self.assertEqual(self.r.get_advertised_rwnd(), 0)
        self.r.on_packet_arrived(108, b"i")
        self.assertEqual(self.r.get_ack(), 108)
        self.assertEqual(self.r.read_stream(), b"abcdefgh")
        self.assertEqual(self.r.get_advertised_rwnd(), 8)
        self.r.on_packet_arrived(108, b"i")
        self.assertEqual(self.r.read_stream(), b"i")

    def test_segment_boundaries_do_not_define_application_messages(self):
        outputs = []
        for seq, data in ((100, b"a"), (101, b"bc"), (103, b"defgh")):
            self.r.on_packet_arrived(seq, data)
            outputs.append(self.r.read_stream())
        self.assertEqual(b"".join(outputs), b"abcdefgh")
        self.assertEqual(self.r.get_ack(), 108)

    def test_two_receivers_have_separate_capacities_and_sequences(self):
        other = ReceiveBufferManager(3, 500)
        self.r.on_packet_arrived(100, b"abc")
        self.assertEqual(other.get_rwnd(), 3)
        self.assertEqual(other.get_ack(), 500)

    def test_bounded_stream_with_reordering_overlap_and_retransmission(self):
        expected = bytes(range(40))
        output = bytearray()
        # Deliberately present later bytes and a duplicate before filling each gap.
        for offset in range(0, len(expected), 8):
            late = expected[offset + 4:offset + 8]
            self.r.on_packet_arrived(104 + offset, late)
            self.r.on_packet_arrived(104 + offset, late)
            self.assertEqual(self.r.read_stream(), b"")
            self.r.on_packet_arrived(100 + offset, expected[offset:offset + 6])
            self.assertEqual(self.r.get_rwnd(), 0)
            output.extend(self.r.read_stream())
            self.assertEqual(output, expected[:len(output)])
            self.assertEqual(self.r.get_rwnd(), 8)
        self.assertEqual(output, expected)
        self.assertEqual(self.r.get_ack(), 140)
