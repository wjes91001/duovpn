"""檢查 GitHub 上有沒有新版，並用 git pull + install.sh 更新。

只有用 git clone 安裝的人能自動更新：install.sh 會把專案資料夾的位置記在 ~/.duovpn/source，
這裡看那個資料夾是不是 git 專案。用 zip 安裝的人只會收到「有新版」的通知。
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
SOURCE_FILE = os.path.expanduser("~/.duovpn/source")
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


def source_dir(path: str = SOURCE_FILE) -> Optional[str]:
    """可以自動更新的專案資料夾（git clone 下來、含 install.sh）；不行就回傳 None。"""
    try:
        with open(path, encoding="utf-8") as f:
            src = f.read().strip()
    except OSError:
        return None
    if src and os.path.isdir(os.path.join(src, ".git")) and os.path.isfile(os.path.join(src, "install.sh")):
        return src
    return None


def update_command(src: str) -> str:
    q = shlex.quote(src)
    return (f"echo \"==== $(date) 開始更新 ====\"; "
            f"git -C {q} pull --ff-only && bash {q}/install.sh")


def start_update(src: str, log_path: str = LOG_FILE) -> subprocess.Popen:
    """在獨立的程序裡更新：install.sh 會結束目前的 App 再重新開啟，所以不能跟著 App 一起被結束。"""
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "a", encoding="utf-8")
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        return subprocess.Popen(["/bin/bash", "-c", update_command(src)], stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    finally:
        log.close()
