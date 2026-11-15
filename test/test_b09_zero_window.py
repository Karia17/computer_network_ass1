"""B09.3 - Fake-socket integration tests for receiver zero-window flow control.

Place in test/test_b09_zero_window.py and run from the repository root:
    python -m unittest discover -s test -p "test_b09_zero_window.py" -v

Requires B06-B08 changes in the local repository, including:
  - conn_struct plus the separate raw.receive_buffers table
  - ReceiveBufferManager.get_advertised_rwnd()
  - build_tcp_packet(window=...)
  - B04 reads contiguous bytes before sending one ACK with the updated window.

This test uses synthetic packets with payload checksums; it does not exercise
live raw sockets or peer-side retransmission/persist behavior.
"""

import queue
import socket
import struct
import time
import unittest
from unittest.mock import patch

from receiver_support import ReceiverTestCase, receiver_for, key
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager, SendBufferManager
from receiver_support import payload_checksum


def decode_ack_window(ip_packet):
    """Read TCP ACK number and 16-bit window from an IPv4+TCP packet."""
    ihl = (ip_packet[0] & 0x0F) * 4
    tcp_header = ip_packet[ihl:ihl + 20]
    fields = struct.unpack("!HHLLBBHHH", tcp_header)
    return fields[3], fields[6]


class FakeSocket:
    def __init__(self, drop_open_update=False):
        self.attempted = []
        self.delivered = []
        self.drop_open_update = drop_open_update

    def sendto(self, packet, address):
        record = (decode_ack_window(packet), address)
        self.attempted.append(record)

        # Simulate loss of ACK=104, window=4 after a zero-window ACK.
        if self.drop_open_update and record[0] == (104, 4):
            return len(packet)  # Network drops packet; sendto still 'succeeds'.

        self.delivered.append(record)
        return len(packet)

    def attempted_windows(self):
        return [info for info, _ in self.attempted]

    def delivered_windows(self):
        return [info for info, _ in self.delivered]


class FiniteQueue(queue.Queue):
    """Prevent indefinite hanging when expected receive data never arrives."""
    def get(self, block=True, timeout=None):
        try:
            return super().get(block=False)
        except queue.Empty as exc:
            raise RuntimeError("B09.3 test packet queue exhausted") from exc


class TestB09ZeroWindow(ReceiverTestCase):
    def setUp(self):
        super().setUp()
        self.client_ip = "127.0.0.2"
        self.server_ip = "127.0.0.1"
        self.client_port = 30000
        self.server_port = 22239
        self.client_key = (self.client_ip, self.client_port)
        self.incoming = FiniteQueue()
        self.sock = FakeSocket()

    def new_session(self, capacity=4, initial_seq=100):
        receiver = ReceiveBufferManager(capacity, initial_seq)
        self.receiver = receiver
        session = raw.conn_struct(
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
        raw.receive_buffers[self.client_key] = receiver
        return session

    def add_segment(self, seq, payload):
        # Include the payload in the checksum, as a real client would.
        tcp = raw.build_tcp_packet(
            self.client_ip, self.server_ip,
            self.client_port, self.server_port,
            seq=seq, ack_seq=2001, ack=1,
        )
        tcp = payload_checksum(tcp, self.client_ip, self.server_ip, payload)
        ip = raw.build_ip_header(
            self.client_ip, self.server_ip,
            socket.IPPROTO_TCP, len(tcp) + len(payload),
        )
        self.incoming.put((ip + tcp + payload, (self.client_ip, 0)))

    def run_receives(self, session, calls=1):
        with patch.object(raw, "get_packet_queue", return_value=self.incoming):
            with patch.dict(raw.connections, {self.client_key: session}, clear=True):
                results = [raw.run_conn_recv(self.sock, session) for _ in range(calls)]
                state = raw.connections[self.client_key]
                self.assertIs(receiver_for(state), self.receiver)
                self.assertEqual(state.rcv_nxt, receiver_for(session).get_ack())
                return results

    def test_01_full_segment_is_read_before_advertising_reopened_window(self):
        session = self.new_session(capacity=4)
        self.add_segment(100, b"abcd")

        results = self.run_receives(session)

        self.assertEqual(results, [b"abcd"])
        self.assertEqual(self.sock.attempted_windows(), [(104, 4)])
        self.assertEqual(receiver_for(session).get_ack(), 104)
        self.assertEqual(receiver_for(session).get_rwnd(), 4)
        self.assertEqual(receiver_for(session).get_advertised_rwnd(), 4)

    def test_02_gap_filled_when_buffer_already_has_later_bytes(self):
        session = self.new_session(capacity=4)
        self.add_segment(102, b"cd")  # Out of order; app cannot read yet.
        self.add_segment(100, b"ab")  # Fill the gap, now buffer is full.

        results = self.run_receives(session)

        self.assertEqual(results, [b"abcd"])
        self.assertEqual(self.sock.attempted_windows(), [
            (100, 4),  # Gap remains; advertised right edge stays 104.
            (104, 4),  # App read and released 4 bytes.
        ])

    def test_03_reopen_allows_more_bytes_on_next_receive(self):
        session = self.new_session(capacity=4)
        self.add_segment(100, b"ab")
        self.add_segment(102, b"cd")

        results = self.run_receives(session, calls=2)

        self.assertEqual(results, [b"ab", b"cd"])
        self.assertEqual(self.sock.attempted_windows(), [
            (102, 4),
            (104, 4),
        ])
        self.assertEqual(receiver_for(session).get_rwnd(), 4)

    def test_04_lost_window_update_exposes_recovery_gap(self):
        """Demonstrate risk; not a claim that lost updates are recovered."""
        self.sock = FakeSocket(drop_open_update=True)
        session = self.new_session(capacity=4)
        self.add_segment(100, b"abcd")

        self.assertEqual(self.run_receives(session), [b"abcd"])

        self.assertEqual(self.sock.attempted_windows(), [(104, 4)])
        self.assertEqual(self.sock.delivered_windows(), [])
        self.assertEqual(receiver_for(session).get_advertised_rwnd(), 4)
        # The only ACK advertising the reopened window was lost. Recovery requires
        # reliable window-update retry or a sender-side zero-window probe.

    def test_05_sender_buffer_obeys_zero_window_update(self):
        """Unit-level sender contract; run_conn_send() is NOT tested here."""
        sender = SendBufferManager(
            initial_seq=2001, mss=2, max_segments=4, rwnd=4
        )
        self.assertEqual(sender.push_data(b"abcd"), 4)
        self.assertTrue(sender.can_send(cwnd=8))
        self.assertEqual(sender.get_next_packet_to_send(now=0), (2001, b"ab"))

        sender.on_ack_received(ack_seq=2001, rcv_rwnd=0)
        self.assertFalse(sender.can_send(cwnd=8))

        sender.on_ack_received(ack_seq=2001, rcv_rwnd=4)
        self.assertTrue(sender.can_send(cwnd=8))


if __name__ == "__main__":
    unittest.main()
