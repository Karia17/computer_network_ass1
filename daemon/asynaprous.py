import threading

from streaprous_socket.streaprous_raw_connection import (
    close_connection,
    connect_raw,
    run_conn_recv,
    run_conn_send,
)

def _start_operation(operation, args, on_done):
    """Run a network operation in a worker and report the result"""
    def worker():
        try:
            result = operation(*args)
        except Exception as error:
            on_done(None, error)
        else:
            on_done(result, None)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return thread

def connect_async(s, local_ip, local_port, peer_ip, peer_port, on_done):
    """Open a peer connection without blocking the caller"""
    args = (s, local_ip, local_port, peer_ip, peer_port)
    return _start_operation(connect_raw, args, on_done)

def send_async(s, conn, payload, on_done):
    """Send bytes without blocking the caller"""
    def send():
        sent = run_conn_send(s, conn, payload)
        if sent != len(payload):
            raise ConnectionError("Could not send the full payload")
        return sent

    return _start_operation(send, (), on_done)

def recv_async(s, conn, on_done, timeout=None):
    """Read the next chunk of bytes without blocking the call"""
    return _start_operation(run_conn_recv, (s, conn, timeout), on_done)

def close_async(s, conn, on_done):
    """Close one peer connection in a worker"""
    return _start_operation(close_connection, (s, conn), on_done)