import os
import stat
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

from duovpn import config, manager, routes, runner
from tests.test_duovpn import EXAMPLE

# 模擬 openconnect --authenticate：與真正的 pulse 登入一樣先問密碼、再問第二道密碼
FAKE = textwrap.dedent(f"""\
    #!{sys.executable}
    import getpass, sys
    print("Connected to 1.2.3.4:443")
    print("Enter user credentials:")
    if getpass.getpass("Password:") != "pw":
        getpass.getpass("Password:")  # 真正的伺服器密碼錯誤時會再問一次
        sys.exit(1)
    print("Enter secondary credentials:")
    if getpass.getpass("Secondary password:") != "123456":
        getpass.getpass("Secondary password:")
        sys.exit(1)
    print("COOKIE='DSID=abc'")
    print("CONNECT_URL='https://vpn.example.com/'")
    print("FINGERPRINT='pin-sha256:XYZ'")
    """)

# 只有固定密碼的 VPN（例如 F5、Fortinet）：問完密碼就登入
FAKE_NO_OTP = textwrap.dedent(f"""\
    #!{sys.executable}
    import getpass, sys
    if getpass.getpass("Password:") != "pw":
        getpass.getpass("Password:")
        sys.exit(1)
    print("COOKIE='MRHSession=abc'")
    print("CONNECT_URL='https://vpn.example.com/'")
    """)


class AutoLoginTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = os.path.join(self.tmp.name, "openconnect")
        with open(self.fake, "w") as f:
            f.write(FAKE)
        os.chmod(self.fake, os.stat(self.fake).st_mode | stat.S_IXUSR)
        self.conn = config.parse(EXAMPLE).connections[0]

    def tearDown(self):
        self.tmp.cleanup()

    def write_fake(self, script):
        path = os.path.join(self.tmp.name, "openconnect-no-otp")
        with open(path, "w") as f:
            f.write(script)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def test_password_only(self):
        s = runner.authenticate_auto(self.conn, self.write_fake(FAKE_NO_OTP), "pw", "", timeout=20)
        self.assertEqual(s.cookie, "MRHSession=abc")

    def test_otp_asked_but_not_configured(self):
        with self.assertRaisesRegex(runner.RunError, '"otp": false'):
            runner.authenticate_auto(self.conn, self.fake, "pw", "", timeout=20)

    def test_answers_password_and_otp(self):
        s = runner.authenticate_auto(self.conn, self.fake, "pw", "123456", timeout=20)
        self.assertEqual(s.cookie, "DSID=abc")
        self.assertEqual(s.connect_url, "https://vpn.example.com/")

    def test_wrong_password(self):
        with self.assertRaisesRegex(runner.RunError, "密碼錯誤"):
            runner.authenticate_auto(self.conn, self.fake, "bad", "123456", timeout=20)

    def test_wrong_otp(self):
        with self.assertRaisesRegex(runner.RunError, "OTP"):
            runner.authenticate_auto(self.conn, self.fake, "pw", "000000", timeout=20)


class FakeProc:
    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode


class ReconnectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        patches = [
            mock.patch.object(routes, "STATE_DIR", self.tmp.name),
            mock.patch.object(runner, "find_tool", lambda name: f"/bin/{name}"),
            mock.patch.object(runner, "stop", lambda proc: None),
            mock.patch.object(runner, "start", side_effect=lambda *a: self.procs.append(FakeProc()) or self.procs[-1]),
            mock.patch.object(manager, "RETRY_DELAYS", [0, 0]),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.procs = []
        self.mgr = manager.Manager(config.parse(EXAMPLE))
        link = self.mgr.links["company-a"]
        link.session = runner.Session("cookie", "https://x/", "")
        self.mgr._launch(link, manager.CONNECTING)
        self.link = link

    def tunnel_up(self):
        with open(routes.state_path("company-a"), "w") as f:
            f.write("CISCO_SPLIT_INC=1\nCISCO_SPLIT_INC_0_ADDR=10.0.0.0\nCISCO_SPLIT_INC_0_MASKLEN=8\n")

    def test_connects_then_reconnects_with_same_cookie(self):
        self.tunnel_up()
        self.mgr.tick()
        self.assertEqual(self.link.status, manager.CONNECTED)
        self.assertEqual(self.link.routes.networks, ["10.0.0.0/8"])

        self.procs[-1].returncode = 1  # 連線中斷
        self.mgr.tick()
        self.assertEqual(self.link.status, manager.RECONNECTING)
        self.assertIsNone(self.link.routes)  # 斷線時不再把流量導到這條
        self.mgr.tick()  # 延遲 0 秒：立刻重啟
        self.assertEqual(len(self.procs), 2)
        self.tunnel_up()
        self.mgr.tick()
        self.assertEqual(self.link.status, manager.CONNECTED)
        self.assertEqual(self.link.failures, 0)

    def test_needs_login_after_retries_fail(self):
        for _ in range(3):  # 首次 + 兩次重試都立刻失敗（例如 cookie 已過期）
            self.procs[-1].returncode = 1
            self.mgr.tick()
            self.mgr.tick()
        self.assertEqual(self.link.status, manager.NEEDS_LOGIN)
        self.assertIsNone(self.link.session)
        self.assertEqual(len(self.procs), 3)

    def test_disconnect_is_not_reconnected(self):
        self.mgr.disconnect("company-a")
        self.mgr.tick()
        self.assertEqual(self.link.status, manager.IDLE)
        self.assertEqual(len(self.procs), 1)


if __name__ == "__main__":
    unittest.main()
