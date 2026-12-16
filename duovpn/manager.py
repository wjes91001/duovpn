"""管理多條連線：登入、啟動、監看與斷線自動重連；CLI 與選單列 App 共用。

自動重連分兩層：
1. openconnect 本身遇到網路短暫中斷會自己重連（預設最多 5 分鐘）。
2. openconnect 結束時，manager 用同一個登入 cookie 重新啟動，最多 MAX_RETRIES 次；
   cookie 失效（例如登入滿 12 小時）時重連會一直失敗，這時改成「需要重新登入」，
   因為 OTP 每次都不同，只能請使用者再輸入一次。
"""

import shlex
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from . import direct, keepalive, pac, routes, runner
from .config import Config, Connection

IDLE, AUTH, CONNECTING, CONNECTED, RECONNECTING, NEEDS_LOGIN, ERROR = (
    "idle", "auth", "connecting", "connected", "reconnecting", "needs_login", "error")

STATUS_TEXT = {
    IDLE: "未連線",
    AUTH: "登入中…",
    CONNECTING: "連線中…",
    CONNECTED: "已連線",
    RECONNECTING: "重新連線中…",
    NEEDS_LOGIN: "需要重新登入",
    ERROR: "錯誤",
}

RETRY_DELAYS = [5, 15, 30]  # 秒；用完就改成需要重新登入
CONNECT_TIMEOUT = 60        # 啟動後多久沒建立通道就視為失敗
KEEPALIVE_INTERVAL = 120    # 每隔幾秒經由 VPN 連一次 keepalive 目標，避免伺服器閒置逾時


def port_free(port: int) -> bool:
    with socket.socket() as s:
        # 與 HTTP 伺服器相同設定：剛結束的連線（TIME_WAIT）不算占用；有程式在聽時仍會失敗
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


class Link:
    def __init__(self, conn: Connection):
        self.conn = conn
        self.status = IDLE
        self.message = ""
        self.proc = None
        self.session: Optional[runner.Session] = None
        self.routes: Optional[routes.Routes] = None
        self.failures = 0
        self.retry_at = 0.0
        self.started_at = 0.0
        self.next_keepalive = 0.0
        self.keepalive_ok: Optional[bool] = None


@dataclass
class Snapshot:
    name: str
    status: str
    message: str
    socks_port: int
    routes: Optional[routes.Routes]


