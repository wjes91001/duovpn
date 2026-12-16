# duovpn

> 完整安裝教學（INSTALL.md）請向維護的人索取；打包給同事：`bash scripts/make-dist.sh`

同時連兩條（或更多條）VPN，**全程不需要 root**。

原理：openconnect 加上 `--script-tun`，不建立 utun 網卡，改把封包交給使用者空間的
`ocproxy`，由它在 `127.0.0.1` 開 SOCKS 代理。每條連線一個 port，再用 PAC 檔依網域或網段分流。

限制：只有會套用系統代理設定的程式（瀏覽器、多數 GUI App）會自動走 VPN；
命令列工具要自己設定代理，例如 `curl --socks5-hostname 127.0.0.1:1080`、`ssh -o ProxyCommand='nc -X 5 -x 127.0.0.1:1080 %h %p'`。

## 安裝

```bash
brew install openconnect ocproxy      # Homebrew 本身需要管理員安裝
pipx install git+https://github.com/wjes91001/duovpn.git
mkdir -p ~/.duovpn && cp config.example.json ~/.duovpn/config.json
```

修改 `~/.duovpn/config.json`：每條連線的 `server`、`user`、`socks_port`，以及要走這條的 `domains` / `networks`。
Ivanti / Pulse Secure 使用 `"protocol": "pulse"`。

## 更新

選單列 App 開啟時（之後每 6 小時）會檢查 GitHub 上的版本，有新版會詢問是否更新：下載 GitHub 的 zip 到 `~/.duovpn/src` 再執行 install.sh，不需要 git。
發布新版：調高 `duovpn/__init__.py` 的 `__version__`，commit 後 push。

pipx 安裝的話：

```bash
pipx upgrade duovpn
# 若沒有抓到新版，強制重新安裝：
pipx install --force git+https://github.com/wjes91001/duovpn.git
```

## 使用

```bash
duovpn check      # 檢查工具、port、設定
duovpn up         # 依序登入（可輸入密碼 / MFA），然後同時連線
duovpn up company-a   # 只連其中一條
duovpn pac        # 印出 PAC 內容
```

連線後到「系統設定 → 網路 → 目前網路 → 詳細資訊 → 代理伺服器」，開啟「自動代理設定」，填入
`http://127.0.0.1:8079/proxy.pac`。Ctrl-C 會中斷所有連線。紀錄檔在 `~/.duovpn/logs/`。

## 測試

```bash
python3 -m unittest
```
