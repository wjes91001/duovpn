"""選單列 App：右上角顯示 VPN 狀態，點選即可連線 / 中斷，登入時只需輸入 OTP。"""

import os
import queue
import signal
import subprocess
import sys
import threading

import rumps
from AppKit import NSApplication

from . import __version__, config, keychain, manager, runner, updater

DOT = {
    manager.IDLE: "○", manager.AUTH: "◐", manager.CONNECTING: "◐", manager.RECONNECTING: "◐",
    manager.CONNECTED: "●", manager.NEEDS_LOGIN: "⚠", manager.ERROR: "⚠",
}
BUSY = (manager.AUTH, manager.CONNECTING, manager.CONNECTED, manager.RECONNECTING)
UPDATE_INTERVAL = 6 * 3600  # rumps 的計時器啟動時會立刻觸發：開啟時檢查一次，之後每 6 小時一次


def notify(title: str, text: str) -> None:
    # 用 osascript 發通知：Python 不是正式簽章的 App，rumps 內建的通知常常無法顯示
    script = f"display notification {_as_str(text)} with title {_as_str(title)}"
    subprocess.Popen(["/usr/bin/osascript", "-e", script],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _as_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


class DuoApp(rumps.App):
    def __init__(self, cfg: config.Config, config_path: str = config.DEFAULT_PATH):
        super().__init__("duovpn", title="VPN", quit_button=None)
        self.config_path = config_path
        self.events: "queue.Queue[manager.Snapshot]" = queue.Queue()
        self._use(cfg, manager.Manager(cfg, on_change=self.events.put))  # 監看執行緒呼叫，只放進佇列
        self.timer = rumps.Timer(self.refresh, 1)
        self.timer.start()
        self.probe_timer = rumps.Timer(self.log_status_item, 3)
        self.probe_timer.start()
        self.update_results: "queue.Queue" = queue.Queue()  # (手動?, 最新版本或 None)
        self.update_proc = None  # 更新中的程序
        self.skipped_version = None  # 按過「稍後」的版本，自動檢查時不再詢問
        self.update_timer = rumps.Timer(lambda _: self.check_updates(manual=False), UPDATE_INTERVAL)
        self.update_timer.start()
        self.refresh(None)

    def _use(self, cfg: config.Config, mgr: manager.Manager):
        """套用設定與連線管理器，並依連線清單重建選單。"""
        self.cfg, self.mgr = cfg, mgr
        self.items = {}
        for c in cfg.connections:
            item = rumps.MenuItem(c.name)
            info = rumps.MenuItem("")  # 沒有 callback：灰色的狀態說明
            item.add(info)
            item.add(None)
            item.add(rumps.MenuItem("連線", callback=lambda _, n=c.name: self.connect([n])))
            item.add(rumps.MenuItem("中斷", callback=lambda _, n=c.name: self.mgr.disconnect(n)))
            item.add(None)
            item.add(rumps.MenuItem("設定密碼…", callback=lambda _, n=c.name: self.ask_password(n, force=True)))
            item.add(rumps.MenuItem("刪除已存的密碼", callback=lambda _, n=c.name: self.forget_password(n)))
            self.items[c.name] = (item, info)
        self.menu.clear()
        self.menu = [
            *[i for i, _ in self.items.values()],
            None,
            rumps.MenuItem("全部連線", callback=lambda _: self.connect([c.name for c in self.cfg.connections])),
            rumps.MenuItem("全部中斷", callback=lambda _: self.disconnect_all()),
            None,
            rumps.MenuItem("編輯設定…", callback=lambda _: self.edit_config()),
            rumps.MenuItem("重新載入設定", callback=lambda _: self.reload_config()),
            rumps.MenuItem("開啟紀錄資料夾", callback=lambda _: subprocess.run(["open", runner.LOG_DIR])),
            None,
            rumps.MenuItem(f"duovpn {__version__}"),  # 沒有 callback：灰色的版本資訊
            rumps.MenuItem("檢查更新…", callback=lambda _: self.check_updates(manual=True)),
            None,
            rumps.MenuItem("結束 duovpn", callback=lambda _: self.quit()),
        ]

    # ---- 設定 -------------------------------------------------------------

    def edit_config(self):
        subprocess.run(["open", "-e", self.config_path])  # 用「文字編輯」開啟

    def reload_config(self):
        """先完整檢查新設定，沒問題才換掉目前的；有錯誤時維持原本的設定與連線。"""
        try:
            cfg = config.load(self.config_path)
            mgr = manager.Manager(cfg, on_change=self.events.put)
        except (config.ConfigError, runner.RunError) as e:
            rumps.alert("設定有錯誤，未重新載入", str(e))
            return
        active = [s.name for s in self.mgr.snapshot() if s.status != manager.IDLE]
        if active and not rumps.alert("重新載入設定", f"會中斷目前的連線：{', '.join(active)}\n之後需要重新輸入 OTP。",
                                      ok="重新載入", cancel="取消"):
            return
        old_cfg = self.cfg
        self.mgr.shutdown()
        try:
            mgr.start()
        except runner.RunError as e:
            rumps.alert("重新載入失敗，已恢復原本的設定", str(e))
            cfg, mgr = old_cfg, manager.Manager(old_cfg, on_change=self.events.put)
            mgr.start()
        self._use(cfg, mgr)
        self.refresh(None)
        notify("duovpn", f"已重新載入設定（{len(cfg.connections)} 條連線）")

    # ---- 對話框 -------------------------------------------------------------

    def _ask(self, message: str, secure: bool = False, ok: str = "確定"):
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)  # 對話框跳到最前面
        win = rumps.Window(message=message, title="duovpn", default_text="", ok=ok, cancel="取消",
                           dimensions=(260, 24), secure=secure)
        res = win.run()
        return res.text.strip() if res.clicked and res.text.strip() else None

    def ask_password(self, name: str, force: bool = False):
        password = None if force else keychain.get_password(name)
        if password:
            return password
        user = self.mgr.links[name].conn.user
        later = "之後只需輸入 OTP" if self.mgr.links[name].conn.otp else "之後連線不用再輸入"
        password = self._ask(f"{name}（帳號 {user}）的 VPN 密碼\n會存進鑰匙圈，{later}",
                             secure=True, ok="儲存")
        if password:
            try:
                keychain.set_password(name, password)
            except keychain.KeychainError as e:
                rumps.alert("duovpn", str(e))
        return password

    def forget_password(self, name: str):
        found = keychain.delete_password(name)
        rumps.alert("duovpn", f"已刪除 {name} 的密碼" if found else f"鑰匙圈裡沒有 {name} 的密碼")

    # ---- 操作 -------------------------------------------------------------

    def connect(self, names):
        """先依序問完密碼與 OTP，再同時在背景登入（登入需要數秒，不能卡住選單列）。"""
        status = {s.name: s.status for s in self.mgr.snapshot()}
        no_user = [n for n in names if status[n] not in BUSY and not self.mgr.links[n].conn.user]
        if no_user:
            rumps.alert("請先填入 VPN 帳號",
                        f"{', '.join(no_user)} 沒有設定帳號。\n請點「編輯設定…」在 \"user\" 填入帳號，存檔後按「重新載入設定」。")
            return
        jobs = []
        for name in names:
            if status[name] in BUSY:
                continue
            password = self.ask_password(name)
            if not password:
                return
            otp = ""
            if self.mgr.links[name].conn.otp:  # 只有固定密碼的連線（"otp": false）不問 OTP
                otp = self._ask(f"{name} 的 OTP（第二道密碼）", ok="連線")
                if not otp:
                    return
            jobs.append((name, password, otp))
        for job in jobs:
            threading.Thread(target=self.mgr.login, args=job, daemon=True).start()

    def disconnect_all(self):
        for name in self.items:
            self.mgr.disconnect(name)

    def quit(self):
        self.timer.stop()
        self.mgr.shutdown()
        rumps.quit_application()

    def log_status_item(self, timer):
        """啟動後記錄一次選單列圖示的位置，方便排查「圖示沒出現」（高度 0 代表被系統藏起來）。"""
        timer.stop()
        try:
            win = self._nsapp.nsstatusitem.button().window()
            frame = win.frame()
            print(f"status item: x={frame.origin.x:.0f} y={frame.origin.y:.0f} "
                  f"w={frame.size.width:.0f} h={frame.size.height:.0f} onscreen={win.isOnActiveSpace()}",
                  flush=True)
        except Exception as e:
            print(f"status item: 無法取得（{e}）", flush=True)

    # ---- 更新 -------------------------------------------------------------

    def check_updates(self, manual: bool):
        """在背景取得 GitHub 上的版本（可能要數秒），結果交給 refresh 在主執行緒處理。"""
        if self.update_proc is not None:
            if manual:
                rumps.alert("duovpn", "正在更新，請稍候")
            return
        threading.Thread(target=lambda: self.update_results.put((manual, updater.fetch_latest())),
                         daemon=True).start()

    def _handle_update_result(self, manual: bool, latest):
        if latest is None:
            if manual:
                rumps.alert("無法檢查更新", f"連不到 GitHub，請確認網路後再試。\n{updater.REPO_URL}")
            return
        if not updater.is_newer(latest):
            if manual:
                rumps.alert("duovpn", f"已經是最新版（{__version__}）")
            return
        if not manual and latest == self.skipped_version:
            return
        self.skipped_version = latest
        active = [s.name for s in self.mgr.snapshot() if s.status != manager.IDLE]
        warn = f"\n會中斷目前的連線：{', '.join(active)}，更新後需要重新輸入 OTP。" if active else ""
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if not rumps.alert("duovpn 有新版",
                           f"目前 {__version__}，最新 {latest}。\n"
                           f"更新約需一分鐘，完成後 duovpn 會自動重新開啟。{warn}",
                           ok="更新", cancel="稍後"):
            return
        self.mgr.shutdown()
        self.update_proc = updater.start_update()
        self.title = "VPN 更新中…"
        notify("duovpn", f"正在更新到 {latest}，完成後會自動重新開啟")

    def _update_finished(self, code: int):
        """更新成功時 install.sh 會結束這個 App；還能執行到這裡，代表更新失敗。"""
        self.update_proc = None
        self.skipped_version = None
        mgr = manager.Manager(self.cfg, on_change=self.events.put)
        try:
            mgr.start()
        except runner.RunError as e:
            rumps.alert("duovpn 無法恢復", str(e))
        self._use(self.cfg, mgr)
        if code != 0:
            rumps.alert("更新失敗", f"已恢復成原本的版本，可以繼續使用。\n詳細原因請看 {updater.LOG_FILE}")

    # ---- 畫面更新（主執行緒，每秒一次）--------------------------------------

    def refresh(self, _):
        if self.update_proc is not None:
            code = self.update_proc.poll()
            if code is None:
                return  # 更新中：連線已全部中斷，不更新畫面
            self._update_finished(code)
        while not self.update_results.empty():
            self._handle_update_result(*self.update_results.get_nowait())
        while not self.events.empty():
            snap = self.events.get_nowait()
            text = manager.STATUS_TEXT[snap.status]
            if snap.status == manager.CONNECTED:
                notify(f"{snap.name} 已連線", f"SOCKS 127.0.0.1:{snap.socks_port}")
            elif snap.status in (manager.NEEDS_LOGIN, manager.ERROR, manager.RECONNECTING):
                notify(f"{snap.name}：{text}", snap.message or text)

        snaps = self.mgr.snapshot()
        for s in snaps:
            if s.name not in self.items:
                continue
            item, info = self.items[s.name]
            item.title = f"{DOT[s.status]} {s.name}：{manager.STATUS_TEXT[s.status]}"
            info.title = s.message or f"SOCKS 127.0.0.1:{s.socks_port}"
        up = sum(s.status == manager.CONNECTED for s in snaps)
        alert = any(s.status in (manager.NEEDS_LOGIN, manager.ERROR) for s in snaps)
        self.title = f"VPN {up}/{len(snaps)}" + (" ⚠" if alert else "")


def main():
    print(f"duovpn 選單列啟動（{sys.executable}）", flush=True)
    try:
        path = os.environ.get("DUOVPN_CONFIG", config.DEFAULT_PATH)
        cfg = config.load(path)
        app = DuoApp(cfg, path)
        app.mgr.start()
    except (config.ConfigError, runner.RunError) as e:
        rumps.alert("duovpn 無法啟動", str(e))
        return 1
    NSApplication.sharedApplication().setActivationPolicy_(1)  # 只出現在選單列，不顯示 Dock 圖示

    def on_term(signum, frame):
        # 被 kill / 安裝腳本結束時，先中斷自己開的 VPN（openconnect 在獨立的 session，不會跟著結束），
        # 否則它們會繼續占著 port，下次啟動會出現「port 已被占用」
        app.mgr.shutdown()
        os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGHUP, on_term)
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
