"""給 ssh 的 ProxyCommand 用：自動挑一條「已連線」且負責這台主機的 VPN，經由它連線。

    ProxyCommand ~/.duovpn/venv/bin/duovpn ssh-proxy %h %p

ssh 設定不再寫死 port：同一台跳板可以由兩條備援連線中的任一條連（看哪條有連上），規則和 Chrome 的 PAC 相同。
"""

import os
import socket
import struct
import sys
import threading
from typing import List

from . import pac, routes
from .config import Config, Connection


class ProxyError(Exception):
    pass


def _listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def connected(cfg: Config) -> dict:
    """已建立通道的連線：狀態檔存在（通道建立時寫入、斷線時刪除）且代理 port 有在聽。"""
    found = {}
    for c in cfg.connections:
        r = routes.read_state(c.name)
        if r is not None and _listening(c.socks_port):
            found[c.name] = r
    return found


def choose(cfg: Config, host: str) -> Connection:
    found = connected(cfg)
    usable: List[Connection] = pac.candidates(cfg, host, found, active=set(found))
    if usable:
        return usable[0]
    wanted = pac.candidates(cfg, host)  # 不管有沒有連線：用來提示該連哪條
    if wanted:
        names = "、".join(c.name for c in wanted)
        raise ProxyError(f"{host} 要經由 {names}，但目前都沒有連線；請先在 duovpn 連線")
    raise ProxyError(f"沒有任何 VPN 連線負責 {host}（請檢查設定檔的 networks / domains）")


def socks5_connect(port: int, host: str, dest_port: int) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", port), timeout=15)
    s.sendall(b"\x05\x01\x00")
    if s.recv(2) != b"\x05\x00":
        raise ProxyError("VPN 代理沒有回應")
    name = host.encode()
    s.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack(">H", dest_port))
    reply = s.recv(10)
    if len(reply) < 2 or reply[1] != 0:
        code = reply[1] if len(reply) > 1 else "?"
        reason = {4: "主機無法連線（VPN 那邊連不到，或 DNS 查不到）", 5: "對方拒絕連線"}.get(code, f"代碼 {code}")
        raise ProxyError(f"經由 VPN 連不到 {host}:{dest_port}：{reason}")
    s.settimeout(None)
    return s


def relay(sock: socket.socket, fd_in: int = 0, fd_out: int = 1) -> None:
    def upstream():
        try:
            while True:
                data = os.read(fd_in, 65536)
                if not data:
                    break
                sock.sendall(data)
        except OSError:
            pass
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    threading.Thread(target=upstream, daemon=True).start()
    try:
        while True:
            data = sock.recv(65536)
            if not data:
                break
            os.write(fd_out, data)
    except OSError:
        pass


def report(message: str) -> None:
    """新版 ssh 會丟掉 ProxyCommand 的 stderr，使用者只會看到「Connection closed by UNKNOWN port
    65535」；所以有終端機時直接寫到 /dev/tty，沒有（例如在腳本裡）才寫 stderr。"""
    try:
        with open("/dev/tty", "w") as tty:
            tty.write(message + "\n")
            return
    except OSError:
        pass
    print(message, file=sys.stderr)


def run(cfg: Config, host: str, port: int) -> int:
    try:
        conn = choose(cfg, host)
        sock = socks5_connect(conn.socks_port, host, port)
    except (ProxyError, OSError) as e:
        report(f"duovpn: {e}")
        return 1
    relay(sock)
    return 0
