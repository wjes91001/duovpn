// duovpn 分流：每 30 秒向本機 duovpn 取得 PAC，內容有變就套用到 Chrome 的代理設定。
// - 用 pacScript.data（PAC 內容）而不是 url：Chrome 會快取 PAC 網址，連線後新拿到的路由不會即時生效。
// - duovpn 沒在執行（連續 MAX_FAILURES 次取不到 PAC）時清除設定，Chrome 回到系統預設（直接連線），一般網站不受影響。
//   只失敗一次不清除：清除後內部網域會改成直接連線，本機 DNS 查不到，畫面會變成「找不到伺服器 IP 位址」。
// - 點工具列圖示可暫停 / 恢復。

const PAC_URL = "http://127.0.0.1:8079/proxy.pac";
const MAX_FAILURES = 3; // 每 30 秒一次，約 1 分半都取不到 PAC 才視為 duovpn 已停止
let lastApplied = null; // 目前套用中的 PAC 內容；null 表示未套用

async function isEnabled() {
  const { enabled = true } = await chrome.storage.local.get("enabled");
  return enabled;
}

async function fetchPac() {
  try {
    const res = await fetch(PAC_URL, { cache: "no-store" });
    if (!res.ok) return null;
    const text = await res.text();
    return text.includes("FindProxyForURL") ? text : null;
  } catch {
    return null; // duovpn 沒在執行
  }
}

async function setBadge(text, color, title) {
  await chrome.action.setBadgeText({ text });
  if (color) await chrome.action.setBadgeBackgroundColor({ color });
  await chrome.action.setTitle({ title });
}

async function refresh() {
  if (!(await isEnabled())) {
    await chrome.proxy.settings.clear({ scope: "regular" });
    lastApplied = null;
    return setBadge("OFF", "#888888", "duovpn 分流：已暫停（點一下恢復）");
  }
  const pac = await fetchPac();
  if (!pac) {
    // 失敗次數存在 storage：service worker 重啟後 lastApplied 會歸零，不能靠記憶體裡的變數
    const { failures = 0 } = await chrome.storage.local.get("failures");
    await chrome.storage.local.set({ failures: failures + 1 });
    if (failures + 1 < MAX_FAILURES) return; // 暫時取不到：保留目前的設定
    await chrome.proxy.settings.clear({ scope: "regular" });
    lastApplied = null;
    return setBadge("", null, "duovpn 分流：duovpn 未執行，目前直接連線（點一下暫停）");
  }
  await chrome.storage.local.set({ failures: 0 });
  if (pac !== lastApplied) {
    await chrome.proxy.settings.set({
      value: { mode: "pac_script", pacScript: { data: pac, mandatory: false } },
      scope: "regular",
    });
    lastApplied = pac;
  }
  await setBadge("VPN", "#1a7f37", "duovpn 分流：啟用中（點一下暫停）");
}

chrome.action.onClicked.addListener(async () => {
  await chrome.storage.local.set({ enabled: !(await isEnabled()) });
  await refresh();
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === "refresh") refresh();
});

function start() {
  chrome.alarms.create("refresh", { periodInMinutes: 0.5 });
  refresh();
}
chrome.runtime.onInstalled.addListener(start);
chrome.runtime.onStartup.addListener(start);
// service worker 被喚醒時 lastApplied 會重設，第一次 refresh 會重新套用一次，不影響結果
refresh();
