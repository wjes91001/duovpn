"""讀取與驗證設定檔（JSON；macOS 內建 Python 3.9 沒有 tomllib）。"""

import ipaddress
import json
import os
from dataclasses import dataclass, field
from typing import List

from .keepalive import parse_target

DEFAULT_PATH = os.path.expanduser("~/.duovpn/config.json")


class ConfigError(Exception):
    pass


@dataclass
class Connection:
    name: str
    server: str
    socks_port: int
    protocol: str = "pulse"
    user: str = ""
    domains: List[str] = field(default_factory=list)
    networks: List[str] = field(default_factory=list)
    auto_routes: bool = True
    extra_args: List[str] = field(default_factory=list)
    keepalive: List[str] = field(default_factory=list)
    otp: bool = True  # 登入是否需要第二道密碼（OTP）；只有固定密碼的 VPN 設為 false
    direct: bool = False  # 繞過 Zscaler 等其他 VPN，直接從實體網卡連到 VPN 伺服器


@dataclass
class Config:
    connections: List[Connection]
    pac_port: int = 8079
    proxy_command: str = "ocproxy"


def _port(value, where):
    if not isinstance(value, int) or not 1024 <= value <= 65535:
        raise ConfigError(f"{where} 必須是 1024–65535 的整數（不用 root 就只能用 1024 以上）")
    return value


def parse(data) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("設定檔最外層必須是物件")
    raw = data.get("connections")
    if not isinstance(raw, list) or not raw:
        raise ConfigError("connections 必須是非空陣列")

    conns = []
    for i, c in enumerate(raw):
        where = f"connections[{i}]"
        if not isinstance(c, dict):
            raise ConfigError(f"{where} 必須是物件")
        for key in ("name", "server"):
            if not isinstance(c.get(key), str) or not c[key].strip():
                raise ConfigError(f"{where}.{key} 必須是非空字串")
        domains = [d.strip().strip(".").lower() for d in c.get("domains", []) if d.strip(" .")]
        networks = []
        for n in [n for n in c.get("networks", []) if n.strip()]:
            try:
                networks.append(str(ipaddress.ip_network(n, strict=False)))
            except ValueError:
                raise ConfigError(f"{where}.networks 有無效的網段：{n}") from None
        extra_args = c.get("extra_args", [])
        if not isinstance(extra_args, list) or not all(isinstance(a, str) for a in extra_args):
            raise ConfigError(f"{where}.extra_args 必須是字串陣列")
        keepalive = [k.strip() for k in c.get("keepalive", []) if isinstance(k, str) and k.strip()]
        for k in keepalive:
            try:
                parse_target(k)
            except ValueError as e:
                raise ConfigError(f"{where}.{e}") from None
        auto_routes = c.get("auto_routes", True)
        if not isinstance(auto_routes, bool):
            raise ConfigError(f"{where}.auto_routes 必須是 true 或 false")
        otp = c.get("otp", True)
        if not isinstance(otp, bool):
            raise ConfigError(f"{where}.otp 必須是 true 或 false")
        direct = c.get("direct", False)
        if not isinstance(direct, bool):
            raise ConfigError(f"{where}.direct 必須是 true 或 false")
        if direct and any(a.startswith(("--proxy", "-P")) for a in extra_args):
            raise ConfigError(f"{where} 設定 direct 時，extra_args 不能再指定 --proxy")
        if not auto_routes and not domains and not networks:
            raise ConfigError(f"{where} 關閉 auto_routes 時，至少要設定 domains 或 networks")
        conns.append(Connection(
            name=c["name"].strip(),
            server=c["server"].strip(),
            socks_port=_port(c.get("socks_port"), f"{where}.socks_port"),
            protocol=c.get("protocol", "pulse"),
            user=c.get("user", ""),
            domains=domains,
            networks=networks,
            auto_routes=auto_routes,
            extra_args=extra_args,
            keepalive=keepalive,
            otp=otp,
            direct=direct,
        ))

    cfg = Config(
        connections=conns,
        pac_port=_port(data.get("pac_port", 8079), "pac_port"),
        proxy_command=data.get("proxy_command", "ocproxy"),
    )

    names = [c.name for c in conns]
    if len(set(names)) != len(names):
        raise ConfigError("連線名稱（name）不可重複")
    ports = [c.socks_port for c in conns] + [cfg.pac_port]
    if len(set(ports)) != len(ports):
        raise ConfigError("socks_port 與 pac_port 不可重複")
    return cfg


def load(path=DEFAULT_PATH) -> Config:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise ConfigError(f"找不到設定檔 {path}（可參考 config.example.json）") from None
    except json.JSONDecodeError as e:
        raise ConfigError(f"設定檔 JSON 格式錯誤：{e}") from None
    return parse(data)
