"""讀取 VPN 伺服器推送的分割通道路由（split tunnel）。

openconnect 連線後會以環境變數把伺服器推送的設定傳給 --script 指定的程式，例如：
    CISCO_SPLIT_INC=2
    CISCO_SPLIT_INC_0_ADDR=10.10.0.0  CISCO_SPLIT_INC_0_MASKLEN=16
    CISCO_SPLIT_DNS=company-a.com,corp.local
    CISCO_DEF_DOMAIN=company-a.com
    INTERNAL_IP4_DNS=10.10.0.53
duovpn 在 ocproxy 前面包一層 shell，把這些變數寫到 ~/.duovpn/state/<名稱>.env，再讀回來產生 PAC。
（ocproxy 本身也會讀 INTERNAL_IP4_DNS，讓 SOCKS 的網域查詢走 VPN 的 DNS。）
"""

import ipaddress
import os
import re
import shlex
from dataclasses import dataclass, field
from typing import Dict, List, Optional

STATE_DIR = os.path.expanduser("~/.duovpn/state")
VAR_PATTERN = r"^(CISCO_|INTERNAL_IP4_)"


@dataclass
class Routes:
    domains: List[str] = field(default_factory=list)
    networks: List[str] = field(default_factory=list)
    dns: List[str] = field(default_factory=list)

    @property
    def full_tunnel(self) -> bool:
        """伺服器沒有推送任何網段：代表全部流量都走 VPN，無法自動分流。"""
        return not self.networks


def state_path(name: str) -> str:
    return os.path.join(STATE_DIR, f"{name}.env")


def script_command(name: str, proxy: str) -> str:
    """openconnect --script 的內容：先記下 VPN 變數，再 exec 代理程式。"""
    path = shlex.quote(state_path(name))
    tmp = shlex.quote(state_path(name) + ".tmp")
    folder = shlex.quote(STATE_DIR)
    return (f"umask 077; mkdir -p {folder}; env | grep -E '{VAR_PATTERN}' > {tmp}; "
            f"mv -f {tmp} {path}; exec {proxy}")


def _split(value: str) -> List[str]:
    return [p for p in re.split(r"[\s,;]+", value) if p]


def parse_env(env: Dict[str, str]) -> Routes:
    routes = Routes()
    try:
        count = int(env.get("CISCO_SPLIT_INC", "0"))
    except ValueError:
        count = 0
    for i in range(count):
        addr = env.get(f"CISCO_SPLIT_INC_{i}_ADDR")
        masklen = env.get(f"CISCO_SPLIT_INC_{i}_MASKLEN") or env.get(f"CISCO_SPLIT_INC_{i}_MASK")
        if not addr or not masklen:
            continue
        try:
            net = ipaddress.ip_network(f"{addr}/{masklen}", strict=False)
        except ValueError:
            continue
        if net.prefixlen == 0:  # 0.0.0.0/0 等於全部走 VPN，不能當分流規則
            continue
        if str(net) not in routes.networks:
            routes.networks.append(str(net))

    for key in ("CISCO_SPLIT_DNS", "CISCO_DEF_DOMAIN"):
        for d in _split(env.get(key, "")):
            d = d.strip(".").lower()
            if d and d not in routes.domains:
                routes.domains.append(d)
    routes.dns = _split(env.get("INTERNAL_IP4_DNS", ""))
    return routes


def read_state(name: str) -> Optional[Routes]:
    """讀取連線狀態檔；連線尚未建立（檔案還沒寫出）時回傳 None。"""
    try:
        with open(state_path(name), encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        return None
    env = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            env[key] = value
    return parse_env(env)


def clear_state(name: str) -> None:
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    for path in (state_path(name), state_path(name) + ".tmp"):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
