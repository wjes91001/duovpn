import socket
import threading
import unittest

from duovpn import config, direct, runner
from tests.test_duovpn import EXAMPLE, example


def echo_server():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run():
        conn, _ = srv.accept()
        with conn:
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                conn.sendall(data)
        srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]


def connect_via(proxy, target):
    s = socket.create_connection(("127.0.0.1", proxy.port), timeout=5)
    s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        head += s.recv(1024)
    return s, head.split(b"\r\n")[0]


class DirectProxyTest(unittest.TestCase):
    def setUp(self):
        self.proxy = direct.DirectProxy(interface="lo0")  # 測試時綁在本機迴路網卡
        self.addCleanup(self.proxy.close)

    def test_relays_allowed_host(self):
        self.proxy.allow("127.0.0.1")
        s, status = connect_via(self.proxy, f"127.0.0.1:{echo_server()}")
        with s:
            self.assertIn(b"200", status)
            s.sendall(b"hello")
            self.assertEqual(s.recv(5), b"hello")

    def test_rejects_other_hosts(self):
        s, status = connect_via(self.proxy, "127.0.0.1:443")  # 沒有 allow：不是通用代理
        s.close()
        self.assertIn(b"403", status)


class DirectConfigTest(unittest.TestCase):
    def test_server_host(self):
        self.assertEqual(direct.server_host("https://203.0.113.10:20443"), "203.0.113.10")
        self.assertEqual(direct.server_host("VPN.example.com"), "vpn.example.com")

    def test_option(self):
        self.assertFalse(config.parse(EXAMPLE).connections[0].direct)
        self.assertTrue(config.parse(example(direct=True)).connections[0].direct)
        with self.assertRaises(config.ConfigError):
            config.parse(example(direct=True, extra_args=["--proxy=http://x"]))

    def test_connect_command_uses_proxy(self):
        conn = config.parse(example(direct=True)).connections[0]
        cmd = runner.connect_command(conn, runner.Session("c", "https://x/", ""), "openconnect", "ocproxy",
                                     "http://127.0.0.1:5555")
        self.assertIn("--proxy=http://127.0.0.1:5555", cmd)
        self.assertEqual(cmd[-1], "https://x/")


if __name__ == "__main__":
    unittest.main()
