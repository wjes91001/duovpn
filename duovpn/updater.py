"""檢查 GitHub 上有沒有新版，並下載 GitHub 的 zip 重新執行 install.sh 來更新。

不靠 git：不論當初是 git clone 還是 zip 安裝，都用同一種方式更新，程式放在 ~/.duovpn/src。
設定檔 ~/.duovpn/config.json 由 install.sh 保留，不會被覆蓋。
"""

import os
import re
import shlex
import subprocess
import urllib.request
from typing import Optional, Tuple

from . import __version__

REPO = "wjes91001/duovpn"
VERSION_URL = f"https://raw.githubusercontent.com/{REPO}/main/duovpn/__init__.py"
REPO_URL = f"https://github.com/{REPO}"
ARCHIVE_URL = f"https://github.com/{REPO}/archive/refs/heads/main.zip"
SOURCE_DIR = os.path.expanduser("~/.duovpn/src")
LOG_FILE = os.path.expanduser("~/.duovpn/logs/update.log")
CHECK_TIMEOUT = 10


def parse_version(text: str) -> Optional[str]:
    """從 __init__.py 的內容取出 __version__。"""
    m = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.M)
    return m.group(1) if m else None


def version_tuple(v: str) -> Tuple[int, ...]:
    """「0.1.10」→ (0, 1, 10)；非數字的部分（例如 rc1）只取前面的數字。"""
    parts = []
    for p in v.strip().lstrip("v").split("."):
        m = re.match(r"\d+", p)
        if not m:
            break
        parts.append(int(m.group()))
    return tuple(parts)


def is_newer(latest: str, current: str = __version__) -> bool:
    a, b = version_tuple(latest), version_tuple(current)
    return bool(a) and a > b


def fetch_latest(url: str = VERSION_URL, timeout: float = CHECK_TIMEOUT) -> Optional[str]:
    """取得 GitHub 上的版本號；沒網路或格式不對時回傳 None（不丟例外）。"""
    try:
        req = urllib.request.Request(url, headers={"Cache-Control": "no-cache",
                                                   "User-Agent": "duovpn-updater"})
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return parse_version(res.read(65536).decode("utf-8", "replace"))
    except Exception:
        return None


def update_command(url: str = ARCHIVE_URL, dest: str = SOURCE_DIR) -> str:
    """下載 GitHub 的 zip、解壓縮到 dest（整個換掉），再執行裡面的 install.sh。

    先解壓縮到暫存資料夾並確認內容完整，才換掉舊的 dest，下載中斷時舊版不受影響。
    """
    d, u = shlex.quote(dest), shlex.quote(url)
    return f"""set -euo pipefail
echo "==== $(date) 開始更新 ===="
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl -fsSL --max-time 300 {u} -o "$tmp/src.zip"
unzip -q "$tmp/src.zip" -d "$tmp/x"
new="$(find "$tmp/x" -mindepth 2 -maxdepth 2 -name install.sh -print -quit)"
[ -n "$new" ] || {{ echo "下載的檔案裡找不到 install.sh" >&2; exit 1; }}
mkdir -p "$(dirname {d})"
rm -rf {d}.new
mv "$(dirname "$new")" {d}.new
rm -rf {d}
mv {d}.new {d}
bash {d}/install.sh
"""


def start_update(url: str = ARCHIVE_URL, dest: str = SOURCE_DIR,
                 log_path: str = LOG_FILE) -> subprocess.Popen:
    """在獨立的程序裡更新：install.sh 會結束目前的 App 再重新開啟，所以不能跟著 App 一起被結束。"""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "a", encoding="utf-8")
    try:
        return subprocess.Popen(["/bin/bash", "-c", update_command(url, dest)], stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    finally:
        log.close()
