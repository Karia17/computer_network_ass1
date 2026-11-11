import socket
import unittest


class EnvironmentSmokeTest(unittest.TestCase):
    def test_udp_loopback_can_bind(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            self.assertGreater(sock.getsockname()[1], 0)