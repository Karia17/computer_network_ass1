"""B10.1: isolated client/server packet exchanges through the real transport."""
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from receiver_support import FakeSocket, FiniteQueue, fields, key, packet, session
from receiver_support import ReceiverTestCase, receiver_for
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket import streaprous_packet_dispatcher as dispatcher
from streaprous_socket.constant import MSS


class TestB10EndToEnd(ReceiverTestCase):
    def handshake(self, final_packets, initial=500):
        sock = FakeSocket()
        sq = FiniteQueue([packet(initial, ack=0, flags=0x02)])
        cq = FiniteQueue(final_packets)
        queues = {raw._SYN_KEY: sq, ("127.0.0.2", 30000): cq}
        self.addCleanup(patch.stopall)
        patch.object(raw, "start_packet_dispatcher").start()
        patch.object(raw, "get_packet_queue", side_effect=lambda k: queues[k]).start()
        patch.dict(raw.connections, {}, clear=True).start()
        patch.dict(raw.handshake_in_progress, {}, clear=True).start()
        conn = raw.accept(sock, "127.0.0.1", 22239)
        self.assertEqual((sq.exhausted, cq.exhausted), (0, 0))
        return sock, conn, cq

    def test_handshake_small_then_multi_mss_then_fin_same_connection(self):
        sock, conn, cq = self.handshake([packet(501)])
        first, large = b"hello", bytes(range(256)) * 17
        seq = 501
        for payload in (first, large):
            chunks = [payload[i:i + MSS] for i in range(0, len(payload), MSS)]
            for chunk in chunks:
                cq.put(packet(seq, chunk))
                seq += len(chunk)
            received = b"".join(raw.run_conn_recv(sock, conn) for _ in chunks)
            self.assertEqual(received, payload)
            self.assertEqual(receiver_for(conn).get_rwnd(), receiver_for(conn).capacity)
            self.assertEqual(raw.connections[key(conn)].rcv_nxt, seq)
        cq.put(packet(seq, flags=0x11))
        self.assertEqual(raw.run_conn_recv(sock, conn), b"")
        self.assertEqual(raw.connections[key(conn)].state, "CLOSE_WAIT")
        self.assertEqual(raw.run_conn_send(sock, conn, b"response"), 8)
        raw.close_connection(sock, conn)
        self.assertNotIn(key(conn), raw.connections)
        self.assertEqual(cq.exhausted, 0)

    def test_final_handshake_ack_payload_is_delivered(self):
        sock, conn, cq = self.handshake([packet(501, b"request")])
        self.assertEqual(raw.run_conn_recv(sock, conn), b"request")
        self.assertEqual(receiver_for(conn).get_ack(), 508)
        self.assertEqual(cq.exhausted, 0)

    def test_final_handshake_ack_payload_fin_is_delivered_before_eof(self):
        sock, conn, cq = self.handshake([packet(501, b"bye", flags=0x11)])
        self.assertEqual(raw.run_conn_recv(sock, conn), b"bye")
        self.assertEqual(raw.run_conn_recv(sock, conn), b"")
        self.assertEqual(receiver_for(conn).get_ack(), 505)
        self.assertEqual(cq.exhausted, 0)

    def test_invalid_final_ack_cannot_set_sender_or_receiver_sequence(self):
        sock, conn, cq = self.handshake([packet(501, ack=9999), packet(501)])
        self.assertEqual(conn.server_seq, 2001)
        self.assertEqual(conn.snd_nxt, 2001)
        self.assertEqual(cq.qsize(), 0)

    def test_invalid_final_sequence_is_ignored(self):
        _, conn, cq = self.handshake([packet(900), packet(501)])
        self.assertEqual(conn.client_seq, 501)
        self.assertEqual(cq.qsize(), 0)

    def test_lost_segment_timeout_retransmission_fills_gap(self):
        from streaprous_socket.flow_buffer import SendBufferManager
        sock, conn, cq = self.handshake([packet(501)])
        sender = SendBufferManager(initial_seq=501, mss=2, rwnd=10)
        sender.push_data(b"abcdef")
        # Drop first segment; later segments plus a duplicate reach receiver.
        packets = [sender.get_next_packet_to_send(now=0) for _ in range(3)]
        for seq, chunk in packets[1:] + packets[1:2]:
            cq.put(packet(seq, chunk))
        seq, chunk = sender.get_timed_out_packets(now=1)[0]
        cq.put(packet(seq, chunk))
        self.assertEqual(raw.run_conn_recv(sock, conn), b"abcdef")
        self.assertEqual(sock.windows()[-1][0], 507)
        self.assertEqual(cq.exhausted, 0)

    def test_real_dispatcher_routes_interleaved_packets_and_stops(self):
        a, b = session(), session(port=30001, initial_seq=900)
        wire = queue.Queue()
        class WireSocket(FakeSocket):
            def settimeout(self, value):
                pass
            def recvfrom(self, size):
                item = wire.get(timeout=3)
                if item is None:
                    raise OSError("Test wire closed")
                return item
        sock = WireSocket()
        with patch.dict(dispatcher._packet_queues, {}, clear=True), patch.dict(raw.connections, {key(a): a, key(b): b}, clear=True):
            dispatcher.get_packet_queue(key(a))
            bq = dispatcher.get_packet_queue(key(b))
            received = []
            done = threading.Event()
            original = bq.put_nowait
            def route_done(item):
                original(item)
                done.set()
            with patch.object(bq, "put_nowait", side_effect=route_done):
                dispatcher.start_packet_dispatcher(sock, 22239)
                try:
                    wire.put(packet(102, b"cd"))
                    wire.put(packet(100, b"ab"))
                    wire.put(packet(900, b"EF", port=30001))
                    self.assertTrue(done.wait(3), "Dispatcher failed to route packets")
                    received = [raw.run_conn_recv(sock, a), raw.run_conn_recv(sock, b)]
                finally:
                    wire.put(None)
                    dispatcher.stop_packet_dispatcher()
            self.assertFalse(dispatcher._packet_dispatcher_thread.is_alive())
            self.assertEqual(received, [b"abcd", b"EF"])

    @unittest.skipUnless(sys.platform.startswith("linux") and os.environ.get("STREAPROUS_LIVE_RAW") == "1",
                         "Live raw TCP needs opt-in STREAPROUS_LIVE_RAW=1 on a prepared Linux/WSL network")
    def test_live_raw_client_server(self):
        script = str(Path(__file__).with_name("live_receiver_smoke.py"))
        server = subprocess.Popen([sys.executable, "-u", script, "server"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        ready = threading.Event()
        first_line = []
        def read_ready():
            first_line.append(server.stdout.readline())
            ready.set()
        threading.Thread(target=read_ready, daemon=True).start()
        try:
            self.assertTrue(ready.wait(5), "Raw server did not start")
            # create_raw_socket logs once before the READY line.
            self.assertIn("Create raw socket", first_line[0])
            result = subprocess.run([sys.executable, script, "client"], capture_output=True, text=True, timeout=15)
            output, _ = server.communicate(timeout=5)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr + output)
            self.assertEqual(server.returncode, 0, output)
        finally:
            if server.poll() is None:
                server.kill()
                server.communicate(timeout=3)


if __name__ == "__main__":
    unittest.main()
