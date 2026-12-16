import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from duovpn import __version__, updater


class VersionTest(unittest.TestCase):
    def test_parse_version(self):
        text = '"""duovpn"""\n\n__version__ = "1.2.3"\n'
        self.assertEqual(updater.parse_version(text), "1.2.3")
        self.assertEqual(updater.parse_version("__version__ = '0.2'"), "0.2")
        self.assertIsNone(updater.parse_version("<html>404</html>"))

    def test_is_newer(self):
        self.assertTrue(updater.is_newer("0.1.1", "0.1.0"))
        self.assertTrue(updater.is_newer("0.1.10", "0.1.9"))  # 數字比較，不是字串比較
        self.assertTrue(updater.is_newer("0.2", "0.1.9"))
        self.assertFalse(updater.is_newer("0.1.0", "0.1.0"))
        self.assertFalse(updater.is_newer("0.0.9", "0.1.0"))
        self.assertFalse(updater.is_newer("garbage", "0.1.0"))

    def test_current_version_parses(self):
        self.assertTrue(updater.version_tuple(__version__))


class FetchTest(unittest.TestCase):
    def serve(self, status, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/__init__.py"

    def test_fetch_ok(self):
        url = self.serve(200, '__version__ = "9.9.9"\n')
        self.assertEqual(updater.fetch_latest(url, timeout=5), "9.9.9")

    def test_fetch_errors_return_none(self):
        self.assertIsNone(updater.fetch_latest(self.serve(404, "not found"), timeout=5))
        self.assertIsNone(updater.fetch_latest("http://127.0.0.1:1/none", timeout=2))


class SourceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.record = os.path.join(self.tmp, "source")
        self.src = os.path.join(self.tmp, "duovpn dir")  # 路徑含空白
        os.makedirs(self.src)

    def write_record(self):
        with open(self.record, "w") as f:
            f.write(self.src + "\n")

    def test_missing_record(self):
        self.assertIsNone(updater.source_dir(self.record))

    def test_zip_install_is_not_updatable(self):
        open(os.path.join(self.src, "install.sh"), "w").close()
        self.write_record()
        self.assertIsNone(updater.source_dir(self.record))  # 沒有 .git

    def test_git_clone_is_updatable(self):
        os.makedirs(os.path.join(self.src, ".git"))
        open(os.path.join(self.src, "install.sh"), "w").close()
        self.write_record()
        self.assertEqual(updater.source_dir(self.record), self.src)

    def test_update_command_quotes_path(self):
        cmd = updater.update_command(self.src)
        self.assertIn(f"git -C '{self.src}' pull --ff-only", cmd)
        self.assertIn(f"bash '{self.src}'/install.sh", cmd)

    def test_failed_update_is_logged(self):
        # 不是真正的 git 專案：git pull 失敗，install.sh 不會執行，結束碼非 0
        log = os.path.join(self.tmp, "logs", "update.log")
        with open(os.path.join(self.src, "install.sh"), "w") as f:
            f.write("touch ran\n")
        proc = updater.start_update(self.src, log)
        self.assertNotEqual(proc.wait(timeout=30), 0)
        self.assertFalse(os.path.exists(os.path.join(self.src, "ran")))
        with open(log, encoding="utf-8") as f:
            self.assertIn("開始更新", f.read())


if __name__ == "__main__":
    unittest.main()
