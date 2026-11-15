
import unittest

from streaprous_socket.flow_buffer import ReceiveBufferManager


class TestReceiveBufferManager(unittest.TestCase):

    def setUp(self):
        # Tao receiver moi truoc moi test
        self.r = ReceiveBufferManager(
            capacity=10,
            initial_seq=100
        )

    def test_01_initial_state(self):
        self.assertEqual(self.r.get_ack(), 100)
        self.assertEqual(self.r.get_rwnd(), 10)
        self.assertEqual(self.r.rcv_buffer, {})

    def test_02_in_order(self):
        status, rwnd = self.r.on_packet_arrived(100, b"abcd")

        self.assertEqual(status, "ACCEPT")
        self.assertEqual(rwnd, 6)
        self.assertEqual(self.r.get_ack(), 104)
        self.assertEqual(self.r.read_stream(), b"abcd")
        self.assertEqual(self.r.get_rwnd(), 10)

    def test_03_out_of_order(self):
        status, rwnd = self.r.on_packet_arrived(104, b"ef")

        self.assertEqual(status, "ACCEPT")
        self.assertEqual(rwnd, 8)
        self.assertEqual(self.r.get_ack(), 100)
        self.assertEqual(self.r.read_stream(), b"")

    def test_04_fill_missing_gap(self):
        self.r.on_packet_arrived(104, b"ef")
        self.r.on_packet_arrived(100, b"ab")

        self.assertEqual(self.r.get_ack(), 102)

        self.r.on_packet_arrived(102, b"cd")

        self.assertEqual(self.r.get_ack(), 106)
        self.assertEqual(self.r.read_stream(), b"abcdef")

    def test_05_duplicate(self):
        self.r.on_packet_arrived(100, b"abcd")

        status, rwnd = self.r.on_packet_arrived(100, b"abcd")

        self.assertEqual(status, "DUPLICATE")
        self.assertEqual(rwnd, 6)
        self.assertEqual(len(self.r.rcv_buffer), 4)

    def test_06_overlap(self):
        self.r.on_packet_arrived(100, b"abcd")

        status, rwnd = self.r.on_packet_arrived(102, b"cdef")

        self.assertEqual(status, "ACCEPT")
        self.assertEqual(rwnd, 4)
        self.assertEqual(self.r.get_ack(), 106)
        self.assertEqual(self.r.read_stream(), b"abcdef")

    def test_07_old_packet(self):
        self.r.on_packet_arrived(100, b"abcd")
        self.assertEqual(self.r.read_stream(), b"abcd")

        status, rwnd = self.r.on_packet_arrived(100, b"abcd")

        self.assertEqual(status, "DUPLICATE")
        self.assertEqual(rwnd, 10)
        self.assertEqual(self.r.read_stream(), b"")

    def test_08_clip_to_window(self):
        status, rwnd = self.r.on_packet_arrived(
            108, b"wxyz"
        )

        self.assertEqual(status, "ACCEPT")
        self.assertEqual(rwnd, 8)
        self.assertEqual(self.r.get_ack(), 100)

        self.r.on_packet_arrived(100, b"abcdefgh")

        self.assertEqual(self.r.get_ack(), 110)
        self.assertEqual(self.r.read_stream(), b"abcdefghwx")

    def test_09_full_and_reopen(self):
        r = ReceiveBufferManager(8, 100)

        r.on_packet_arrived(100, b"12345678")

        self.assertEqual(r.get_rwnd(), 0)
        self.assertEqual(r.get_ack(), 108)

        status, _ = r.on_packet_arrived(108, b"9")
        self.assertEqual(status, "OUT_OF_WINDOW")

        self.assertEqual(r.read_stream(), b"12345678")
        self.assertEqual(r.get_rwnd(), 8)

        r.on_packet_arrived(108, b"9")
        self.assertEqual(r.get_ack(), 109)
        self.assertEqual(r.read_stream(), b"9")

    def test_10_independent_receivers(self):
        another = ReceiveBufferManager(20, 500)

        self.r.on_packet_arrived(100, b"abc")

        self.assertEqual(self.r.get_ack(), 103)
        self.assertEqual(another.get_ack(), 500)
        self.assertEqual(another.get_rwnd(), 20)

    def test_11_invalid_input(self):
        with self.assertRaises(ValueError):
            self.r.on_packet_arrived(-1, b"abc")

        with self.assertRaises(TypeError):
            self.r.on_packet_arrived(100, "abc")

        with self.assertRaises(ValueError):
            ReceiveBufferManager(0, 100)


if __name__ == "__main__":
    unittest.main()
