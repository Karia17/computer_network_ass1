"""B05 support: preserve readable data at EOF and release receiver memory."""
from unittest.mock import patch

from streaprous_socket import streaprous_raw_connection as raw
from flow_receive_support import EstablishedReceiverTest


class TestReceiverLifecycle(EstablishedReceiverTest):
    def test_fin_waits_for_missing_bytes(self):
        self.assertEqual(self.receive([
            self.packet(104, flags=0x11), self.packet(100, b"abcd"),
        ]), b"abcd")
        self.assertEqual(self.sock.ack_windows()[0], (100, 8))
        self.assertEqual(self.sock.ack_windows()[-1], (105, 0))
        self.assertTrue(self.receiver.fin_received)

    def test_payload_with_fin_is_delivered_before_eof(self):
        self.assertEqual(self.receive([self.packet(100, b"abc", flags=0x11)]), b"abc")
        with patch.object(raw, "get_packet_queue") as lookup:
            self.assertEqual(raw.run_conn_recv(self.sock, self.conn), b"")
            lookup.assert_not_called()
        self.assertIn(self.key, raw.connections)
        self.assertIs(raw.receive_buffers[self.key], self.receiver)

    def test_valid_rst_discards_unread_bytes(self):
        self.receiver.on_packet_arrived(104, b"ef")
        with patch.object(raw, "remove_packet_queue") as remove:
            self.assertEqual(self.receive([self.packet(100, flags=0x14)]), b"")
            remove.assert_called_once_with(self.key)
        self.assertNotIn(self.key, raw.connections)
        self.assertNotIn(self.key, raw.receive_buffers)
        self.assertEqual(self.receiver.rcv_buffer, {})

    def test_local_close_discards_receiver_and_removes_queue(self):
        self.receiver.on_packet_arrived(104, b"ef")
        with patch.object(raw, "remove_packet_queue") as remove:
            raw.close_connection(self.sock, self.conn)
            remove.assert_called_once_with(self.key)
        self.assertNotIn(self.key, raw.receive_buffers)
        self.assertNotIn(self.key, raw.connections)
        self.assertEqual(self.receiver.rcv_buffer, {})

    def test_close_all_discards_every_receiver(self):
        other, other_receiver = self.connect(port=30001, initial_seq=500)
        self.receiver.on_packet_arrived(104, b"ef")
        other_receiver.on_packet_arrived(504, b"EF")
        with patch.object(raw, "remove_packet_queue") as remove:
            raw.close_all_connections()
        self.assertEqual(raw.connections, {})
        self.assertEqual(raw.receive_buffers, {})
        self.assertEqual(self.receiver.rcv_buffer, {})
        self.assertEqual(other_receiver.rcv_buffer, {})
        self.assertEqual({call.args[0] for call in remove.call_args_list}, {
            self.key, (other.client_ip, other.client_port),
        })
