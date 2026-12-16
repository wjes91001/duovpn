"""產生 PAC 檔，並用本機 HTTP 伺服器提供（macOS 不再支援 file:// 的 PAC）。

每次有人讀取 PAC 都重新產生，所以連線後才拿到的伺服器路由會立刻生效。
"""

import ipaddress
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Set, Tuple

from .config import Config, Connection
from .routes import Routes


def _merge(a: List[str], b: List[str]) -> List[str]:
    return a + [x for x in b if x not in a]


def effective_routes(conn: Connection, discovered: Optional[Routes]) -> Tuple[List[str], List[str]]:
    """手動設定 + 伺服器推送（auto_routes 開啟時）的網域與網段。"""
    domains, networks = list(conn.domains), list(conn.networks)
    if conn.auto_routes and discovered:
        domains = _merge(domains, discovered.domains)
        networks = _merge(networks, discovered.networks)
    return domains, networks


def _rules(cfg: Config, discovered: Dict[str, Routes], active: Optional[Set[str]]):
    """所有分流規則，依比對優先順序排好：(自動?, 種類, 網域或網段, 連線)。

    兩條連線的規則可能重疊（例如兩台伺服器都推送 10.0.0.0/22，或兩條備援連線設了同一台主機）。
    先排設定檔的手動規則（以它為準），再排伺服器推送的；同一層內越精確的越前面，再依設定檔順序。
    active 不是 None 時只算已連線的連線：UK 沒連時，同一台主機會改由 UK2 處理。
    """
    rules = []
    for order, c in enumerate(cfg.connections):
        if active is not None and c.name not in active:
            continue
        found = discovered.get(c.name) if c.auto_routes else None
        sources = [(False, c.domains, c.networks)]
        if found:
            sources.append((True, found.domains, found.networks))
        for auto, domains, networks in sources:
            for d in domains:
                rules.append(((auto, -(d.count(".") + 1) * 8, order), "domain", d, c))
            for n in networks:
                net = ipaddress.ip_network(n)
                if net.version == 4:
                    rules.append(((auto, -net.prefixlen, order), "network", net, c))
    rules.sort(key=lambda r: r[0])
    return [(key[0], kind, value, c) for key, kind, value, c in rules]


def candidates(cfg: Config, host: str, discovered: Optional[Dict[str, Routes]] = None,
               active: Optional[Set[str]] = None) -> List[Connection]:
    """和 PAC 相同的規則：host 該走哪些連線（優先的在前，不重複）。"""
    host = host.strip("[]").lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    result: List[Connection] = []
    for _, kind, value, c in _rules(cfg, discovered or {}, active):
        if kind == "network":
            hit = ip is not None and ip.version == 4 and ip in value
        else:
            hit = ip is None and (host == value or host.endswith("." + value))
        if hit and c not in result:
            result.append(c)
    return result


def build_pac(cfg: Config, discovered: Optional[Dict[str, Routes]] = None,
              active: Optional[Set[str]] = None) -> str:
    discovered = discovered or {}
    lines = [
        "function FindProxyForURL(url, host) {",
        "  host = host.toLowerCase();",
        # 只對 IP 字面值比對網段，避免 PAC 對每個網域都做 DNS 查詢
        "  var isIp = /^\\d+\\.\\d+\\.\\d+\\.\\d+$/.test(host);",
    ]
    rules = []
    for auto, kind, value, c in _rules(cfg, discovered, active):
        if kind == "domain":
            cond = f"host == {json.dumps(value)} || dnsDomainIs(host, {json.dumps('.' + value)})"
        else:
            cond = (f"isIp && isInNet(host, {json.dumps(str(value.network_address))}, "
                    f"{json.dumps(str(value.netmask))})")
        rules.append((auto, None, None, cond, c))

    seen = set()
    for auto, _, _, cond, c in rules:
        if cond in seen:  # 同一條規則已由優先的連線處理
            continue
        seen.add(cond)
        # 只給 SOCKS5，不要加「SOCKS」(v4) 備援：ocproxy 只支援 SOCKS5，v4 必定失敗；而且 Chrome 用
        # SOCKS4 時會在本機解析網域，內部網域查不到，SOCKS5 偶爾失敗時就會變成誤導的
        # 「找不到伺服器 IP 位址」（ERR_NAME_NOT_RESOLVED），還會讓 Chrome 把正常的 SOCKS5 標成壞的。
        proxy = f"SOCKS5 127.0.0.1:{c.socks_port}"
        lines.append(f"  if ({cond}) return {json.dumps(proxy)};  // {c.name}{' (auto)' if auto else ''}")
    for c in cfg.connections:
        if active is not None and c.name not in active:
            lines.append(f"  // {c.name}: not connected")
        elif not any(r[4] is c for r in rules):
            lines.append(f"  // {c.name}: no routes yet")
    lines += ['  return "DIRECT";', "}", ""]
    # Chrome 擴充功能的 pacScript.data 只接受 ASCII：連線名稱等非 ASCII 字元轉成 \uXXXX
    return "\n".join(lines).encode("ascii", "backslashreplace").decode("ascii")


def serve_pac(port: int, render: Callable[[], str]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = render().encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
