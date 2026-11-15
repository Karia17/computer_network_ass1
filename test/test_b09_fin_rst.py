"""B09.4 - FIN/RST integration tests for the receive path of StreapRous.

Run from the repository root:
    .venv\\Scripts\\python.exe -m unittest discover -s test -p "test_b09_fin_rst.py" -v

These are specification tests. Do not change assertions just to get green tests.
This suite assumes the B06-B08 connection/receiver interfaces already exist.

Uses in-memory packet queues and a fake outgoing socket (no raw socket needed).
Creates TCP payload checksums correctly, but does not prove full TCP compliance.
"""

import queue
import socket
import struct
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from receiver_support import ReceiverTestCase, receiver_for, key
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager


class FakeSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, packet, address):
        self.sent.append((packet, address))
        return len(packet)

    def ack_numbers(self):
        result = []
        for ip_packet, _ in self.sent:
            ihl = (ip_packet[0] & 0x0F) * 4
            fields = struct.unpack("!HHLLBBHHH", ip_packet[ihl:ihl + 20])
            if fields[5] & 0x10:  # ACK flag
                result.append(fields[3])
        return result


class FiniteQueue(queue.Queue):
    """Detect unexpected waits; the production receive function may swallow them."""
    def __init__(self):
        super().__init__()
        self.exhausted = 0

    def get(self, block=True, timeout=None):
        try:
            return super().get(block=False)
        except queue.Empty as exc:
            self.exhausted += 1
            raise RuntimeError("Test queue exhausted before expected return") from exc


