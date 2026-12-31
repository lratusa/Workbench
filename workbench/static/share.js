/* The phone's share sheet: forward files, open them in another app, print them. Browsers allow it only on https.
   iOS opens the sheet only shortly after a tap. If loading took longer, the button asks for a second tap. */
export const canShare = !!navigator.canShare;
const AGAIN = "点按分享";
const items = new Map(); // outlives the buttons, which are redrawn while a job is on screen

function label(item, words, busy = false) {
  Object.assign(item, { words, busy });
  item.button.textContent = words;
  item.button.disabled = busy;
}

async function load({ url, name }) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(res.status === 401 ? "请先解锁工作台。" : "无法加载 " + name + "。请重试。");
  const blob = await res.blob();
  return new File([blob], name, { type: blob.type.split(";")[0] });
}

async function share(key, list, say) {
  const item = items.get(key), again = item.words === AGAIN;
  say("");
  try {
    if (!item.files) {
      label(item, "加载中…", true);
      const files = [];
      for (const file of list) {
        files.push(await load(file));
        if (items.get(key) !== item) return; // they left this job meanwhile
      }
      item.files = files;
    }
    label(item, item.name);
    if (!navigator.canShare({ files: item.files })) throw new Error("当前设备无法分享" + (list.length > 1 ? "多个文件。请分别分享。" : "该类型文件。请使用保存。"));
    await navigator.share({ files: item.files });
    item.files = null;
  } catch (err) {
    if (items.get(key) !== item) return;
    if (err.name === "NotAllowedError" && item.files && !again) return label(item, AGAIN);
    label(item, item.name);
    if (err.name === "AbortError") return; // closed the sheet
    say(err.name === "Error" ? err.message : err.name === "TypeError" && !item.files ? "无法连接电脑，请重试。" : "分享失败，请重试或保存文件。");
  }
}

/* list: [{ url, name }] */
export function shareButton(key, list, say, name = "分享") {
  const item = items.get(key) || { name, words: name, busy: false, files: null };
  items.set(key, item);
  item.button = Object.assign(document.createElement("button"), { type: "button", className: "act" });
  if (list.length === 1) item.button.ariaLabel = "分享 " + list[0].name;
  item.button.addEventListener("click", () => share(key, list, say));
  label(item, item.words, item.busy);
  return item.button;
}
export const forgetShares = () => items.clear();
