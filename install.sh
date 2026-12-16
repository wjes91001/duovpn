#!/bin/bash
# duovpn 一鍵安裝（不需要管理員權限）。在終端機執行：
#   git clone https://github.com/wjes91001/duovpn.git ~/duovpn
#   bash ~/duovpn/install.sh [團隊設定檔路徑]
#
# 團隊設定檔（config.team.json）不放在 GitHub 上，由維護的人另外提供；
# 第一次安裝時把路徑當參數傳進來，沒給就找專案資料夾裡的 config.team.json，再沒有就用 config.example.json。
#
# 會依序：準備 Homebrew → 安裝 openconnect / ocproxy / Python → 安裝 duovpn
# → 建立設定檔（已存在就保留）→ 建立 ~/Applications/duovpn.app → 設定開機自動啟動 → 開啟 duovpn。
# 可以重複執行：更新時先 git -C ~/duovpn pull，再執行這支。

set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
TEAM_CONFIG="${1:-}"
DUO="${HOME}/.duovpn"
AGENT="${HOME}/Library/LaunchAgents/local.duovpn.menubar.plist"

step() { echo; echo "==> $*"; }
die() { echo; echo "✘ $*" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || die "duovpn 只支援 macOS"
[ -f "${HERE}/pyproject.toml" ] && [ -d "${HERE}/duovpn" ] || die "請確認拿到的是完整的 duovpn 資料夾"
if [ -n "${TEAM_CONFIG}" ] && [ ! -f "${TEAM_CONFIG}" ]; then
    die "找不到團隊設定檔：${TEAM_CONFIG}"
fi
xcode-select -p >/dev/null 2>&1 || die "缺少 Command Line Tools，請先執行：xcode-select --install（完成後再執行本腳本）"

step "1/6 準備 Homebrew"
BREW=""
for b in "$(command -v brew || true)" /opt/homebrew/bin/brew /usr/local/bin/brew "${HOME}/homebrew/bin/brew"; do
    if [ -n "${b}" ] && [ -x "${b}" ]; then BREW="${b}"; break; fi
done
if [ -z "${BREW}" ]; then
    echo "    找不到 Homebrew，安裝到 ~/homebrew（不需要管理員權限）"
    mkdir -p "${HOME}/homebrew"
    curl -fsSL https://github.com/Homebrew/brew/tarball/main | tar xz --strip-components 1 -C "${HOME}/homebrew"
    BREW="${HOME}/homebrew/bin/brew"
    grep -qs 'homebrew/bin/brew shellenv' "${HOME}/.zprofile" ||
        echo 'eval "$($HOME/homebrew/bin/brew shellenv)"' >> "${HOME}/.zprofile"
fi
eval "$("${BREW}" shellenv)"
echo "    ${BREW}"
if [ ! -w "$(brew --prefix)" ]; then
    die "Homebrew（$(brew --prefix)）不屬於你，無法安裝套件。請請它的擁有者執行：brew install openconnect ocproxy python"
fi

step "2/6 安裝 openconnect、ocproxy、Python"
missing=""
for pkg in openconnect ocproxy python; do
    brew list --versions "${pkg}" >/dev/null 2>&1 || missing="${missing} ${pkg}"
done
if [ -n "${missing}" ]; then
    case "$(brew --prefix)" in
        /opt/homebrew|/usr/local) ;;
        *) echo "    Homebrew 不在標準位置，需要從原始碼編譯，第一次可能要 20–60 分鐘，請耐心等候" ;;
    esac
    # shellcheck disable=SC2086
    HOMEBREW_NO_AUTO_UPDATE=1 brew install ${missing}
else
    echo "    已安裝"
fi
PY="$(brew --prefix)/bin/python3"
[ -x "${PY}" ] || die "找不到 Homebrew 的 python3（${PY}）"

step "3/6 安裝 duovpn"
if [ -x "${DUO}/venv/bin/python" ] && ! "${DUO}/venv/bin/python" -c '' 2>/dev/null; then
    rm -rf "${DUO}/venv"  # Python 升級後舊的 venv 會失效
fi
[ -x "${DUO}/venv/bin/python" ] || "${PY}" -m venv "${DUO}/venv"
"${DUO}/venv/bin/pip" install -q --disable-pip-version-check --upgrade "${HERE}[app]"
echo "    $("${DUO}/venv/bin/duovpn" --version)"

step "4/6 設定檔與 Chrome 擴充功能"
mkdir -p "${DUO}"
if [ -f "${DUO}/config.json" ]; then
    echo "    保留現有設定：${DUO}/config.json"
else
    template="${TEAM_CONFIG:-${HERE}/config.team.json}"
    if [ ! -f "${template}" ]; then
        template="${HERE}/config.example.json"
        echo "    沒有團隊設定檔，改用範本 config.example.json（需要自己填入伺服器與網段）"
    fi
    cp "${template}" "${DUO}/config.json"
    echo "    已建立 ${DUO}/config.json（之後要填入自己的 VPN 帳號）"
fi
chmod 600 "${DUO}/config.json"
rm -f "${DUO}/source"  # 舊版自動更新用的紀錄，已不需要
rm -rf "${DUO}/chrome-extension"
cp -R "${HERE}/chrome-extension" "${DUO}/chrome-extension"
echo "    擴充功能：${DUO}/chrome-extension"

step "5/6 建立 duovpn App 與開機自動啟動"
# 更新時先結束舊版。要加 -a：App 內的自動更新是由 App 啟動這支腳本，App 是它的祖先程序，
# macOS 的 pkill 預設會跳過祖先程序，不加的話舊版不會被結束，新版也就不會開啟
pkill -a -f 'duovpn.app/Contents/MacOS/duovpn' 2>/dev/null && sleep 2 || true
"${DUO}/venv/bin/duovpn" app | head -1
mkdir -p "$(dirname "${AGENT}")"
cat > "${AGENT}" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>local.duovpn.menubar</string>
    <key>ProgramArguments</key>
    <array><string>/usr/bin/open</string><string>-g</string><string>${HOME}/Applications/duovpn.app</string></array>
    <key>RunAtLoad</key><true/>
</dict>
</plist>
PLIST
launchctl bootout "gui/$(id -u)/local.duovpn.menubar" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "${AGENT}"  # 載入時會順便開啟 duovpn
echo "    已設定開機自動啟動"

step "6/6 檢查"
"${DUO}/venv/bin/duovpn" check | sed 's/^/    /' || true

cat <<EOF

✔ 安裝完成，螢幕右上角會出現「VPN 0/N」
  接下來：
  1. 點右上角的 VPN →「編輯設定…」，在各連線的 "user" 填入自己的 VPN 帳號，存檔
  2. 點 VPN →「重新載入設定」→「全部連線」：第一次會問密碼（存進鑰匙圈），之後只問 OTP
  3. Chrome：網址列輸入 chrome://extensions → 開啟「開發人員模式」→「載入未封裝項目」
     → 選 ${DUO}/chrome-extension（在選擇視窗按 ⌘⇧G 貼上路徑）
  詳細說明請看 INSTALL.md
EOF
