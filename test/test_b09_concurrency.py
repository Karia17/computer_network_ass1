"""B09.5: deterministic interleavings, using events/barriers, never sleeps."""
import queue
import threading
import unittest
from unittest.mock import patch

from receiver_support import FakeSocket, FiniteQueue, key, packet, session
from receiver_support import ReceiverTestCase, receiver_for, isolated_test
from streaprous_socket import streaprous_raw_connection as raw
from streaprous_socket import streaprous_packet_dispatcher as dispatcher
from streaprous_socket.flow_buffer import ReceiveBufferManager


class TestB09Concurrency(ReceiverTestCase):
    def setUp(self):
        super().setUp()
        self.a = session(capacity=4)
        self.b = session(port=30001, initial_seq=900, capacity=8)
        self.a_receiver = receiver_for(self.a)
        self.b_receiver = receiver_for(self.b)
        self.sock = FakeSocket()
        self.state = patch.dict(raw.connections, {key(self.a): self.a, key(self.b): self.b}, clear=True)
        self.queues = patch.dict(dispatcher._packet_queues, {}, clear=True)
        self.state.start()
        self.queues.start()
        self.addCleanup(self.state.stop)
        self.addCleanup(self.queues.stop)

    def run_thread(self, function):
        result = []
        errors = []
        def target():
            try:
                result.append(function())
            except BaseException as exc:
                errors.append(exc)
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread, result, errors

    def finish(self, job):
        thread, result, errors = job
        thread.join(3)
        self.assertFalse(thread.is_alive(), "Worker deadlock")
        self.assertEqual(errors, [])
        return result

    def test_interleaved_connections_keep_ack_capacity_and_payload_separate(self):
        aq = FiniteQueue([packet(102, b"cd"), packet(100, b"ab")])
        bq = FiniteQueue([packet(904, b"EF" , port=30001), packet(900, b"ABCD", port=30001)])
        with patch.object(raw, "get_packet_queue", side_effect=lambda k: {key(self.a): aq, key(self.b): bq}[k]):
            gate = threading.Barrier(2)
            def receive(conn):
                gate.wait(3)
                return raw.run_conn_recv(self.sock, conn)
            aj = self.run_thread(lambda: receive(self.a))
            bj = self.run_thread(lambda: receive(self.b))
            self.assertEqual(self.finish(aj), [b"abcd"])
            self.assertEqual(self.finish(bj), [b"ABCDEF"])
        self.assertIsNot(self.a_receiver, self.b_receiver)
        self.assertEqual(self.a_receiver.get_ack(), 104)
        self.assertEqual(self.b_receiver.get_ack(), 906)
        self.assertEqual((self.a_receiver.get_rwnd(), self.b_receiver.get_rwnd()), (4, 8))
        self.assertEqual((aq.exhausted, bq.exhausted), (0, 0))

    def test_close_one_preserves_other_buffer_and_queue(self):
        self.b_receiver.on_packet_arrived(904, b"EF")
        bq = raw.get_packet_queue(key(self.b))
        raw.close_connection(self.sock, self.a)
        self.assertNotIn(key(self.a), raw.connections)
        self.assertIs(raw.get_packet_queue(key(self.b)), bq)
        self.assertEqual(self.b_receiver.get_ack(), 900)
        self.assertEqual(self.b_receiver.get_rwnd(), 6)

    def test_sender_completion_does_not_restore_stale_receiver_state(self):
        aq = FiniteQueue([packet(100, b"ab", flags=0x11)])
        with patch.object(raw, "get_packet_queue", return_value=aq):
            def send_during_receive(*args, **kwargs):
                self.assertEqual(raw.run_conn_recv(self.sock, self.a), b"ab")
                return 2
            with patch.object(raw, "send_tcp_data_segment", side_effect=send_during_receive):
                self.assertEqual(raw.run_conn_send(self.sock, self.a, b"ok"), 2)
        current = raw.connections[key(self.a)]
        self.assertEqual((current.rcv_nxt, current.client_seq, current.state), (103, 103, "CLOSE_WAIT"))
        self.assertEqual(current.server_seq, 2003)

    def test_ack_io_holds_no_global_connection_lock(self):
        entered, release = threading.Event(), threading.Event()
        original = self.sock.sendto
        def blocked_send(data, addr):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("Test failed to release send")
            return original(data, addr)
        aq = FiniteQueue([packet(100, b"ab")])
        with patch.object(raw, "get_packet_queue", return_value=aq), patch.object(self.sock, "sendto", side_effect=blocked_send):
            job = self.run_thread(lambda: raw.run_conn_recv(self.sock, self.a))
            try:
                self.assertTrue(entered.wait(3))
                acquired = raw.connections_lock.acquire(timeout=1)
                self.assertTrue(acquired, "Slow ACK blocked every connection")
                if acquired:
                    raw.connections_lock.release()
            finally:
                release.set()
                self.finish(job)

    def test_receive_queue_creation_is_atomic_with_teardown(self):
        # Reentrant callback emulates close at the exact pre-creation boundary.
        # A second thread needs connections_lock to remove A.
        entered, attempted, finished = threading.Event(), threading.Event(), threading.Event()
        original = raw.get_packet_queue
        def lookup(k):
            entered.set()
            self.assertTrue(attempted.wait(3))
            return original(k)
        def close():
            self.assertTrue(entered.wait(3))
            attempted.set()
            raw.close_connection(self.sock, self.a)
            finished.set()
        job = self.run_thread(close)
        with patch.object(raw, "get_packet_queue", side_effect=lookup):
            # Avoid a real wait while allowing close to run after lookup.
            with patch.object(queue.Queue, "get", side_effect=queue.Empty):
                self.assertEqual(raw.run_conn_recv(self.sock, self.a), b"")
        self.finish(job)
        self.assertTrue(finished.is_set())
        self.assertNotIn(key(self.a), dispatcher._packet_queues)

    def test_old_handle_cannot_close_reused_peer_tuple(self):
        replacement = session(initial_seq=400)
        raw.connections[key(self.a)] = replacement
        q = raw.get_packet_queue(key(replacement))
        raw.close_connection(self.sock, self.a)
        self.assertIs(raw.connections.get(key(replacement)), replacement)
        self.assertIs(dispatcher._packet_queues.get(key(replacement)), q)
        self.assertEqual(self.sock.sent, [])

    def test_old_recv_cannot_process_packet_after_connection_replacement(self):
        replacement = session(initial_seq=400)
        replacement_receiver = receiver_for(replacement)
        raw.receive_buffers[key(self.a)] = self.a_receiver
        class ReplacingQueue:
            def get(inner, **kwargs):
                raw.connections[key(self.a)] = replacement
                raw.receive_buffers[key(replacement)] = replacement_receiver
                return packet(400, b"bad")
        with patch.object(raw, "get_packet_queue", return_value=ReplacingQueue()):
            self.assertEqual(raw.run_conn_recv(self.sock, self.a), b"")
        self.assertEqual(receiver_for(replacement).get_ack(), 400)
        self.assertEqual(self.sock.sent, [])

    def test_timeout_cleans_only_expired_session(self):
        raw.connections[key(self.a)] = self.a._replace(last_activity=0)
        self.a_receiver.on_packet_arrived(102, b"cd")
        aq, bq = raw.get_packet_queue(key(self.a)), raw.get_packet_queue(key(self.b))
        with patch.object(raw.time, "sleep", side_effect=[None, KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                raw.clean_expired_connections(timeout=60)
        self.assertNotIn(key(self.a), raw.connections)
        self.assertNotIn(key(self.a), dispatcher._packet_queues)
        self.assertEqual(self.a_receiver.rcv_buffer, {})
        self.assertIs(dispatcher._packet_queues[key(self.b)], bq)
        self.assertIsNot(aq, bq)

    def test_rst_one_connection_leaves_other_usable(self):
        aq = FiniteQueue([packet(100, flags=0x14)])
        bq = FiniteQueue([packet(900, b"ok", port=30001)])
        with patch.object(raw, "get_packet_queue", side_effect=lambda k: {key(self.a): aq, key(self.b): bq}[k]):
            self.assertEqual(raw.run_conn_recv(self.sock, self.a), b"")
            self.assertEqual(raw.run_conn_recv(self.sock, self.b), b"ok")
        self.assertNotIn(key(self.a), raw.connections)
        self.assertEqual(self.b_receiver.get_ack(), 902)

    def test_buffer_multiple_producers_and_readers_deliver_each_byte_once(self):
        r = ReceiveBufferManager(2048, 100)
        expected = bytes(range(256)) * 4
        gate = threading.Barrier(4)
        outputs = [[], []]
        def produce(offset):
            gate.wait(3)
            for pos in range(offset, len(expected), 2):
                r.on_packet_arrived(100 + pos, expected[pos:pos + 1])
        def consume(index):
            gate.wait(3)
            for _ in range(1024):
                outputs[index].append(r.read_stream())
        jobs = [self.run_thread(lambda: produce(0)), self.run_thread(lambda: produce(1)),
                self.run_thread(lambda: consume(0)), self.run_thread(lambda: consume(1))]
        for job in jobs:
            self.finish(job)
        delivered = b"".join(outputs[0] + outputs[1]) + r.read_stream()
        # Concurrent readers have no defined return order; compare byte counts.
        from collections import Counter
        self.assertEqual(Counter(delivered), Counter(expected))
        self.assertEqual(len(delivered), len(expected))
        self.assertEqual(r.get_ack(), 1124)
        self.assertEqual(r.get_rwnd(), 2048)

    def test_two_readers_cannot_pop_the_same_unread_byte(self):
        r = ReceiveBufferManager(10, 100)
        r.on_packet_arrived(100, b"abcd")
        first_pop, second_attempt = threading.Event(), threading.Event()
        underlying = r.lock
        class ObservedLock:
            def __enter__(inner):
                if threading.current_thread().name == "second-reader":
                    second_attempt.set()
                underlying.acquire()
            def __exit__(inner, *args):
                underlying.release()
        class PausedBuffer(dict):
            def pop(inner, pos):
                value = super().pop(pos)
                if pos == 100:
                    first_pop.set()
                    if not second_attempt.wait(3):
                        raise TimeoutError("Second reader did not attempt access")
                return value
        r.lock = ObservedLock()
        r.rcv_buffer = PausedBuffer(r.rcv_buffer)
        first = self.run_thread(r.read_stream)
        self.assertTrue(first_pop.wait(3))
        results = []
        def second():
            threading.current_thread().name = "second-reader"
            return r.read_stream()
        second_job = self.run_thread(second)
        results.extend(self.finish(first))
        results.extend(self.finish(second_job))
        self.assertEqual(results, [b"abcd", b""])

    def test_concurrent_recv_calls_keep_stream_and_ack_order(self):
        entered, second_started, release = threading.Event(), threading.Event(), threading.Event()
        aq = FiniteQueue([packet(100, b"ab"), packet(102, b"cd")])
        original = self.sock.sendto
        def blocked_first_ack(data, addr):
            if not entered.is_set():
                entered.set()
                if not release.wait(3):
                    raise TimeoutError("ACK was not released")
            return original(data, addr)
        with patch.object(raw, "get_packet_queue", return_value=aq), patch.object(self.sock, "sendto", side_effect=blocked_first_ack):
            first = self.run_thread(lambda: raw.run_conn_recv(self.sock, self.a))
            self.assertTrue(entered.wait(3))
            def receive_second():
                second_started.set()
                return raw.run_conn_recv(self.sock, self.a)
            second = self.run_thread(receive_second)
            try:
                self.assertTrue(second_started.wait(3))
            finally:
                release.set()
            self.assertEqual(self.finish(first), [b"ab"])
            self.assertEqual(self.finish(second), [b"cd"])
        self.assertEqual(self.sock.windows(), [(102, 4), (104, 4)])

    def test_old_handshake_handle_cannot_close_new_handshake(self):
        old = self.a._replace(state="SYN_RCVD")
        new = old._replace(rcv_nxt=400)
        raw.connections[key(old)] = new
        raw.close_connection(self.sock, old)
        self.assertIs(raw.connections.get(key(old)), new)

    def test_two_handshakes_use_distinct_initial_byte_sequences(self):
        sq = FiniteQueue([packet(500, flags=0x02, ack=0),
                          packet(900, flags=0x02, ack=0, port=30001)])
        aq = FiniteQueue([packet(501)])
        bq = FiniteQueue([packet(901, port=30001)])
        queues = {raw._SYN_KEY: sq, key(self.a): aq, key(self.b): bq}
        raw.connections.clear()
        with patch.object(raw, "start_packet_dispatcher"), patch.object(raw, "get_packet_queue", side_effect=lambda k: queues[k]), patch.dict(raw.handshake_in_progress, {}, clear=True):
            a = raw.accept(self.sock, "127.0.0.1", 22239)
            b = raw.accept(self.sock, "127.0.0.1", 22239)
        self.assertIsNot(receiver_for(a), receiver_for(b))
        receiver_for(a).on_packet_arrived(501, b"ab")
        self.assertEqual((receiver_for(a).get_ack(), receiver_for(b).get_ack()), (503, 901))
        self.assertEqual((sq.exhausted, aq.exhausted, bq.exhausted), (0, 0, 0))

    @isolated_test(timeout=8)
    def test_close_during_fin_io_is_idempotent_and_stops_receive(self):
        original = self.sock.sendto
        def close_again(data, addr):
            raw.close_connection(self.sock, self.a)
            with patch.object(raw, "get_packet_queue") as lookup:
                self.assertEqual(raw.run_conn_recv(self.sock, self.a), b"")
                lookup.assert_not_called()
            return original(data, addr)
        with patch.object(self.sock, "sendto", side_effect=close_again):
            raw.close_connection(self.sock, self.a)
        self.assertEqual(len(self.sock.sent), 1)
        self.assertNotIn(key(self.a), raw.connections)


if __name__ == "__main__":
    unittest.main()
