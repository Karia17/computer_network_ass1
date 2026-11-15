"""B09.1 - Check handshake and ReceiveBufferManager initialization.

Place this file at test/test_b09_handshake.py and run:
.venv/Scripts/python.exe -m unittest discover -s test -p "test_b09_handshake.py" -v

Uses fake packet queues and socket; does not send real network packets.
"""

import queue
import socket
import struct
import unittest
from unittest.mock import patch

from receiver_support import ReceiverTestCase, receiver_for, key
from streaprous_socket.flow_buffer import ReceiveBufferManager
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket.constant import MSS, RCV_WIN_SIZE


class FakeSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, packet, address):
        self.sent.append((packet, address))
        return len(packet)


class TestB09Handshake(ReceiverTestCase):
    def test_01_handshake_initializes_receiver(self):
        client_ip = "127.0.0.2"
        server_ip = "127.0.0.1"
        client_port = 30000
        server_port = 22239
        client_key = (client_ip, client_port)

        # Client picks its starting sequence number (ISN) = 500.
        # SYN consumes one sequence number, so first data byte has seq=501.
        def client_packet(seq, ack_seq=0, *, syn=0, ack=0):
            tcp = raw.build_tcp_packet(
                client_ip, server_ip, client_port, server_port,
                seq=seq, ack_seq=ack_seq, syn=syn, ack=ack,
            )
            ip = raw.build_ip_header(
                client_ip, server_ip, socket.IPPROTO_TCP, len(tcp)
            )
            return ip + tcp, (client_ip, 0)

        syn_queue = queue.Queue()
        client_queue = queue.Queue()
        syn_queue.put(client_packet(500, syn=1))
        client_queue.put(client_packet(501, ack_seq=2001, ack=1))

        queues = {raw._SYN_KEY: syn_queue, client_key: client_queue}
        sock = FakeSocket()

        with patch.object(raw, "start_packet_dispatcher"):
            with patch.object(raw, "get_packet_queue", side_effect=lambda key: queues[key]):
                with patch.dict(raw.connections, {}, clear=True):
                    with patch.dict(raw.handshake_in_progress, {}, clear=True):
                        session = raw.accept(sock, server_ip, server_port)

                        self.assertEqual(session.state, "ESTABLISHED")
                        self.assertIn(client_key, raw.receive_buffers)
                        self.assertIsInstance(receiver_for(session), ReceiveBufferManager)

                        # Client SYN seq=500 -> next expected byte = 501.
                        self.assertEqual(session.rcv_nxt, 501)
                        self.assertEqual(receiver_for(session).get_ack(), 501)
                        self.assertEqual(receiver_for(session).read_seq, 501)
                        self.assertEqual(receiver_for(session).get_rwnd(), RCV_WIN_SIZE * MSS)
                        self.assertEqual(receiver_for(session).get_advertised_rwnd(), RCV_WIN_SIZE * MSS)

                        # Server SYN seq=2000 -> next server sequence = 2001.
                        self.assertEqual(session.snd_una, 2001)
                        self.assertEqual(session.snd_nxt, 2001)

        # The server should have sent exactly one SYN-ACK packet.
        self.assertEqual(len(sock.sent), 1)
        syn_ack, address = sock.sent[0]
        ihl = (syn_ack[0] & 0x0F) * 4
        fields = struct.unpack("!HHLLBBHHH", syn_ack[ihl:ihl + 20])
        self.assertEqual(fields[2], 2000)  # TCP sequence
        self.assertEqual(fields[3], 501)   # TCP ACK
        self.assertEqual(fields[5] & 0x12, 0x12)  # SYN and ACK flags
        self.assertEqual(address, (client_ip, 0))


if __name__ == "__main__":
    unittest.main()
