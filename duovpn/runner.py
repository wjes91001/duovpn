"""以一般使用者身分啟動 openconnect：先在終端機互動登入取得 cookie，再於背景連線。

openconnect 搭配 --script-tun 時不建立 utun 網卡，而是把封包交給使用者空間的
ocproxy / tunsocks，由它在 127.0.0.1 開 SOCKS 代理，因此全程不需要 root。
"""

import os
import pty
import select
import shlex
import signal
import time
import shutil
import subprocess
from dataclasses import dataclass
from typing import Dict, Optional

from . import routes
from .config import Connection

LOG_DIR = os.path.expanduser("~/.duovpn/logs")


class RunError(Exception):
    pass


# 從 Finder 啟動的 App 或非登入 shell 的 PATH 可能沒有 Homebrew，所以也找常見的安裝位置
BREW_BINS = [os.path.expanduser("~/homebrew/bin"), "/opt/homebrew/bin", "/usr/local/bin"]


def find_tool(name: str) -> str:
    if os.path.isabs(name):
        return name
    path = shutil.which(name) or shutil.which(name, path=os.pathsep.join(BREW_BINS))
    if not path:
        raise RunError(f"找不到 {name}，請先執行：brew install {name}")
    return path


@dataclass
class Session:
    cookie: str
    connect_url: str
    fingerprint: str
    resolve: str = ""


def parse_auth_output(text: str) -> Session:
    """解析 openconnect --authenticate 輸出的 shell 變數（COOKIE='...' 等）。"""
    values: Dict[str, str] = {}
    for line in text.splitlines():
        key, sep, rest = line.partition("=")
        if sep and key.isupper():
            parts = shlex.split(rest)
            values[key] = parts[0] if parts else ""
    if not values.get("COOKIE"):
        raise RunError("登入失敗：openconnect 沒有回傳 cookie")
    return Session(
        cookie=values["COOKIE"],
        connect_url=values.get("CONNECT_URL") or values.get("HOST", ""),
        fingerprint=values.get("FINGERPRINT", ""),
        resolve=values.get("RESOLVE", ""),
    )


def _proxy_args(proxy: str):
    """direct 連線經由 duovpn 的轉發器（綁實體網卡）連到伺服器。"""
    return [f"--proxy={proxy}"] if proxy else []


def authenticate(conn: Connection, openconnect: str, proxy: str = "") -> Session:
    """在終端機互動登入（可輸入密碼與 MFA），一次一條，避免兩個提示互相干擾。"""
    cmd = [openconnect, f"--protocol={conn.protocol}", "--authenticate"]
    if conn.user:
        cmd.append(f"--user={conn.user}")
    cmd += conn.extra_args + _proxy_args(proxy)
    cmd.append(conn.server)
    # stdout 只有 cookie 等變數；提示與錯誤走 stderr，直接顯示在終端機
    result = subprocess.run(cmd, stdout=subprocess.PIPE, text=True)
    if result.returncode != 0:
        raise RunError(f"{conn.name} 登入失敗（openconnect 結束碼 {result.returncode}）")
    return parse_auth_output(result.stdout)


def _prompt_kind(line: str) -> str:
    low = line.lower()
    if any(k in low for k in ("secondary", "token", "otp", "passcode", "verification")):
        return "otp"
    if "password" in low:
        return "password"
    return "unknown"


def authenticate_auto(conn: Connection, openconnect: str, password: str, otp: str,
                      timeout: float = 60, proxy: str = "") -> Session:
    """不經終端機登入：在虛擬終端機裡執行 openconnect --authenticate，自動回答密碼與 OTP 提示。"""
    cmd = [openconnect, f"--protocol={conn.protocol}", "--authenticate"]
    if conn.user:
        cmd.append(f"--user={conn.user}")
    cmd += conn.extra_args + _proxy_args(proxy) + [conn.server]

    pid, fd = pty.fork()
    if pid == 0:  # 子程序
        try:
            os.execv(openconnect, cmd)
        finally:
            os._exit(127)

    answers = {"password": password, "otp": otp}
    answered = set()
    output, pending = "", ""
    error = None
    deadline = time.time() + timeout
    try:
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                error = "登入逾時（伺服器沒有回應，或出現了無法自動回答的問題）"
                break
            ready, _, _ = select.select([fd], [], [], remaining)
            if not ready:
                continue
            try:
                data = os.read(fd, 4096)
            except OSError:  # 子程序結束後讀取虛擬終端機會得到 EIO
                break
            if not data:
                break
            text = data.decode("utf-8", "replace")
            output += text
            pending += text
            if not pending.rstrip(" ").endswith(":"):
                continue
            # 看起來是提示；稍等一下，確認後面沒有更多輸出（避免把「Enter user credentials:」當成提示）
            if select.select([fd], [], [], 0.3)[0]:
                continue
            line = pending.strip().splitlines()[-1]
            kind = _prompt_kind(line)
            if kind == "unknown":
                error = f"出現無法自動回答的提示：{line.strip()}"
                break
            if kind == "otp" and not otp:
                error = "伺服器要求 OTP，但設定檔這條連線是 \"otp\": false，請改成 true"
                break
            if kind in answered:
                error = "密碼錯誤，請重新設定鑰匙圈裡的密碼" if kind == "password" else "OTP 錯誤或已過期"
                break
            answered.add(kind)
            os.write(fd, (answers[kind] + "\n").encode())
            pending = ""
    finally:
        if error:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        _, status = os.waitpid(pid, 0)
        os.close(fd)

    if error:
        raise RunError(f"{conn.name} 登入失敗：{error}")
    if os.waitstatus_to_exitcode(status) != 0:
        tail = [l for l in output.replace("\r", "").splitlines() if l.strip()][-3:]
        for secret in (password, otp):  # 錯誤訊息裡不要出現密碼
            tail = [l.replace(secret, "***") for l in tail] if secret else tail
        raise RunError(f"{conn.name} 登入失敗：{' / '.join(tail) or '未知原因'}")
    return parse_auth_output(output.replace("\r", ""))


def connect_command(conn: Connection, session: Session, openconnect: str, proxy_command: str,
                    proxy: str = ""):
    script = routes.script_command(conn.name, f"{proxy_command} -D {conn.socks_port}")
    cmd = [
        openconnect,
        f"--protocol={conn.protocol}",
        "--cookie-on-stdin",
        "--script-tun",
        f"--script={script}",
    ]
    cmd += conn.extra_args + _proxy_args(proxy)
    # 設定檔已指定 --servercert 時不再重複加入登入時取得的指紋
    if session.fingerprint and not any(a.startswith("--servercert") for a in conn.extra_args):
        cmd.append(f"--servercert={session.fingerprint}")
    if session.resolve:
        cmd.append(f"--resolve={session.resolve}")
    cmd.append(session.connect_url)
    return cmd


def start(conn: Connection, session: Session, openconnect: str, proxy_command: str,
          proxy: str = "") -> subprocess.Popen:
    os.makedirs(LOG_DIR, exist_ok=True)
    log = open(os.path.join(LOG_DIR, f"{conn.name}.log"), "a", encoding="utf-8")
    proc = subprocess.Popen(
        connect_command(conn, session, openconnect, proxy_command, proxy),
        stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, text=True,
        start_new_session=True,  # Ctrl-C 由 duovpn 統一處理，子程序不會被重複中斷
    )
    log.close()
    proc.stdin.write(session.cookie + "\n")
    proc.stdin.close()
    return proc


def stop(proc: Optional[subprocess.Popen], timeout: float = 5) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()  # openconnect 收到 SIGTERM 會正常登出
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
