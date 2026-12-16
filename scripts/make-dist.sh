#!/bin/bash
# 打包成 duovpn.zip 給同事：只包含程式與範本，不含任何個人設定、帳號或密碼。
# 用於無法存取 GitHub 的同事；能存取的話，請他 git clone，再另外提供 config.team.json。
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-${HOME}/Desktop/duovpn.zip}"
TMP="$(mktemp -d)"
trap 'rm -rf "${TMP}"' EXIT

mkdir "${TMP}/duovpn"
for f in duovpn chrome-extension docs tests install.sh uninstall.sh pyproject.toml \
         config.team.json config.example.json README.md INSTALL.md; do
    [ -e "${HERE}/${f}" ] && cp -R "${HERE}/${f}" "${TMP}/duovpn/"
done
find "${TMP}" \( -name '__pycache__' -o -name '*.egg-info' -o -name '.DS_Store' \) -prune -exec rm -rf {} +
if grep -rqE '"user": *"[^"]+"' "${TMP}/duovpn/config.team.json" 2>/dev/null; then
    echo "✘ config.team.json 裡有填帳號，請先清空再打包" >&2; exit 1
fi
rm -f "${OUT}"
(cd "${TMP}" && zip -qr "${OUT}" duovpn)
echo "✔ ${OUT}"
unzip -l "${OUT}" | tail -1
