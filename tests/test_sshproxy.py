import unittest
from unittest import mock

from duovpn import config, pac, sshproxy
from tests.test_duovpn import EXAMPLE

# 兩條連線負責同一台跳板（像 vpn-a / vpn-b）
DATA = {"connections": [
    {"name": "vpn-a", "server": "https://1.1.1.1", "socks_port": 1083, "networks": ["10.0.0.9/32"]},
    {"name": "vpn-b", "server": "https://2.2.2.2", "socks_port": 1084, "networks": ["10.0.0.9/32"]},
]}


class CandidatesTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.parse(DATA)

    def test_order_and_failover(self):
        names = lambda **kw: [c.name for c in pac.candidates(self.cfg, "10.0.0.9", **kw)]
        self.assertEqual(names(), ["vpn-a", "vpn-b"])
        self.assertEqual(names(active={"vpn-b"}), ["vpn-b"])  # vpn-a 沒連：改走 vpn-b
        self.assertEqual(names(active=set()), [])

    def test_domains(self):
        cfg = config.parse(EXAMPLE)
        self.assertEqual([c.name for c in pac.candidates(cfg, "a.company-b.example.com")], ["company-b"])
        self.assertEqual(pac.candidates(cfg, "company-b.example.com.evil.com"), [])

    def test_pac_skips_disconnected(self):
        text = pac.build_pac(self.cfg, {}, active={"vpn-b"})
        self.assertIn("127.0.0.1:1084", text)
        self.assertNotIn("127.0.0.1:1083", text)
        self.assertIn("vpn-a: not connected", text)


class ChooseTest(unittest.TestCase):
    def setUp(self):
        self.cfg = config.parse(DATA)

    def test_picks_connected(self):
        with mock.patch.object(sshproxy, "connected", return_value={"vpn-b": None}):
            self.assertEqual(sshproxy.choose(self.cfg, "10.0.0.9").name, "vpn-b")

    def test_clear_error_when_nothing_connected(self):
        with mock.patch.object(sshproxy, "connected", return_value={}):
            with self.assertRaisesRegex(sshproxy.ProxyError, "vpn-a、vpn-b"):
                sshproxy.choose(self.cfg, "10.0.0.9")


if __name__ == "__main__":
    unittest.main()
