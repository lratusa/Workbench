/* Share the file itself. A raw download can strand an iPhone Home Screen app
   on a system file page with no browser bar. iPad may report a Mac user agent. */
export const useFileSheet = navigator.standalone === true || /iP(hone|ad|od)/i.test(navigator.userAgent)
  || (/Mac/i.test(navigator.platform + " " + navigator.userAgent)
      && (navigator.maxTouchPoints > 0 || /\bMobile\//i.test(navigator.userAgent)));
export const canShare = typeof navigator.share === "function" && typeof navigator.canShare === "function";
const AGAIN = "再点一次";
export const LIMIT = 100 * 1024 * 1024;
const items = new Map(); // job buttons are redrawn during polling

function label(item, words, busy = false) {
  Object.assign(item, { words, busy });
  item.button.textContent = words;
  item.button.ariaLabel = words + item.suffix;
  item.button.disabled = busy;
}

// Keep memory bounded even if a server ignores Range or omits Content-Length.
export async function readBytes(res, limit) {
  if (!res.body) {
    if (res.headers.get("Content-Length") === "0") return { parts: [], cut: false };
    throw new Error("无法读取文件，请返回后重试。");
  }
  const reader = res.body.getReader(), parts = [];
  let left = limit;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) return { parts, cut: false };
      if (value.byteLength > left) {
        if (left) parts.push(value.slice(0, left));
        await reader.cancel().catch(() => {});
        return { parts, cut: true };
      }
      parts.push(value);
      left -= value.byteLength;
    }
  } finally { reader.releaseLock(); }
}

async function load({ url, name }, signal, remaining) {
  const res = await fetch(url, { signal });
  if (res.status === 401 && !signal.aborted) window.dispatchEvent(new Event("workbench-lock"));
  if (!res.ok) throw new Error(res.status === 401 ? "请先解锁工作台。" : "无法加载 " + name + "。请重试。");
  if (Number(res.headers.get("Content-Length")) > remaining) {
    await res.body?.cancel();
    throw new Error("文件太大，无法在此分享。");
  }
  const { parts, cut } = await readBytes(res, remaining);
  if (cut) throw new Error("文件太大，无法在此分享。");
  return new File(parts, name, { type: (res.headers.get("Content-Type") || "").split(";")[0] });
}

async function share(key, list, say) {
  const item = items.get(key);
  if (!item || item.busy || !item.button.isConnected) return;
  const again = item.words === AGAIN;
  say("");
  try {
    if (!item.files) {
      const files = [];
      let remaining = LIMIT;
      if (list.reduce((n, f) => n + f.size, 0) > remaining) throw new Error("文件太大，无法在此分享。");
      label(item, "准备中…", true);
      for (const file of list) {
        const data = await load(file, item.controller.signal, remaining);
        if (items.get(key) !== item) return;
        if (!item.button.isConnected) return forgetShare(key);
        remaining -= data.size;
        files.push(data);
      }
      item.files = files;
    }
    if (!navigator.canShare({ files: item.files })) throw new Error(list.length > 1
      ? "请逐个分享文件。" : "此设备不支持分享这类文件。");
    label(item, item.name, true);
    await navigator.share({ files: item.files });
  } catch (err) {
    if (items.get(key) !== item) return;
    // iOS can withdraw user activation while a file loads. Keep it for one
    // direct tap, but never open the sheet after the viewer or job was closed.
    if (err.name === "NotAllowedError" && item.files && !again) {
      label(item, AGAIN);
      say("文件已就绪，请再点一次分享按钮。");
      return;
    }
    if (err.name !== "AbortError") say(err.name === "Error" ? err.message :
      err.name === "TypeError" && !item.files ? "无法连接电脑，请重试。" : "无法分享，请重试。");
  }
  if (items.get(key) === item) {
    item.files = null;
    label(item, item.name);
  }
}

/* list: [{ url, name, size }] */
export function shareButton(key, list, say, name = "分享") {
  const item = items.get(key) || { name, words: name, busy: false, files: null, controller: new AbortController() };
  items.set(key, item);
  item.button = Object.assign(document.createElement("button"), { type: "button", className: "act" });
  item.suffix = list.length === 1 ? " " + list[0].name : "";
  item.button.addEventListener("click", () => share(key, list, say));
  label(item, item.words, item.busy);
  return item.button;
}

export function forgetShare(key) {
  const item = items.get(key);
  items.delete(key);
  item?.controller.abort();
}
export function forgetDetachedShares() {
  for (const [key, item] of items) if (!item.button.isConnected) forgetShare(key);
}
export const forgetShares = () => { for (const key of items.keys()) forgetShare(key); };
