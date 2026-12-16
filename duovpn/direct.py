"""讓指定連線（設定 "direct": true）繞過 Zscaler 等其他 VPN，直接從實體網卡連到 VPN 伺服器。

Zscaler 之類的用戶端會加路由，把大部分網段導到它自己的 utun 網卡。有些 VPN 伺服器不接受從
Zscaler 出口 IP 來的連線（例如某些 F5），但其他伺服器又只接受 Zscaler。

openconnect 沒有「綁定網卡」的選項，所以 duovpn 在 127.0.0.1 開一個 HTTP CONNECT 轉發器，
讓 openconnect 用 --proxy 經過它；轉發器對外的連線用 IP_BOUND_IF 綁在實體網卡（系統的
PrimaryInterface，例如 en0），不吃 utun 的路由。

轉發器只允許連到設定為 direct 的 VPN 伺服器，不是通用代理，其他程式無法拿它繞過 Zscaler。
"""

import socket
import subprocess
import threading
from typing import Optional, Set
from urllib.parse import urlsplit

IP_BOUND_IF = 25  # <netinet/in.h>：把 socket 綁在指定網卡，不依路由表選擇出口


class DirectError(Exception):
    pass


def primary_interface() -> str:
    """系統目前的實體主要網卡（Wi-Fi 或有線）；Zscaler 開著時仍是 en0 這類實體網卡。"""
    out = subprocess.run(["/usr/sbin/scutil"], input="show State:/Network/Global/IPv4\n",
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True).stdout
    for line in out.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() == "PrimaryInterface":
            name = value.strip()
            if name and not name.startswith("utun"):
                return name
    raise DirectError("找不到實體網卡（目前沒有網路？）")


def server_host(server: str) -> str:
    """設定檔的 server（https://1.2.3.4:20443 或 vpn.example.com）裡的主機名稱。"""
    parts = urlsplit(server if "://" in server else f"https://{server}")
    return (parts.hostname or "").lower()


def _relay(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        for s in (dst, src):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class DirectProxy:
    """HTTP CONNECT 轉發器；只接受 allow() 過的主機。"""

    def __init__(self, interface: Optional[str] = None):
        self.interface = interface  # None：每次連線時再查，換 Wi-Fi / 有線也跟得上
        self.allowed: Set[str] = set()
        self.lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self._serve, daemon=True).start()

    def allow(self, host: str) -> None:
        if host:
            with self.lock:
                self.allowed.add(host.lower())

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:  # close() 之後
                return
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _open(self, host: str, port: int) -> socket.socket:
        index = socket.if_nametoindex(self.interface or primary_interface())
        last = None
        for family, kind, proto, _, addr in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM):
            s = socket.socket(family, kind, proto)
            s.setsockopt(socket.IPPROTO_IP, IP_BOUND_IF, index)
            s.settimeout(15)
            try:
                s.connect(addr)
                s.settimeout(None)
                return s
            except OSError as e:
                last = e
                s.close()
        raise last or OSError(f"無法解析 {host}")

    def _handle(self, client: socket.socket) -> None:
        upstream = None
        try:
            client.settimeout(15)
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = client.recv(4096)
                if not chunk or len(head) > 8192:
                    return
                head += chunk
            header, _, rest = head.partition(b"\r\n\r\n")
            method, target, _ = (header.split(b"\r\n")[0].decode("latin-1").split(" ") + ["", ""])[:3]
            host, _, port = target.rpartition(":")
            host = host.strip("[]").lower()
            with self.lock:
                allowed = host in self.allowed
            if method.upper() != "CONNECT" or not port.isdigit() or not allowed:
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                upstream = self._open(host, int(port))
            except (OSError, DirectError):
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            client.settimeout(None)
            client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            t = threading.Thread(target=_relay, args=(upstream, client), daemon=True)
            t.start()
            _relay(client, upstream)
            t.join()
        except OSError:
            pass
        finally:
            for s in (client, upstream):
                if s is not None:
                    s.close()
