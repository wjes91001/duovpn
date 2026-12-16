#!/bin/bash
# 移除 duovpn。設定檔與鑰匙圈密碼預設保留；加上 --all 一併刪除。
set -uo pipefail
DUO="${HOME}/.duovpn"

launchctl bootout "gui/$(id -u)/local.duovpn.menubar" 2>/dev/null
rm -f "${HOME}/Library/LaunchAgents/local.duovpn.menubar.plist"
pkill -f 'duovpn.app/Contents/MacOS/duovpn' 2>/dev/null
rm -rf "${HOME}/Applications/duovpn.app" "${DUO}/venv" "${DUO}/state" "${DUO}/chrome"
echo "✔ 已移除 duovpn App、開機自動啟動與程式"

if [ "${1:-}" = "--all" ]; then
    while security delete-generic-password -s duovpn >/dev/null 2>&1; do :; done
    rm -rf "${DUO}"
    echo "✔ 已刪除設定檔、紀錄檔與鑰匙圈裡的 VPN 密碼"
else
    echo "  保留：${DUO}/config.json、紀錄檔、鑰匙圈密碼（要一併刪除請加 --all）"
fi
echo "  另外請手動：到 chrome://extensions 移除「duovpn 分流」；~/.ssh/config 若有 Include ~/.ssh/duovpn_config 請刪掉"
