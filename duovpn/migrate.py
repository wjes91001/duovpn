"""更新版本時，把團隊範本建議的參數補進每個人既有的設定檔。

每個人的設定檔連線名稱、帳號、port 都可能不同，所以用 VPN 伺服器位址（server）對應：
範本 config.team.json 的 "server_defaults" 記錄各伺服器建議的參數，例如

    "server_defaults": {
      "https://59.124.245.200": {"otp": false, "direct": true}
    }

只補上設定檔裡「還沒寫」的參數；name、user、socks_port 不會動，使用者自己設過的值也不覆蓋。
"""

import json
import os
import shutil
import time
from typing import Dict, List, Tuple
from urllib.parse import urlsplit

from .config import ConfigError, parse

# 只允許補這些參數：範本寫錯也不會改到帳號、port 這類個人設定
MERGEABLE = ("otp", "direct", "auto_routes", "keepalive", "extra_args", "domains", "networks")


def server_key(server: str) -> Tuple[str, int]:
    """https://1.2.3.4、1.2.3.4、https://1.2.3.4:443/ 都視為同一台。"""
    parts = urlsplit(server.strip() if "://" in server else f"https://{server.strip()}")
    return (parts.hostname or "").lower(), parts.port or 443


def merge_defaults(data: dict, defaults: Dict[str, dict]) -> List[str]:
    """就地修改 data，回傳做了哪些變更（給使用者看）。"""
    table = {server_key(s): v for s, v in defaults.items() if isinstance(v, dict)}
    changes = []
    for conn in data.get("connections", []):
        if not isinstance(conn, dict) or not isinstance(conn.get("server"), str):
            continue
        wanted = table.get(server_key(conn["server"]), {})
        for key, value in wanted.items():
            if key in MERGEABLE and key not in conn:
                conn[key] = value
                changes.append(f"{conn.get('name', conn['server'])}：加上 \"{key}\": {json.dumps(value)}")
    return changes


def upgrade_file(path: str, template_path: str) -> List[str]:
    """依範本更新設定檔；有變更才寫入，寫入前先備份。回傳變更清單。"""
    try:
        with open(template_path, encoding="utf-8") as f:
            defaults = json.load(f).get("server_defaults", {})
    except FileNotFoundError:
        return []
    except json.JSONDecodeError as e:
        raise ConfigError(f"範本 {template_path} JSON 格式錯誤：{e}") from None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise ConfigError(f"設定檔 JSON 格式錯誤，未自動更新：{e}") from None

    changes = merge_defaults(data, defaults)
    if not changes:
        return []
    parse(data)  # 更新後的設定必須仍然有效，否則不寫入
    backup = f"{path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(path, backup)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    changes.append(f"原本的設定已備份到 {backup}")
    return changes
