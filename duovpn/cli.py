"""指令列介面：duovpn up / password / app / browser / pac / check / upgrade-config。"""

import argparse
import getpass
import os
import subprocess
import urllib.request
import shlex
import socket
import sys
import time

from . import __version__, config, keychain, manager, pac, routes, runner


def _port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _select(cfg, names):
    if not names:
        return cfg.connections
    known = {c.name: c for c in cfg.connections}
    missing = [n for n in names if n not in known]
    if missing:
        raise config.ConfigError(f"設定檔沒有這些連線：{', '.join(missing)}")
    return [known[n] for n in names]


def cmd_check(cfg, args):
    ok = True
    proxy_tool = shlex.split(cfg.proxy_command)[0]
    for tool in ("openconnect", proxy_tool):
        try:
            print(f"✔ {tool}：{runner.find_tool(tool)}")
        except runner.RunError as e:
            print(f"✘ {e}")
            ok = False
    for port in [c.socks_port for c in cfg.connections] + [cfg.pac_port]:
        if not _port_free(port):
            print(f"✘ port {port} 已被占用")
            ok = False
    for c in cfg.connections:
        print(f"  {c.name}: {c.server} → SOCKS 127.0.0.1:{c.socks_port}")
    print(f"  PAC: http://127.0.0.1:{cfg.pac_port}/proxy.pac")
    return 0 if ok else 1


def cmd_pac(cfg, args):
    # 有 duovpn up 正在執行時，會包含伺服器推送的路由
    sys.stdout.write(pac.build_pac(cfg, _discovered(cfg.connections)))
    return 0


CHROME_PROFILE = os.path.expanduser("~/.duovpn/chrome")
CHROME_APPS = ["/Applications/Google Chrome.app", os.path.expanduser("~/Applications/Google Chrome.app")]


def browser_command(app: str, pac_url: str, urls):
    # 獨立的使用者設定檔：Chrome 已開著時，新參數只對另一個設定檔生效，平常的 Chrome 不受影響
    return ["open", "-na", app, "--args", f"--user-data-dir={CHROME_PROFILE}",
            f"--proxy-pac-url={pac_url}", *urls]


def cmd_browser(cfg, args):
    app = next((a for a in CHROME_APPS if os.path.isdir(a)), None)
    if not app:
        raise runner.RunError("找不到 Google Chrome，請先安裝到「應用程式」資料夾")
    pac_url = f"http://127.0.0.1:{cfg.pac_port}/proxy.pac"
    try:
        urllib.request.urlopen(pac_url, timeout=2).close()
    except OSError:
        print("⚠ 目前沒有 duovpn 在執行，內部網站會連不上；請在另一個終端機視窗執行 duovpn up")
    subprocess.run(browser_command(app, pac_url, args.urls), check=True)
    print(f"✔ 已開啟 VPN 專用 Chrome 視窗（設定檔：{CHROME_PROFILE}）")
    return 0


def _discovered(conns):
    found = {}
    for c in conns:
        r = routes.read_state(c.name)
        if r is not None:
            found[c.name] = r
    return found


def _print_routes(conn, found):
    domains, networks = pac.effective_routes(conn, found)
    if not conn.auto_routes:
        print("    auto_routes 已關閉，只使用設定檔的 domains / networks")
    elif found and found.full_tunnel:
        print("    ⚠ 伺服器沒有推送分割路由（全部流量走 VPN 型），無法自動分流；")
        print("      請在設定檔的 domains / networks 填入要走這條連線的網域或網段")
    print(f"    網域：{', '.join(domains) or '（無）'}")
    print(f"    網段：{', '.join(networks) or '（無）'}")
    if found and found.dns:
        print(f"    VPN DNS：{', '.join(found.dns)}")


def _login(mgr, conn):
    """有鑰匙圈密碼就只問 OTP（"otp": false 的連線什麼都不問）；沒有就交給 openconnect 在終端機互動登入。"""
    print(f"\n==> 登入 {conn.name}（{conn.server}）")
    password = keychain.get_password(conn.name)
    if password:
        otp = getpass.getpass(f"{conn.name} 的 OTP（第二道密碼）：") if conn.otp else ""
        return mgr.login(conn.name, password, otp)
    print(f"    （鑰匙圈沒有密碼；可用 duovpn password {conn.name} 儲存，之後只需輸入 OTP）")
    return mgr.login(conn.name, interactive=True)


