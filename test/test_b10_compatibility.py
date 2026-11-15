"""B10.2 sender contracts; expectedFailure marks unresolved team blockers.

The live transport sender is intentionally NOT replaced with a test sender.
Passing helper-level contracts do not imply run_conn_send integrates them.
"""
import unittest
from unittest.mock import patch

from receiver_support import FakeSocket, FiniteQueue, fields, key, packet, session
from receiver_support import ReceiverTestCase, receiver_for
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.constant import MSS, RCV_WIN_SIZE
from streaprous_socket.flow_buffer import ReceiveBufferManager, SendBufferManager


class TestB10Compatibility(ReceiverTestCase):
    def test_byte_sequence_cumulative_ack_partial_segment_and_duplicate(self):
        sender = SendBufferManager(initial_seq=100, mss=4, rwnd=8)
        receiver = ReceiveBufferManager(8, 100)
        sender.push_data(b"abcdefgh")
        first = sender.get_next_packet_to_send(now=0)
        second = sender.get_next_packet_to_send(now=0)
        receiver.on_packet_arrived(*second)
        self.assertEqual(receiver.get_ack(), 100)
        receiver.on_packet_arrived(*second)
        self.assertEqual(receiver.get_rwnd(), 4)
        receiver.on_packet_arrived(*first)
        sender.on_ack_received(receiver.get_ack(), receiver.get_advertised_rwnd())
        self.assertEqual((sender.snd_base, sender.InFlight), (108, 0))
        self.assertEqual(sender.send_buffer, {})
        self.assertEqual(receiver.read_stream(), b"abcdefgh")
        self.assertEqual(receiver.read_stream(), b"")

    def test_rwnd_and_cwnd_use_bytes_and_both_limit_sender_helper(self):
        sender = SendBufferManager(initial_seq=100, mss=MSS, rwnd=2 * MSS)
        sender.push_data(b"x" * (2 * MSS))
        self.assertFalse(sender.can_send(cwnd=MSS - 1))
        self.assertTrue(sender.can_send(cwnd=MSS))
        sender.get_next_packet_to_send(now=0)
        self.assertFalse(sender.can_send(cwnd=MSS))
        self.assertTrue(sender.can_send(cwnd=2 * MSS))
        sender.on_ack_received(100, 0)
        self.assertFalse(sender.can_send(cwnd=100 * MSS))

    def test_window_reopens_sender_helper_after_zero(self):
        sender = SendBufferManager(initial_seq=100, mss=2, rwnd=0)
        sender.push_data(b"ab")
        self.assertFalse(sender.can_send(cwnd=100))
        sender.on_ack_received(100, 4)
        self.assertTrue(sender.can_send(cwnd=100))

    def test_partial_cumulative_ack_retains_suffix(self):
        sender = SendBufferManager(initial_seq=100, mss=4, rwnd=10)
        sender.push_data(b"abcd")
        sender.get_next_packet_to_send(now=0)
        sender.on_ack_received(102, 10)
        self.assertEqual(sender.get_retransmission(102, now=1), (102, b"cd"))
        self.assertEqual(sender.InFlight, 2)

    def test_receive_updates_preserve_sender_fields(self):
        conn = session()._replace(snd_una=1990, snd_nxt=2050, server_seq=2050)
        incoming = FiniteQueue([packet(100, b"ok", ack=2040)])
        with patch.dict(raw.connections, {key(conn): conn}, clear=True), patch.object(raw, "get_packet_queue", return_value=incoming):
            self.assertEqual(raw.run_conn_recv(FakeSocket(), conn), b"ok")
            current = raw.connections[key(conn)]
            self.assertEqual((current.snd_una, current.snd_nxt, current.server_seq), (1990, 2050, 2050))
            self.assertEqual(current.rcv_nxt, 102)
        self.assertEqual(incoming.exhausted, 0)

    def test_data_send_advertises_local_window_and_keeps_sequence_aliases(self):
        conn, sock = session(), FakeSocket()
        receiver_for(conn).on_packet_arrived(100, b"abcd")
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            self.assertEqual(raw.run_conn_send(sock, conn, b"ok"), 2)
            self.assertEqual(raw.run_conn_send(sock, conn, b"more"), 4)
            current = raw.connections[key(conn)]
            self.assertEqual((current.snd_una, current.snd_nxt, current.server_seq), (2001, 2007, 2007))
        self.assertEqual([fields(p)[2] for p, _ in sock.sent], [2001, 2003])
        self.assertEqual(sock.windows(), [(104, 6), (104, 6)])

    def test_constants_have_consistent_units(self):
        self.assertEqual(MSS, 1024)
        self.assertEqual(RCV_WIN_SIZE * MSS, 32768)
        self.assertLessEqual(RCV_WIN_SIZE * MSS, 65535)
        sender = SendBufferManager(mss=MSS, max_segments=32)
        sender.push_data(b"x" * (MSS + 1))
        self.assertEqual([len(entry["payload"]) for entry in sender.send_buffer.values()], [MSS, 1])

    def test_lost_window_update_recovered_when_peer_supplies_probe(self):
        conn = session(capacity=4)
        sock = FakeSocket()
        incoming = FiniteQueue([packet(100, b"abcd")])
        dropped = []
        real_send = sock.sendto
        def drop_update(data, address):
            if (fields(data)[3], fields(data)[6]) == (104, 4) and not dropped:
                dropped.append(data)
                return len(data)
            return real_send(data, address)
        with patch.dict(raw.connections, {key(conn): conn}, clear=True), patch.object(raw, "get_packet_queue", return_value=incoming), patch.object(sock, "sendto", side_effect=drop_update):
            self.assertEqual(raw.run_conn_recv(sock, conn), b"abcd")
            self.assertEqual(sock.windows(), [])
            self.assertEqual(len(dropped), 1)
            # A peer's retransmission/probe recovers the advertised window.
            incoming.put(packet(103, b"d"))
            incoming.put(packet(104, b"e"))
            self.assertEqual(raw.run_conn_recv(sock, conn), b"e")
        self.assertIn((104, 4), sock.windows())
        self.assertEqual(incoming.exhausted, 0)

    def test_empty_old_sequence_probe_receives_current_window(self):
        conn, sock = session(capacity=4), FakeSocket()
        incoming = FiniteQueue([packet(99), packet(100, b"ok")])
        with patch.dict(raw.connections, {key(conn): conn}, clear=True), patch.object(raw, "get_packet_queue", return_value=incoming):
            self.assertEqual(raw.run_conn_recv(sock, conn), b"ok")
        self.assertEqual(sock.windows()[0], (100, 4))
        self.assertEqual(incoming.exhausted, 0)

    @unittest.expectedFailure
    def test_blocker_live_sender_must_obey_peer_zero_window(self):
        conn, sock = session(), FakeSocket()
        incoming = FiniteQueue([packet(100, window=0), packet(100, b"request", window=0)])
        with patch.dict(raw.connections, {key(conn): conn}, clear=True), patch.object(raw, "get_packet_queue", return_value=incoming):
            self.assertEqual(raw.run_conn_recv(sock, conn), b"request")
            before = len(sock.sent)
            raw.run_conn_send(sock, conn, b"response")
            self.assertEqual(len(sock.sent), before, "run_conn_send transmits despite peer rwnd=0")

    @unittest.expectedFailure
    def test_blocker_live_sender_must_process_cumulative_ack(self):
        conn, sock = session(), FakeSocket()
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            raw.run_conn_send(sock, conn, b"response")
            incoming = FiniteQueue([packet(100, ack=2009), packet(100, b"request", ack=2009)])
            with patch.object(raw, "get_packet_queue", return_value=incoming):
                self.assertEqual(raw.run_conn_recv(sock, conn), b"request")
            self.assertEqual(raw.connections[key(conn)].snd_una, 2009,
                             "Transport ACK processing is not connected to SendBufferManager")

    @unittest.expectedFailure
    def test_blocker_live_sender_must_segment_payload_at_mss(self):
        conn, sock = session(), FakeSocket()
        with patch.dict(raw.connections, {key(conn): conn}, clear=True):
            raw.run_conn_send(sock, conn, b"x" * (2 * MSS + 3))
        sizes = [len(data) - 40 for data, _ in sock.sent]
        self.assertTrue(all(size <= MSS for size in sizes), sizes)


if __name__ == "__main__":
    unittest.main()
