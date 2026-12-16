import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from duovpn import cli, config, pac, routes, runner

with open(os.path.join(os.path.dirname(__file__), "..", "config.example.json"), encoding="utf-8") as f:
    EXAMPLE = json.load(f)


def example(**changes):
    data = json.loads(json.dumps(EXAMPLE))
    for key, value in changes.items():
        data["connections"][0][key] = value
    return data


VPN_ENV = {
    "CISCO_SPLIT_INC": "3",
    "CISCO_SPLIT_INC_0_ADDR": "10.10.0.0", "CISCO_SPLIT_INC_0_MASKLEN": "16",
    "CISCO_SPLIT_INC_1_ADDR": "172.20.5.0", "CISCO_SPLIT_INC_1_MASK": "255.255.255.0",
    "CISCO_SPLIT_INC_2_ADDR": "0.0.0.0", "CISCO_SPLIT_INC_2_MASKLEN": "0",
    "CISCO_SPLIT_DNS": "company-a.com,Corp.Local.",
    "CISCO_DEF_DOMAIN": "company-a.com",
    "INTERNAL_IP4_DNS": "10.10.0.53 10.10.0.54",
}


class ConfigTest(unittest.TestCase):
    def test_example_parses(self):
        cfg = config.parse(EXAMPLE)
        self.assertEqual([c.socks_port for c in cfg.connections], [1080, 1081])
        self.assertTrue(cfg.connections[0].auto_routes)

    def test_otp_option(self):
        self.assertTrue(config.parse(EXAMPLE).connections[0].otp)  # 預設需要 OTP
        self.assertFalse(config.parse(example(otp=False)).connections[0].otp)
        with self.assertRaises(config.ConfigError):
            config.parse(example(otp="no"))

    def test_duplicate_port_rejected(self):
        with self.assertRaises(config.ConfigError):
            config.parse(example(socks_port=1081))

    def test_privileged_port_rejected(self):
        with self.assertRaises(config.ConfigError):
            config.parse(example(socks_port=80))

    def test_blank_entries_ignored(self):
        c = config.parse(example(domains=["", " . "], networks=[""])).connections[0]
        self.assertEqual((c.domains, c.networks), ([], []))

    def test_empty_routes_ok_with_auto(self):
        config.parse(example(domains=[], networks=[]))

    def test_empty_routes_rejected_without_auto(self):
        with self.assertRaises(config.ConfigError):
            config.parse(example(domains=[], networks=[], auto_routes=False))


