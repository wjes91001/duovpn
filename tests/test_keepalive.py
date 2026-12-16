import socket
import threading
import unittest

from duovpn import config, keepalive
from tests.test_duovpn import example


def fake_socks(reply_code: int):
    """只接受一次連線的假 SOCKS5 代理，回覆指定的結果碼，並記錄要求連線的目標。"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    seen = {}

    def run():
        conn, _ = srv.accept()
        with conn:
            conn.recv(3)
            conn.sendall(b"\x05\x00")
            req = conn.recv(262)
            seen["request"] = req
            conn.sendall(bytes([5, reply_code, 0, 1, 0, 0, 0, 0, 0, 0]))
        srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1], seen


class KeepaliveTest(unittest.TestCase):
    def test_connected(self):
        port, seen = fake_socks(0)
        self.assertTrue(keepalive.probe(port, "10.0.0.5:22"))
        self.assertEqual(seen["request"], b"\x05\x01\x00\x01" + bytes([10, 0, 0, 5]) + (22).to_bytes(2, "big"))

    def test_refused_still_counts(self):
        port, _ = fake_socks(5)
        self.assertTrue(keepalive.probe(port, "10.0.0.1:22"))

    def test_unreachable(self):
        port, _ = fake_socks(4)
        self.assertFalse(keepalive.probe(port, "10.0.0.1:22"))

    def test_hostname_target(self):
        port, seen = fake_socks(0)
        self.assertTrue(keepalive.probe(port, "lab.example.com:443"))
        self.assertEqual(seen["request"][3:5], b"\x03\x0f")

    def test_no_proxy(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        self.assertFalse(keepalive.probe(free, "10.0.0.1:22", timeout=1))

    def test_config(self):
        c = config.parse(example(keepalive=["10.0.0.5:22", " "])).connections[0]
        self.assertEqual(c.keepalive, ["10.0.0.5:22"])
        with self.assertRaises(config.ConfigError):
            config.parse(example(keepalive=["10.0.0.5"]))


if __name__ == "__main__":
    unittest.main()
