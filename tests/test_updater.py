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


class UpdateTest(unittest.TestCase):
    """用 file:// 的 zip 模擬 GitHub，實際跑一次下載、解壓縮、替換與 install.sh。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dest = os.path.join(self.tmp, "home dir", "src")  # 路徑含空白
        self.log = os.path.join(self.tmp, "logs", "update.log")
        self.marker = os.path.join(self.tmp, "installed-from")

    def make_zip(self, with_install=True):
        root = os.path.join(self.tmp, "build", "duovpn-main")
        os.makedirs(root)
        if with_install:
            with open(os.path.join(root, "install.sh"), "w") as f:
                f.write(f'cd "$(dirname "$0")" && pwd > {self.marker!r}\n')
        open(os.path.join(root, "README.md"), "w").close()
        path = os.path.join(self.tmp, "main.zip")
        subprocess.run(["zip", "-qr", path, "duovpn-main"], cwd=os.path.dirname(root), check=True)
        return "file://" + path

    def run_update(self, url):
        proc = updater.start_update(url, self.dest, self.log)
        return proc.wait(timeout=60)

    def old_version(self):
        os.makedirs(self.dest)
        with open(os.path.join(self.dest, "old.txt"), "w") as f:
            f.write("old")

    def test_update_replaces_source_and_runs_install(self):
        self.old_version()
        self.assertEqual(self.run_update(self.make_zip()), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "README.md")))
        self.assertFalse(os.path.exists(os.path.join(self.dest, "old.txt")))  # 舊檔案整個換掉
        self.assertFalse(os.path.exists(self.dest + ".new"))
        with open(self.marker) as f:
            self.assertEqual(os.path.realpath(f.read().strip()), os.path.realpath(self.dest))

    def test_first_update_without_existing_source(self):
        self.assertEqual(self.run_update(self.make_zip()), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "install.sh")))

    def test_download_failure_keeps_old_version(self):
        self.old_version()
        self.assertNotEqual(self.run_update("file:///nonexistent/main.zip"), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "old.txt")))
        with open(self.log, encoding="utf-8") as f:
            self.assertIn("開始更新", f.read())

    def test_archive_without_install_keeps_old_version(self):
        self.old_version()
        self.assertNotEqual(self.run_update(self.make_zip(with_install=False)), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.dest, "old.txt")))
        self.assertFalse(os.path.exists(self.marker))

    def test_archive_url_points_to_repo(self):
        self.assertEqual(updater.ARCHIVE_URL, "https://github.com/wjes91001/duovpn/archive/refs/heads/main.zip")


if __name__ == "__main__":
    unittest.main()
