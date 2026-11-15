"""Integration with the supplied receive loop, using valid established peers."""
from flow_receive_support import EstablishedReceiverTest


class TestStreamReceive(EstablishedReceiverTest):
    def test_data_without_psh_uses_byte_sequence_numbers(self):
        self.assertEqual(self.receive([self.packet(100, b"abc")]), b"abc")
        self.assertEqual(self.sock.ack_windows()[-1], (103, 8))

    def test_data_with_psh_uses_same_flow_control(self):
        self.assertEqual(self.receive([self.packet(100, b"abc", flags=0x18)]), b"abc")
        self.assertEqual(self.sock.ack_windows()[-1], (103, 8))

    def test_out_of_order_packet_acks_gap_then_delivers_contiguous_stream(self):
        data = self.receive([self.packet(104, b"ef"), self.packet(100, b"abcd")])
        self.assertEqual(data, b"abcdef")
        self.assertEqual(self.sock.ack_windows()[0], (100, 8))
        self.assertEqual(self.sock.ack_windows()[-1], (106, 8))

    def test_duplicate_out_of_order_segment_does_not_use_extra_capacity(self):
        data = self.receive([
            self.packet(104, b"ef"), self.packet(104, b"ef"),
            self.packet(100, b"abcd"),
        ])
        self.assertEqual(data, b"abcdef")
        self.assertEqual(self.receiver.get_rwnd(), 8)
        self.assertEqual(self.sock.ack_windows()[-1], (106, 8))

    def test_overlap_and_retransmission_are_not_redelivered(self):
        self.assertEqual(self.receive([self.packet(100, b"abcd")]), b"abcd")
        self.assertEqual(self.receive([
            self.packet(100, b"abcd"), self.packet(102, b"cdef"),
        ]), b"ef")
        self.assertEqual(self.sock.ack_windows()[-1], (106, 8))

    def test_segment_beyond_window_is_rejected_before_valid_data(self):
        self.assertEqual(self.receive([
            self.packet(108, b"outside"), self.packet(100, b"ok"),
        ]), b"ok")
        self.assertEqual(self.sock.ack_windows()[0], (100, 8))
        self.assertEqual(self.receiver.get_ack(), 102)

    def test_clipped_suffix_requires_retransmission_after_read(self):
        self.assertEqual(self.receive([
            self.packet(106, b"ghij"), self.packet(100, b"abcdef"),
        ]), b"abcdefgh")
        self.assertEqual(self.receive([self.packet(108, b"ij")]), b"ij")

    def test_received_pure_ack_does_not_advance_receiver_sequence(self):
        self.assertEqual(self.receive([
            self.packet(100), self.packet(100, b"ab"),
        ]), b"ab")
        self.assertEqual(self.receiver.get_ack(), 102)

    def test_receive_updates_connection_ack_without_changing_sender_sequence(self):
        self.assertEqual(self.receive([self.packet(100, b"abc")]), b"abc")
        from streaprous_socket import streaprous_raw_connection as raw
        current = raw.connections[self.key]
        self.assertEqual((current.client_seq, current.rcv_nxt), (103, 103))
        self.assertEqual(current.server_seq, 2001)

    def test_two_peers_keep_buffers_separate_without_testing_dispatcher(self):
        other, other_receiver = self.connect(port=30001, capacity=4, initial_seq=500)
        self.assertEqual(self.receive([self.packet(100, b"abc")]), b"abc")
        self.assertEqual((other_receiver.get_ack(), other_receiver.get_rwnd()), (500, 4))
        self.assertEqual(self.receive([self.packet(500, b"xy", conn=other)], conn=other), b"xy")
        self.assertEqual(self.receiver.get_ack(), 103)
        self.assertEqual(self.sock.ack_windows()[-1], (502, 4))