def cmd_up(cfg, args):
    conns = _select(cfg, args.names)
    by_name = {c.name: c for c in conns}

    def on_change(snap):
        if snap.status == manager.AUTH:
            return
        mark = {manager.CONNECTED: "✔", manager.ERROR: "✘", manager.NEEDS_LOGIN: "✘",
                manager.RECONNECTING: "⚠"}.get(snap.status, "…")
        print(f"\n{mark} {snap.name}：{manager.STATUS_TEXT[snap.status]}"
              + (f" → SOCKS 127.0.0.1:{snap.socks_port}" if snap.status == manager.CONNECTED else "")
              + (f"（{snap.message}）" if snap.message else ""))
        if snap.status == manager.CONNECTED:
            _print_routes(by_name[snap.name], snap.routes)

    mgr = manager.Manager(cfg, conns, on_change=on_change)
    mgr.start()
    try:
        for c in conns:
            _login(mgr, c)
        print(f"\nPAC：http://127.0.0.1:{cfg.pac_port}/proxy.pac")
        print(f"紀錄檔：{runner.LOG_DIR}")
        print("斷線會自動重連；按 Ctrl-C 中斷所有連線。")

        while True:
            time.sleep(1)
            snaps = mgr.snapshot()
            for s in snaps:
                if s.status == manager.NEEDS_LOGIN:
                    input(f"\a按 Enter 重新登入 {s.name}（Ctrl-C 結束）")
                    _login(mgr, by_name[s.name])
            if all(s.status in (manager.IDLE, manager.ERROR) for s in mgr.snapshot()):
                print("\n所有連線都未連上。")
                return 1
    except (KeyboardInterrupt, EOFError):
        print("\n正在中斷連線…")
        return 0
    finally:
        mgr.shutdown()


def cmd_password(cfg, args):
    conn = _select(cfg, [args.name])[0]
    if args.delete:
        found = keychain.delete_password(conn.name)
        print(f"✔ 已刪除 {conn.name} 的密碼" if found else f"鑰匙圈裡沒有 {conn.name} 的密碼")
        return 0
    first = getpass.getpass(f"{conn.name}（{conn.user or '帳號'}）的 VPN 密碼：")
    if not first or first != getpass.getpass("再輸入一次："):
        print("✘ 兩次輸入不一致或是空的，沒有儲存", file=sys.stderr)
        return 1
    keychain.set_password(conn.name, first)
    print(f"✔ 已存入鑰匙圈（服務 {keychain.SERVICE}、帳號 {conn.name}）；之後登入只需輸入 OTP")
    return 0


def cmd_app(cfg, args):
    from . import app_bundle
    path = app_bundle.install()
    print(f"✔ 已建立 {path}")
    print("  可以從 Spotlight 搜尋 duovpn 開啟，或把它拖到 Dock")
    print("  要開機自動啟動：系統設定 → 一般 → 登入項目 → 加入 duovpn")
    return 0


def cmd_ssh_proxy(cfg, args):
    from . import sshproxy
    return sshproxy.run(cfg, args.host, args.port)


def cmd_upgrade_config(args):
    """更新版本時由 install.sh 呼叫：依範本把建議的參數補進既有設定檔。"""
    from . import migrate
    changes = migrate.upgrade_file(args.config, args.template)
    if not changes:
        print("設定檔不需要更新")
    for line in changes:
        print(f"✔ {line}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="duovpn", description="不需要 root 的雙 VPN 連線工具")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("-c", "--config", default=config.DEFAULT_PATH, help="設定檔路徑")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="檢查設定與相依工具").set_defaults(func=cmd_check)
    sub.add_parser("pac", help="印出 PAC 內容").set_defaults(func=cmd_pac)
    br = sub.add_parser("browser", help="開啟走 VPN 分流的 Chrome 視窗（不需要改系統設定）")
    br.add_argument("urls", nargs="*", help="要開啟的網址")
    br.set_defaults(func=cmd_browser)
    up = sub.add_parser("up", help="登入並連線（預設全部）")
    up.add_argument("names", nargs="*", help="只連這些連線")
    up.set_defaults(func=cmd_up)
    pw = sub.add_parser("password", help="把連線的 VPN 密碼存進鑰匙圈（之後只需輸入 OTP）")
    pw.add_argument("name", help="連線名稱")
    pw.add_argument("--delete", action="store_true", help="刪除已儲存的密碼")
    pw.set_defaults(func=cmd_password)
    sub.add_parser("app", help="建立 ~/Applications/duovpn.app（選單列 App）").set_defaults(func=cmd_app)
    sp = sub.add_parser("ssh-proxy", help="給 ssh ProxyCommand 用：自動經由已連線的 VPN 連到主機")
    sp.add_argument("host")
    sp.add_argument("port", type=int)
    sp.set_defaults(func=cmd_ssh_proxy)
    upg = sub.add_parser("upgrade-config", help="依團隊範本把建議的參數補進設定檔（不改帳號與 port）")
    upg.add_argument("--template", required=True, help="團隊範本（config.team.json）")
    args = parser.parse_args(argv)

    try:
        if args.command == "upgrade-config":  # 設定檔可能是舊格式，不先載入
            return cmd_upgrade_config(args)
        cfg = config.load(args.config)
        return args.func(cfg, args)
    except (config.ConfigError, runner.RunError, keychain.KeychainError) as e:
        print(f"✘ {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
