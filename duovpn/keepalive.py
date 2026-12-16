"""保持連線：定期經由各連線的 SOCKS 代理，對 keepalive 目標（主機:連接埠）建立一次 TCP 連線後關閉。

Pulse / Ivanti 伺服器會把一段時間沒有流量的工作階段踢掉（紀錄檔中的
「Pulse fatal error (reason: 8): session timed out」）。定期產生一點經過 VPN 的流量就能避免；
但伺服器的工作階段上限（約 12 小時）無法延長。
"""

import ipaddress
import socket

PROBE_TIMEOUT = 5.0


def parse_target(value: str):
    host, sep, port = value.strip().rpartition(":")
    if not sep or not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"keepalive「{value}」格式應為「主機:連接埠」，例如 10.0.0.5:22")
    return host, int(port)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("SOCKS 代理中斷連線")
        data += chunk
    return data


def probe(socks_port: int, target: str, timeout: float = PROBE_TIMEOUT) -> bool:
    """經由 SOCKS5 連到目標。連上或對方拒絕（封包有到達對方）都算成功。"""
    host, port = parse_target(target)
    try:
        with socket.create_connection(("127.0.0.1", socks_port), timeout=timeout) as s:
            s.sendall(b"\x05\x01\x00")  # SOCKS5，不需驗證
            if _recv_exact(s, 2) != b"\x05\x00":
                return False
            try:
                addr = b"\x01" + ipaddress.IPv4Address(host).packed
            except ValueError:
                name = host.encode("idna")
                addr = b"\x03" + bytes([len(name)]) + name
            s.sendall(b"\x05\x01\x00" + addr + port.to_bytes(2, "big"))
            reply = _recv_exact(s, 2)
            return reply[0] == 5 and reply[1] in (0, 5)  # 0 = 成功，5 = 對方拒絕連線
    except OSError:
        return False