class TestB09FinRst(ReceiverTestCase):
    def setUp(self):
        super().setUp()
        self.client_ip = "127.0.0.2"
        self.server_ip = "127.0.0.1"
        self.client_port = 30000
        self.server_port = 22239
        self.key = (self.client_ip, self.client_port)
        self.incoming = FiniteQueue()
        self.sock = FakeSocket()
        self.receiver = ReceiveBufferManager(capacity=10, initial_seq=100)
        raw.receive_buffers[self.key] = self.receiver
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

    def add_segment(self, seq, payload=b"", *, fin=False, rst=False):
        """Create an IPv4/TCP packet with a valid checksum and put it on queue."""
        flags = 0x10  # ACK
        if fin:
            flags |= 0x01
        if rst:
            flags |= 0x04

        header_without_checksum = struct.pack(
            "!HHLLBBHHH",
            self.client_port, self.server_port,
            seq, 2001, 5 << 4, flags, 4096, 0, 0,
        )
        tcp_len = len(header_without_checksum) + len(payload)
        pseudo = struct.pack(
            "!4s4sBBH",
            socket.inet_aton(self.client_ip),
            socket.inet_aton(self.server_ip),
            0, socket.IPPROTO_TCP, tcp_len,
        )
        tcp_checksum = raw.checksum(pseudo + header_without_checksum + payload)
        tcp_header = struct.pack(
            "!HHLLBBHHH",
            self.client_port, self.server_port,
            seq, 2001, 5 << 4, flags, 4096, tcp_checksum, 0,
        )
        ip_header = raw.build_ip_header(
            self.client_ip, self.server_ip,
            socket.IPPROTO_TCP, len(tcp_header) + len(payload),
        )
        self.incoming.put((ip_header + tcp_header + payload, (self.client_ip, 0)))

    @contextmanager
    def connected(self):
        with patch.object(raw, "get_packet_queue", return_value=self.incoming):
            with patch.object(raw, "remove_packet_queue") as remove_queue:
                with patch.dict(raw.connections, {self.key: self.session}, clear=True):
                    yield remove_queue

    def test_01_in_order_fin_is_acked_and_connection_half_closes(self):
        self.add_segment(100, fin=True)

        with self.connected() as removed:
            result = raw.run_conn_recv(self.sock, self.session)
            self.assertEqual(result, b"")  # EOF: no pending application data
            self.assertEqual(raw.connections[self.key].state, "CLOSE_WAIT")
            self.assertIs(receiver_for(raw.connections[self.key]), self.receiver)
            self.assertEqual(self.receiver.get_ack(), 101)
            removed.assert_not_called()  # FIN is a half-close, not full teardown

        self.assertEqual(self.sock.ack_numbers()[-1], 101)
        self.assertEqual(self.incoming.exhausted, 0)

    def test_02_fin_with_payload_delivers_data_before_eof(self):
        # The FIN occupies seq=103, after 3 bytes at 100, 101, 102.
        self.add_segment(100, b"abc", fin=True)

        with self.connected() as removed:
            first = raw.run_conn_recv(self.sock, self.session)
            self.assertEqual(first, b"abc")
            self.assertEqual(raw.connections[self.key].state, "CLOSE_WAIT")
            self.assertEqual(self.receiver.get_ack(), 104)

            second = raw.run_conn_recv(self.sock, self.session)
            self.assertEqual(second, b"")
            removed.assert_not_called()

        self.assertEqual(self.sock.ack_numbers()[-1], 104)
        self.assertEqual(self.incoming.exhausted, 0)

    def test_03_out_of_order_fin_must_wait_for_missing_bytes(self):
        # FIN at 104 arrives first, but seq=100..103 are missing.
        self.add_segment(104, fin=True)
        self.add_segment(100, b"abcd")

        with self.connected():
            data = raw.run_conn_recv(self.sock, self.session)
            self.assertEqual(data, b"abcd")
            self.assertEqual(raw.connections[self.key].state, "CLOSE_WAIT")
            self.assertEqual(self.receiver.get_ack(), 105)

        self.assertEqual(self.sock.ack_numbers()[0], 100)
        self.assertEqual(self.sock.ack_numbers()[-1], 105)
        self.assertEqual(self.incoming.exhausted, 0)

    def test_04_far_out_of_window_fin_must_not_close(self):
        self.add_segment(115, fin=True)  # Window initially covers 100..109.
        self.add_segment(100, b"ab")

        with self.connected():
            data = raw.run_conn_recv(self.sock, self.session)
            self.assertEqual(data, b"ab")
            self.assertEqual(raw.connections[self.key].state, "ESTABLISHED")
            self.assertEqual(self.receiver.get_ack(), 102)

        self.assertEqual(self.sock.ack_numbers()[0], 100)
        self.assertEqual(self.sock.ack_numbers()[-1], 102)
        self.assertEqual(self.incoming.exhausted, 0)

    def test_05_rst_terminates_connection_without_ack(self):
        self.add_segment(100, rst=True)

        with self.connected() as removed:
            result = raw.run_conn_recv(self.sock, self.session)
            self.assertEqual(result, b"")  # Existing API also uses b'' for RST
            self.assertNotIn(self.key, raw.connections)
            self.assertNotIn(self.key, raw.receive_buffers)
            removed.assert_called_once_with(self.key)

        self.assertEqual(self.sock.ack_numbers(), [])
        self.assertEqual(self.incoming.exhausted, 0)

    def test_06_rst_after_out_of_order_data_drops_connection(self):
        self.add_segment(102, b"cd")  # Out of order: no app bytes yet.
        self.add_segment(100, rst=True)

        with self.connected() as removed:
            result = raw.run_conn_recv(self.sock, self.session)
            self.assertEqual(result, b"")
            self.assertNotIn(self.key, raw.connections)
            self.assertNotIn(self.key, raw.receive_buffers)
            removed.assert_called_once_with(self.key)

        # ACK 100 is for the earlier out-of-order data, not for the RST.
        self.assertEqual(self.sock.ack_numbers(), [100])
        self.assertEqual(self.incoming.exhausted, 0)

    def test_07_half_closed_connection_can_still_send_response(self):
        self.add_segment(100, b"abc", fin=True)
        with self.connected() as removed:
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"abc")
            self.assertEqual(raw.run_conn_send(self.sock, self.session, b"ok"), 2)
            self.assertEqual(raw.connections[self.key].state, "CLOSE_WAIT")
            removed.assert_not_called()
        self.assertEqual(self.sock.ack_numbers()[-1], 104)

    def test_08_local_close_sends_fin_and_cleans_resources(self):
        self.receiver.on_packet_arrived(102, b"cd")
        with self.connected() as removed:
            raw.close_connection(self.sock, self.session)
            self.assertNotIn(self.key, raw.connections)
            self.assertNotIn(self.key, raw.receive_buffers)
            self.assertEqual(self.receiver.rcv_buffer, {})
            removed.assert_called_once_with(self.key)
        packet, _ = self.sock.sent[-1]
        fields = struct.unpack("!HHLLBBHHH", packet[20:40])
        self.assertEqual(fields[5], 0x11)  # FIN + ACK
        self.assertEqual(fields[3], 100)
        self.assertEqual(fields[6], 10)

    def test_09_local_close_cleans_up_even_if_send_fails(self):
        self.receiver.on_packet_arrived(102, b"cd")
        with self.connected() as removed:
            with patch.object(self.sock, "sendto", side_effect=OSError("send failed")):
                with self.assertRaises(OSError):
                    raw.close_connection(self.sock, self.session)
            self.assertNotIn(self.key, raw.connections)
            self.assertNotIn(self.key, raw.receive_buffers)
            self.assertEqual(self.receiver.rcv_buffer, {})
            removed.assert_called_once_with(self.key)

    def test_10_close_all_removes_every_connection_queue(self):
        another = self.session._replace(
            client_port=30001,
        )
        another_receiver = ReceiveBufferManager(10, 100)
        raw.receive_buffers[key(another)] = another_receiver
        another_receiver.on_packet_arrived(102, b"cd")
        another_key = (another.client_ip, another.client_port)
        with self.connected() as removed:
            raw.connections[another_key] = another
            raw.close_all_connections()
            self.assertEqual(raw.connections, {})
            self.assertEqual(raw.receive_buffers, {})
            self.assertEqual(another_receiver.rcv_buffer, {})
            self.assertEqual(removed.call_count, 2)
            self.assertEqual({call.args[0] for call in removed.call_args_list},
                             {self.key, another_key})

    def test_11_repeated_local_close_sends_fin_only_once(self):
        with self.connected():
            raw.close_connection(self.sock, self.session)
            raw.close_connection(self.sock, self.session)
        self.assertEqual(len(self.sock.sent), 1)

    def test_12_rst_takes_priority_over_fin_and_payload(self):
        self.add_segment(100, b"abc", rst=True, fin=True)
        with self.connected() as removed:
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"")
            self.assertNotIn(self.key, raw.connections)
            self.assertNotIn(self.key, raw.receive_buffers)
            self.assertEqual(self.receiver.rcv_buffer, {})
            removed.assert_called_once_with(self.key)
        self.assertEqual(self.sock.sent, [])

    def test_13_duplicate_pending_fin_does_not_advance_ack_twice(self):
        self.add_segment(104, fin=True)
        self.add_segment(104, fin=True)
        self.add_segment(100, b"abcd")
        with self.connected():
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"abcd")
            self.assertEqual(self.receiver.get_ack(), 105)
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"")
        self.assertEqual(self.sock.ack_numbers(), [100, 100, 105])
        self.assertEqual(self.incoming.exhausted, 0)

    def test_14_closed_connection_does_not_recreate_queue(self):
        with patch.dict(raw.connections, {}, clear=True):
            with patch.object(raw, "get_packet_queue") as get_queue:
                self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"")
                get_queue.assert_not_called()

    def test_15_fin_at_full_window_edge_waits_for_retransmission(self):
        self.add_segment(100, b"0123456789", fin=True)
        self.add_segment(110, fin=True)
        with self.connected():
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"0123456789")
            self.assertEqual(raw.connections[self.key].state, "ESTABLISHED")
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"")
            self.assertEqual(raw.connections[self.key].state, "CLOSE_WAIT")
        # B04 sends one ACK after reading, then ACKs the retransmitted FIN.
        self.assertEqual(self.sock.ack_numbers(), [110, 111])

    def test_16_pending_fin_blocks_data_beyond_end_of_stream(self):
        self.add_segment(104, fin=True)
        self.add_segment(100, b"abcdefgh")
        with self.connected():
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"abcd")
            self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"")
            self.assertEqual(self.receiver.get_ack(), 105)

    def test_17_local_close_unblocks_waiting_receiver(self):
        def close_while_waiting(*args, **kwargs):
            raw.close_connection(self.sock, self.session)
            raise queue.Empty
        with self.connected():
            with patch.object(self.incoming, "get", side_effect=close_while_waiting):
                self.assertEqual(raw.run_conn_recv(self.sock, self.session), b"")


if __name__ == "__main__":
    unittest.main()
