"""把各連線的 VPN 密碼存在 macOS 鑰匙圈（服務名稱 duovpn、帳號為連線名稱）。

寫入用 keyring 套件（密碼不會出現在指令列參數裡）；讀取在沒有 keyring 時改用系統的
security 指令，所以用內建 Python 執行 CLI 也讀得到。
"""

import subprocess
from typing import Optional

SERVICE = "duovpn"


class KeychainError(Exception):
    pass


def get_password(name: str) -> Optional[str]:
    try:
        import keyring
        return keyring.get_password(SERVICE, name)
    except ImportError:
        pass
    result = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return result.stdout.rstrip("\n") if result.returncode == 0 else None


def set_password(name: str, password: str) -> None:
    try:
        import keyring
    except ImportError:
        raise KeychainError("儲存密碼需要 keyring 套件，請改用 ~/.duovpn/venv/bin/duovpn 執行") from None
    keyring.set_password(SERVICE, name, password)


def delete_password(name: str) -> bool:
    try:
        import keyring
        from keyring.errors import PasswordDeleteError
    except ImportError:
        raise KeychainError("刪除密碼需要 keyring 套件，請改用 ~/.duovpn/venv/bin/duovpn 執行") from None
    try:
        keyring.delete_password(SERVICE, name)
        return True
    except PasswordDeleteError:
        return False
