import json
import os
import tempfile
import unittest

from duovpn import cli, migrate
from tests.test_duovpn import EXAMPLE

DEFAULTS = {"https://vpn.company-a.example.com:443/": {"otp": False, "direct": True, "user": "x", "socks_port": 9999}}


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(json.dumps(EXAMPLE))

    def test_adds_missing_keys_by_server(self):
        changes = migrate.merge_defaults(self.data, DEFAULTS)  # 範例的 server 沒有 https://，仍視為同一台
        a, b = self.data["connections"]
        self.assertEqual((a["otp"], a["direct"]), (False, True))
        self.assertNotIn("otp", b)  # 其他伺服器不動
        self.assertEqual(len(changes), 2)

    def test_never_touches_personal_or_existing_values(self):
        self.data["connections"][0]["otp"] = True  # 使用者自己設過
        migrate.merge_defaults(self.data, DEFAULTS)
        a = self.data["connections"][0]
        self.assertTrue(a["otp"])
        self.assertEqual((a["user"], a["socks_port"]), ("your.name", 1080))

    def test_upgrade_file_backs_up_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, tpl = os.path.join(tmp, "config.json"), os.path.join(tmp, "team.json")
            with open(path, "w") as f:
                json.dump(self.data, f)
            with open(tpl, "w") as f:
                json.dump({"server_defaults": DEFAULTS}, f)
            self.assertEqual(cli.main(["-c", path, "upgrade-config", "--template", tpl]), 0)
            with open(path) as f:
                self.assertFalse(json.load(f)["connections"][0]["otp"])
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
            self.assertEqual(len([n for n in os.listdir(tmp) if ".bak-" in n]), 1)
            self.assertEqual(migrate.upgrade_file(path, tpl), [])  # 第二次執行沒有變更，也不再備份


if __name__ == "__main__":
    unittest.main()
