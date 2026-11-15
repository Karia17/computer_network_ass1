"""Fixtures for established connections; no handshake or real network needed."""
import struct
import socket
import time
import unittest
from unittest.mock import patch

from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.flow_buffer import ReceiveBufferManager


class PacketQueue:
    def __init__(self, packets):
        self.packets = list(packets)
        self.exhausted = 0

    def get(self, timeout=None):
        if not self.packets:
            self.exhausted += 1
            raise RuntimeError("Receiver waited after all test packets were consumed")
        return self.packets.pop(0)


class CaptureSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, data, address):
        self.sent.append((data, address))
        return len(data)

    def ack_windows(self):
        values = []
        for data, _ in self.sent:
            ihl = (data[0] & 15) * 4
            fields = struct.unpack("!HHLLBBHHH", data[ihl:ihl + 20])
            if fields[5] & 0x10:
                values.append((fields[3], fields[6]))
        return values


class EstablishedReceiverTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(raw.connections, {}, clear=True))
        self.enterContext(patch.dict(raw.receive_buffers, {}, clear=True))
        self.sock = CaptureSocket()
        self.conn, self.receiver = self.connect()
        self.key = (self.conn.client_ip, self.conn.client_port)

    def connect(self, port=30000, capacity=8, initial_seq=100):
        receiver = ReceiveBufferManager(capacity, initial_seq)
        conn = raw.conn_struct(
            client_ip="127.0.0.2", client_port=port,
            server_ip="127.0.0.1", server_port=22239,
            state="ESTABLISHED", server_seq=2001, client_seq=initial_seq,
            snd_una=2001, snd_nxt=2001, rcv_nxt=initial_seq,
            expected_final_ack=2001, last_activity=time.time(),
        )
        key = (conn.client_ip, conn.client_port)
        raw.connections[key] = conn
        raw.receive_buffers[key] = receiver
        return conn, receiver

    def packet(self, seq, payload=b"", flags=0x10, conn=None):
        conn = self.conn if conn is None else conn
        header = struct.pack(
            "!HHLLBBHHH", conn.client_port, conn.server_port,
            seq, 2001, 5 << 4, flags, 4096, 0, 0,
        )
        pseudo = socket.inet_aton(conn.client_ip) + socket.inet_aton(conn.server_ip)
        pseudo += struct.pack("!BBH", 0, socket.IPPROTO_TCP, len(header) + len(payload))
        checksum = raw.checksum(pseudo + header + payload)
        tcp = header[:16] + struct.pack("!H", checksum) + header[18:] + payload
        ip = raw.build_ip_header(conn.client_ip, conn.server_ip, socket.IPPROTO_TCP, len(tcp))
        return ip + tcp, (conn.client_ip, 0)

    def receive(self, packets, conn=None):
        incoming = PacketQueue(packets)
        with patch.object(raw, "get_packet_queue", return_value=incoming):
            result = raw.run_conn_recv(self.sock, self.conn if conn is None else conn)
        self.assertEqual(incoming.exhausted, 0, "Receiver swallowed an unexpected queue wait")
        self.assertEqual(incoming.packets, [], "Receiver returned before expected packets were processed")
        return result
