"""B06 - Kiem thu Flow Control Receiver, khong can raw socket/sudo.

Dat file vao test/test_receiver_integration.py va chay:
    python -m unittest discover -s test -p test_receiver_integration.py -v

Yeu cau: da hoan thanh B01-B05 trong streaprous_raw_connection.py.
"""

import socket
import struct
import time
import unittest
from unittest.mock import patch

from receiver_support import ReceiverTestCase, receiver_for, key
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager

CLIENT_IP = "127.0.0.2"
SERVER_IP = "127.0.0.1"
CLIENT_PORT = 50000
SERVER_PORT = 22239


class FakeSocket:
    """Chi ghi nhan cac packet duoc gui, khong mo mang that."""

    def __init__(self):
        self.sent = []

    def sendto(self, packet, address):
        self.sent.append(packet)
        return len(packet)


class FakePacketQueue:
    """Khong cho test treo vo han neu code chua xu ly het packet."""

    def __init__(self):
        self.packets = []

    def put(self, packet):
        self.packets.append((packet, (CLIENT_IP, CLIENT_PORT)))

    def get(self, timeout=None):
        if not self.packets:
            raise RuntimeError("Test queue da het packet; run_conn_recv chua tra ve")
        return self.packets.pop(0)


def make_packet(seq, payload=b"", flags=0x18):
    """Tao IP/TCP packet gia: 0x18=PSH+ACK, 0x11=FIN+ACK, 0x04=RST."""
    tcp_header = struct.pack(
        "!HHLLBBHHH", CLIENT_PORT, SERVER_PORT,
        seq, 2001, 5 << 4, flags, 4096, 0, 0
    )
    ip_header = raw.build_ip_header(
        CLIENT_IP, SERVER_IP, socket.IPPROTO_TCP,
        len(tcp_header) + len(payload)
    )
    return ip_header + tcp_header + payload


def ack_and_window(packet):
    """Doc ACK (4 byte) va Window (2 byte) tu TCP header server gui."""
    ip_header_len = (packet[0] & 0x0F) * 4
    tcp = packet[ip_header_len:]
    ack = struct.unpack("!L", tcp[8:12])[0]
    window = struct.unpack("!H", tcp[14:16])[0]
    return ack, window


class TestReceiverIntegration(ReceiverTestCase):
    def setUp(self):
        super().setUp()
        self.assertTrue(
            hasattr(raw, "receive_buffers"),
            "Chua khai bao receive_buffers trong raw_connection.py (B02)"
        )
        self.key = (CLIENT_IP, CLIENT_PORT)
        self.sock = FakeSocket()
        self.packets = FakePacketQueue()
        self.receiver = ReceiveBufferManager(capacity=16, initial_seq=100)
        self.conn = raw.conn_struct(
            client_ip=CLIENT_IP, client_port=CLIENT_PORT,
            server_ip=SERVER_IP, server_port=SERVER_PORT,
            state="ESTABLISHED", server_seq=2001, client_seq=100,
            snd_una=2001, snd_nxt=2001, rcv_nxt=100,
            expected_final_ack=2001, last_activity=time.time()
        )
        with raw.connections_lock:
            raw.connections[self.key] = self.conn
            raw.receive_buffers[self.key] = self.receiver

    def tearDown(self):
        with raw.connections_lock:
            raw.connections.pop(self.key, None)
            raw.receive_buffers.pop(self.key, None)

    def add_packet(self, seq, payload=b"", flags=0x18):
        self.packets.put(make_packet(seq, payload, flags))

    def recv(self):
        with patch.object(raw, "get_packet_queue", return_value=self.packets), \
             patch.object(raw, "remove_packet_queue"):
            return raw.run_conn_recv(self.sock, self.conn)

    def sent_acks(self):
        return [ack_and_window(packet) for packet in self.sock.sent]

    def test_01_in_order(self):
        self.add_packet(100, b"ABCD")
        self.assertEqual(self.recv(), b"ABCD")
        self.assertEqual(self.sent_acks(), [(104, 16)])
        self.assertEqual(raw.connections[self.key].rcv_nxt, 104)

    def test_02_out_of_order(self):
        self.add_packet(104, b"EFGH")  # Byte 100..103 chua den
        self.add_packet(100, b"ABCD")
        self.assertEqual(self.recv(), b"ABCDEFGH")
        self.assertEqual([ack for ack, _ in self.sent_acks()], [100, 108])
        self.assertEqual(self.sent_acks()[-1][1], 16)

    def test_03_duplicate(self):
        self.add_packet(100, b"ABCD")
        self.assertEqual(self.recv(), b"ABCD")
        self.add_packet(100, b"ABCD")  # Du lieu trung
        self.add_packet(104, b"EF")
        self.assertEqual(self.recv(), b"EF")
        self.assertEqual([ack for ack, _ in self.sent_acks()], [104, 104, 106])

    def test_04_out_of_window(self):
        self.add_packet(200, b"XYZ")  # Ngoai cua so [100, 116)
        self.add_packet(100, b"ABCD")
        self.assertEqual(self.recv(), b"ABCD")
        self.assertEqual([ack for ack, _ in self.sent_acks()], [100, 104])

    def test_05_06_zero_window_and_read(self):
        buffer = ReceiveBufferManager(capacity=8, initial_seq=100)
        buffer.on_packet_arrived(100, b"ABCDEFGH")
        self.assertEqual(buffer.get_rwnd(), 0)
        self.assertEqual(buffer.get_advertised_rwnd(), 0)
        self.assertEqual(buffer.read_stream(), b"ABCDEFGH")
        self.assertEqual(buffer.get_advertised_rwnd(), 8)

    def test_07_fin_before_missing_data(self):
        self.add_packet(108, flags=0x11)  # FIN den truoc
        self.add_packet(104, b"EFGH")
        self.add_packet(100, b"ABCD")
        self.assertEqual(self.recv(), b"ABCDEFGH")
        self.assertEqual([ack for ack, _ in self.sent_acks()], [100, 100, 109])
        self.assertEqual(self.sent_acks()[-1][1], 0)
        self.assertEqual(raw.connections[self.key].state, "CLOSE_WAIT")
        self.assertEqual(self.recv(), b"")  # Lan doc sau: EOF

    def test_08_data_with_fin(self):
        self.add_packet(100, b"ABCD", flags=0x11)
        self.assertEqual(self.recv(), b"ABCD")
        self.assertEqual(self.sent_acks(), [(105, 0)])
        self.assertEqual(self.recv(), b"")

    def test_09_rst_cleanup(self):
        self.receiver.on_packet_arrived(100, b"AB")
        self.add_packet(102, flags=0x04)
        self.assertEqual(self.recv(), b"")
        self.assertNotIn(self.key, raw.connections)
        self.assertNotIn(self.key, raw.receive_buffers)
        self.assertEqual(self.receiver.rcv_buffer, {})

    def test_10_tcp_header_zero_window(self):
        header = raw.build_tcp_packet(
            SERVER_IP, CLIENT_IP, SERVER_PORT, CLIENT_PORT,
            seq=2001, ack_seq=100, ack=1, window=0
        )
        self.assertEqual(struct.unpack("!H", header[14:16])[0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