class RoutesTest(unittest.TestCase):
    def test_parse_env(self):
        r = routes.parse_env(VPN_ENV)
        self.assertEqual(r.networks, ["10.10.0.0/16", "172.20.5.0/24"])  # 0.0.0.0/0 被略過
        self.assertEqual(r.domains, ["company-a.com", "corp.local"])
        self.assertEqual(r.dns, ["10.10.0.53", "10.10.0.54"])
        self.assertFalse(r.full_tunnel)

    def test_full_tunnel(self):
        r = routes.parse_env({"CISCO_SPLIT_INC": "1", "CISCO_SPLIT_INC_0_ADDR": "0.0.0.0",
                              "CISCO_SPLIT_INC_0_MASKLEN": "0"})
        self.assertTrue(r.full_tunnel)

    def test_script_captures_env_then_execs_proxy(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(routes, "STATE_DIR", os.path.join(tmp, "state")):
            d = tmp  # 狀態資料夾一開始不存在，腳本要自己建立
            marker = os.path.join(d, "proxy-ran")
            script = routes.script_command("company a", f"touch {marker}")
            env = dict(os.environ, **VPN_ENV, SECRET_TOKEN="x")
            subprocess.run(["/bin/sh", "-c", script], env=env, check=True)
            self.assertTrue(os.path.exists(marker))
            with open(routes.state_path("company a")) as f:
                self.assertNotIn("SECRET_TOKEN", f.read())  # 只記錄 VPN 變數
            self.assertEqual(oct(os.stat(routes.state_path("company a")).st_mode & 0o777), "0o600")
            self.assertEqual(routes.read_state("company a"), routes.parse_env(VPN_ENV))
            routes.clear_state("company a")
            self.assertIsNone(routes.read_state("company a"))


class PacTest(unittest.TestCase):
    def test_manual_routes(self):
        text = pac.build_pac(config.parse(EXAMPLE))
        self.assertIn('dnsDomainIs(host, ".company-b.example.com")', text)
        self.assertIn('return "SOCKS5 127.0.0.1:1081";', text)
        self.assertNotIn("SOCKS 127.0.0.1", text)  # 不能有 SOCKS4 備援（會在本機解析網域）
        self.assertIn("company-a: no routes yet", text)  # company-a 只靠自動路由
        self.assertTrue(text.rstrip().endswith('return "DIRECT";\n}'))

    def test_discovered_routes(self):
        cfg = config.parse(EXAMPLE)
        text = pac.build_pac(cfg, {"company-a": routes.parse_env(VPN_ENV)})
        self.assertIn('dnsDomainIs(host, ".corp.local")', text)
        self.assertIn('isInNet(host, "172.20.5.0", "255.255.255.0")', text)
        self.assertIn('return "SOCKS5 127.0.0.1:1080";', text)

    def test_manual_rule_beats_overlapping_auto_rule(self):
        data = example(domains=[], networks=[])
        data["connections"][1].update(domains=["corp-b.example.com"], networks=["10.0.0.5/32"])
        found = routes.parse_env({"CISCO_SPLIT_INC": "1", "CISCO_SPLIT_INC_0_ADDR": "10.0.0.0",
                                  "CISCO_SPLIT_INC_0_MASKLEN": "22", "CISCO_DEF_DOMAIN": "corp-b.example.com"})
        text = pac.build_pac(config.parse(data), {"company-a": found, "company-b": found})
        lines = [l for l in text.splitlines() if "return \"SOCKS" in l]
        self.assertIn("1081", lines[0])                     # 手動規則（company-b）排最前面
        self.assertEqual(sum("corp-b.example" in l for l in lines), 1)  # 重複網域只保留優先的
        self.assertIn("10.0.0.5", text.split("10.0.0.0")[0])  # /32 比 /22 先比對

    def test_pac_is_ascii(self):
        data = example(name="公司A")
        text = pac.build_pac(config.parse(data), {"公司A": routes.parse_env(VPN_ENV)})
        text.encode("ascii")  # Chrome 擴充功能的 pacScript.data 只接受 ASCII

    def test_auto_routes_off_ignores_discovered(self):
        cfg = config.parse(example(auto_routes=False, domains=["manual.com"]))
        text = pac.build_pac(cfg, {"company-a": routes.parse_env(VPN_ENV)})
        self.assertIn("manual.com", text)
        self.assertNotIn("corp.local", text)


class RunnerTest(unittest.TestCase):
    AUTH = ("COOKIE='abc=1;def'\nHOST='https://1.2.3.4/'\n"
            "CONNECT_URL='https://vpn.example.com/'\nFINGERPRINT='pin-sha256:XYZ'\n"
            "RESOLVE='vpn.example.com:1.2.3.4'\n")

    def test_parse_auth(self):
        s = runner.parse_auth_output(self.AUTH)
        self.assertEqual(s.cookie, "abc=1;def")
        self.assertEqual(s.connect_url, "https://vpn.example.com/")

    def test_connect_command_no_root_options(self):
        cfg = config.parse(EXAMPLE)
        cmd = runner.connect_command(cfg.connections[0], runner.parse_auth_output(self.AUTH),
                                     "openconnect", "ocproxy")
        self.assertIn("--script-tun", cmd)
        script = next(a for a in cmd if a.startswith("--script="))
        self.assertTrue(script.endswith("exec ocproxy -D 1080"))
        self.assertIn("--servercert=pin-sha256:XYZ", cmd)

    def test_extra_args_no_duplicate_servercert(self):
        conn = config.parse(example(extra_args=["--no-dtls", "--servercert", "pin-sha256:ABC"])).connections[0]
        cmd = runner.connect_command(conn, runner.parse_auth_output(self.AUTH), "openconnect", "ocproxy")
        self.assertIn("--no-dtls", cmd)
        self.assertEqual(sum(a.startswith("--servercert") for a in cmd), 1)

    def test_missing_cookie(self):
        with self.assertRaises(runner.RunError):
            runner.parse_auth_output("HOST='x'\n")


class BrowserTest(unittest.TestCase):
    def test_command_uses_separate_profile_and_pac(self):
        cmd = cli.browser_command("/Applications/Google Chrome.app", "http://127.0.0.1:8079/proxy.pac",
                                  ["https://10.0.0.6/"])
        self.assertEqual(cmd[:3], ["open", "-na", "/Applications/Google Chrome.app"])
        self.assertIn(f"--user-data-dir={cli.CHROME_PROFILE}", cmd)
        self.assertIn("--proxy-pac-url=http://127.0.0.1:8079/proxy.pac", cmd)
        self.assertEqual(cmd[-1], "https://10.0.0.6/")


if __name__ == "__main__":
    unittest.main()
