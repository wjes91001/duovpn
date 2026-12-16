"""產生 PAC 檔，並用本機 HTTP 伺服器提供（macOS 不再支援 file:// 的 PAC）。

每次有人讀取 PAC 都重新產生，所以連線後才拿到的伺服器路由會立刻生效。
"""

import ipaddress
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional, Tuple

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


def build_pac(cfg: Config, discovered: Optional[Dict[str, Routes]] = None) -> str:
    discovered = discovered or {}
    lines = [
        "function FindProxyForURL(url, host) {",
        "  host = host.toLowerCase();",
        # 只對 IP 字面值比對網段，避免 PAC 對每個網域都做 DNS 查詢
        "  var isIp = /^\\d+\\.\\d+\\.\\d+\\.\\d+$/.test(host);",
    ]
    # 兩條連線的規則可能重疊（例如兩台伺服器都推送 10.0.0.0/22）。PAC 由上而下比對，
    # 所以先排設定檔的手動規則（以它為準），再排伺服器推送的；同一層內越精確的越前面。
    rules = []  # (自動?, -精確度, 順序, 條件, 連線)
    for order, c in enumerate(cfg.connections):
        found = discovered.get(c.name) if c.auto_routes else None
        sources = [(False, c.domains, c.networks)]
        if found:
            sources.append((True, found.domains, found.networks))
        for auto, domains, networks in sources:
            for d in domains:
                cond = f"host == {json.dumps(d)} || dnsDomainIs(host, {json.dumps('.' + d)})"
                rules.append((auto, -(d.count(".") + 1) * 8, order, cond, c))
            for n in networks:
                net = ipaddress.ip_network(n)
                if net.version == 4:
                    cond = (f"isIp && isInNet(host, {json.dumps(str(net.network_address))}, "
                            f"{json.dumps(str(net.netmask))})")
                    rules.append((auto, -net.prefixlen, order, cond, c))

    seen = set()
    for auto, _, _, cond, c in sorted(rules, key=lambda r: r[:3]):
        if cond in seen:  # 同一條規則已由優先的連線處理
            continue
        seen.add(cond)
        proxy = f"SOCKS5 127.0.0.1:{c.socks_port}; SOCKS 127.0.0.1:{c.socks_port}"
        lines.append(f"  if ({cond}) return {json.dumps(proxy)};  // {c.name}{' (auto)' if auto else ''}")
    for c in cfg.connections:
        if not any(r[4] is c for r in rules):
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