class Manager:
    def __init__(self, cfg: Config, conns: Optional[List[Connection]] = None,
                 on_change: Optional[Callable[[Snapshot], None]] = None):
        self.cfg = cfg
        self.links: Dict[str, Link] = {c.name: Link(c) for c in (conns or cfg.connections)}
        self.on_change = on_change
        self.lock = threading.RLock()
        self.openconnect = runner.find_tool("openconnect")
        # 代理程式用完整路徑：從 App 啟動時 PATH 可能不包含 Homebrew
        proxy = shlex.split(cfg.proxy_command)
        proxy[0] = runner.find_tool(proxy[0])
        self.proxy_command = " ".join(shlex.quote(p) for p in proxy)
        self.server = None
        self.direct: Optional[direct.DirectProxy] = None
        self._stop = threading.Event()
        self._thread = None

    # ---- 啟動 / 結束 -------------------------------------------------------

    def start(self) -> None:
        busy = [p for p in [self.cfg.pac_port] + [l.conn.socks_port for l in self.links.values()]
                if not port_free(p)]
        if busy:
            raise runner.RunError(f"port {', '.join(map(str, busy))} 已被占用（是不是已經有 duovpn 在執行？）")
        self.server = pac.serve_pac(self.cfg.pac_port, self.render_pac)
        if any(l.conn.direct for l in self.links.values()):
            self.direct = direct.DirectProxy()
            for l in self.links.values():
                if l.conn.direct:
                    self.direct.allow(direct.server_host(l.conn.server))
        self._thread = threading.Thread(target=self._monitor, daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        for name in list(self.links):
            self.disconnect(name)
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        if self.direct:
            self.direct.close()

    def _proxy(self, link: Link) -> str:
        return self.direct.url if link.conn.direct and self.direct else ""

    def render_pac(self) -> str:
        with self.lock:
            found = {n: l.routes for n, l in self.links.items() if l.routes}
        # 只為已連線（通道已建立）的連線產生規則：UK 沒連時，同一台主機改走 UK2
        return pac.build_pac(self.cfg, found, active=set(found))

    # ---- 操作 -------------------------------------------------------------

    def login(self, name: str, password: Optional[str] = None, otp: Optional[str] = None,
              interactive: bool = False) -> bool:
        """登入並連線；在呼叫端的執行緒執行（可能需要數秒）。成功回傳 True。"""
        link = self.links[name]
        with self.lock:
            if link.status in (AUTH, CONNECTING, CONNECTED, RECONNECTING):
                return True
            self._set(link, AUTH, "")
        try:
            proxy = self._proxy(link)
            if interactive:
                session = runner.authenticate(link.conn, self.openconnect, proxy)
            else:
                session = runner.authenticate_auto(link.conn, self.openconnect, password or "", otp or "",
                                                   proxy=proxy)
        except runner.RunError as e:
            with self.lock:
                self._set(link, ERROR, str(e))
            return False
        with self.lock:
            if link.status != AUTH:  # 登入期間被按了中斷
                return False
            link.session = session
            link.failures = 0
            if proxy:  # 登入後伺服器可能給另一個連線網址
                self.direct.allow(direct.server_host(session.connect_url))
            self._launch(link, CONNECTING)
        return True

    def disconnect(self, name: str) -> None:
        link = self.links[name]
        with self.lock:
            proc, link.proc = link.proc, None
            link.session = None
            link.routes = None
            self._set(link, IDLE, "")
        runner.stop(proc)
        routes.clear_state(name)

    def snapshot(self) -> List[Snapshot]:
        with self.lock:
            return [self._snap(l) for l in self.links.values()]

    # ---- 內部 -------------------------------------------------------------

    def _snap(self, link: Link) -> Snapshot:
        return Snapshot(link.conn.name, link.status, link.message, link.conn.socks_port, link.routes)

    def _set(self, link: Link, status: str, message: str) -> None:
        changed = (link.status, link.message) != (status, message)
        link.status, link.message = status, message
        if changed and self.on_change:
            try:
                self.on_change(self._snap(link))
            except Exception:  # 顯示失敗不能影響連線管理
                pass

    def _launch(self, link: Link, status: str) -> None:
        routes.clear_state(link.conn.name)
        link.proc = runner.start(link.conn, link.session, self.openconnect, self.proxy_command,
                                 self._proxy(link))
        link.started_at = time.time()
        self._set(link, status, link.message if status == RECONNECTING else "")

    def _fail(self, link: Link, reason: str) -> None:
        """連線中斷：還有重試次數就排程重連，否則改成需要重新登入。"""
        proc, link.proc = link.proc, None
        link.routes = None
        if proc is not None:
            runner.stop(proc)
        routes.clear_state(link.conn.name)
        if link.failures < len(RETRY_DELAYS):
            delay = RETRY_DELAYS[link.failures]
            link.failures += 1
            link.retry_at = time.time() + delay
            self._set(link, RECONNECTING, f"{reason}，{delay} 秒後第 {link.failures} 次重連")
        else:
            link.session = None
            hint = "輸入 OTP" if link.conn.otp else "點「連線」"
            self._set(link, NEEDS_LOGIN, f"{reason}，自動重連失敗，請重新登入（{hint}）")

    def tick(self) -> None:
        """檢查一次所有連線（監看執行緒每秒呼叫；測試可直接呼叫）。"""
        now = time.time()
        with self.lock:
            for link in self.links.values():
                if link.proc is not None and link.proc.poll() is not None:
                    self._fail(link, f"連線中斷（結束碼 {link.proc.returncode}）")
                    continue
                if link.status in (CONNECTING, RECONNECTING) and link.proc is not None:
                    found = routes.read_state(link.conn.name)
                    if found is not None:
                        link.routes = found
                        link.failures = 0
                        link.next_keepalive = now + KEEPALIVE_INTERVAL
                        self._set(link, CONNECTED, "")
                    elif now - link.started_at > CONNECT_TIMEOUT:
                        self._fail(link, "建立通道逾時")
                elif link.status == RECONNECTING and link.proc is None and now >= link.retry_at:
                    self._launch(link, RECONNECTING)

        self._schedule_keepalive(now)

    def _schedule_keepalive(self, now: float) -> None:
        with self.lock:
            due = [l for l in self.links.values()
                   if l.status == CONNECTED and l.conn.keepalive and now >= l.next_keepalive]
            for l in due:
                l.next_keepalive = now + KEEPALIVE_INTERVAL
        for link in due:
            # 每個目標最多等 5 秒，在背景執行，不能卡住監看迴圈
            threading.Thread(target=self._keepalive, args=(link,), daemon=True).start()

    def _keepalive(self, link: Link) -> None:
        ok = any(keepalive.probe(link.conn.socks_port, t) for t in link.conn.keepalive)
        with self.lock:
            if link.status != CONNECTED:
                return
            link.keepalive_ok = ok
            self._set(link, CONNECTED, "" if ok else "保持連線的目標都連不到，線路可能不通")

    def _monitor(self) -> None:
        while not self._stop.wait(1):
            self.tick()
