"""建立 ~/Applications/duovpn.app：點兩下啟動選單列 App（不需要管理員權限）。"""

import os
import plistlib
import subprocess
import sys
import sysconfig

from . import __version__, runner

APP = os.path.expanduser("~/Applications/duovpn.app")


def install(app: str = APP, python: str = sys.executable) -> str:
    check = subprocess.run([python, "-c", "import rumps, keyring, duovpn.menubar"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if check.returncode != 0:
        raise runner.RunError("目前的 Python 缺少選單列 App 需要的套件，請用 ~/.duovpn/venv/bin/duovpn app 執行\n"
                              + check.stderr.strip().splitlines()[-1])
    # App 由 Finder 啟動時 PATH 很精簡，先把 Homebrew 的 bin 加進去
    brew_bin = os.path.dirname(runner.find_tool("openconnect"))
    macos = os.path.join(app, "Contents", "MacOS")
    os.makedirs(macos, exist_ok=True)
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump({
            "CFBundleName": "duovpn",
            "CFBundleDisplayName": "duovpn",
            "CFBundleIdentifier": "local.duovpn.menubar",
            "CFBundleExecutable": "duovpn",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": __version__,
            "LSUIElement": True,  # 不顯示 Dock 圖示
        }, f)
    os.makedirs(runner.LOG_DIR, exist_ok=True)
    launcher = os.path.join(macos, "duovpn")
    log = os.path.join(runner.LOG_DIR, "app.log")
    _compile_launcher(launcher, python, brew_bin, log)
    # 本機簽章（ad-hoc，不需要開發者帳號）：沒有簽章的 App 在新版 macOS 可能無法顯示選單列圖示
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    subprocess.run(["touch", app])  # 讓 Finder / Spotlight 重新讀取
    return app


def _c_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _compile_launcher(out: str, python: str, brew_bin: str, log: str) -> None:
    """把 launcher.c 編譯成 App 的執行檔，連結 venv 背後的 Python。"""
    src = os.path.join(os.path.dirname(__file__), "launcher.c")
    include = sysconfig.get_paths()["include"]
    libdir = sysconfig.get_config_var("LIBPL")
    ldversion = sysconfig.get_config_var("LDVERSION")
    cmd = ["clang", "-O2", "-o", out, src, f"-I{include}", f"-L{libdir}", f"-lpython{ldversion}",
           f"-DDUOVPN_PYTHON={_c_string(python)}",
           f"-DDUOVPN_BREW_BIN={_c_string(brew_bin)}",
           f"-DDUOVPN_LOG={_c_string(log)}"]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.returncode != 0:
        raise runner.RunError("編譯 App 執行檔失敗：\n" + result.stdout.strip())
