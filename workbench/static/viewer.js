/* Shows result files inside the page. In a Home Screen app, a file opened directly has no way back and no Share button. */
import { rows } from "./csv.js";
import { markdown } from "./markdown.js";
import { canShare, shareButton } from "./share.js";

const TEXT_LIMIT = 400000, BYTE_LIMIT = TEXT_LIMIT * 4; // a letter takes up to 4 bytes
const make = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids.filter(Boolean)); return n; };
const box = make("dialog", { id: "viewer" });
document.body.append(box);
let shown = 0;

export const close = () => { if (box.open) history.back(); };
addEventListener("popstate", () => { if (box.open) box.close(); });
box.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
box.addEventListener("close", () => { shown++; box.replaceChildren(); });

async function get(url, headers = {}) {
  let res;
  try { res = await fetch(url, { headers }); } catch { throw new Error("连接不上电脑。请关闭预览后再试。"); }
  if (res.ok) return res;
  const { detail } = await res.json().catch(() => ({}));
  throw new Error(detail || "Couldn't load the file (" + res.status + ").");
}

const picture = (src, alt) => {
  const img = make("img", { src, alt, loading: "lazy", className: "sheet" });
  img.addEventListener("error", () => { if (img.isConnected) img.replaceWith(make("p", { className: "error", textContent: alt + " 无法显示。" })); });
  return img;
};

async function fill(place, file) {
  const direct = file.url + "?view=1";
  if (file.view === "image") return place.append(picture(direct, file.name));
  if (file.view === "video" || file.view === "audio") return place.append(make(file.view, { src: direct, controls: true, playsInline: true }));
  if (file.view === "pages") {
    const { pages } = await (await get(file.preview)).json();
    const sheets = Array.from({ length: pages }, (_, i) => picture(file.preview + "?page=" + (i + 1), "第 " + (i + 1)));
    return place.append(...sheets, make("p", { className: "hint", textContent: pages === 1 ? "1 页" : pages + " 页" }));
  }
  const big = file.size > BYTE_LIMIT, res = await get(direct, big ? { Range: "bytes=0-" + (BYTE_LIMIT - 1) } : {});
  const whole = new TextDecoder().decode(await res.arrayBuffer()), text = whole.slice(0, TEXT_LIMIT);
  let cut = big || whole.length > text.length;
  if (/\.md$/i.test(file.name)) place.append(markdown(text));
  else if (/\.csv$/i.test(file.name)) {
    const read = rows(text);
    cut ||= read.cut;
    const table = make("table", {}, ...read.rows.map((r, i) => make("tr", {}, ...r.map((c) => make(i ? "td" : "th", { textContent: c })))));
    if (read.rows.length && !cut) {
      const count = Math.max(0, read.rows.length - 1);
      place.append(make("p", { className: "csv-note", textContent: "CSV　·　" + count + " 行数据　·　" + read.rows[0].length + " 列" }));
    }
    place.append(make("div", { className: "scroll csv" }, table));
  } else place.append(make("pre", { textContent: text }));
  if (cut) place.append(make("p", { className: "notice", textContent: "仅显示部分内容。请保存文件查看全文。" }));
}

/* file: { name, size, url, preview, view, key } */
export function view(file) {
  const mine = ++shown;
  const error = make("p", { className: "error", role: "alert" });
  const wait = make("p", { className: "hint", textContent: /\.(doc|xls|ppt|od|rtf)/i.test(file.name) ? "正在准备预览，首次打开可能需要半分钟…" : "加载中…" });
  const place = make("div", { className: "sheets" }, wait);
  // a tap switches between fitting the screen and large enough to read small print
  place.addEventListener("click", (e) => {
    if (!e.target.matches("img.sheet")) return;
    const x = e.offsetX / e.target.clientWidth, y = e.offsetY / e.target.clientHeight;
    place.classList.toggle("large");
    const at = e.target.getBoundingClientRect(), frame = place.getBoundingClientRect();
    place.scrollBy(at.left + x * at.width - frame.left - frame.width / 2, at.top + y * at.height - frame.top - frame.height / 2);
  });
  box.replaceChildren(make("header", {},
    make("button", { type: "button", className: "act", textContent: "关闭", onclick: close }),
    make("strong", { textContent: file.name }),
    make("a", { className: "act", href: file.url, download: file.name, textContent: "保存" }),
    canShare && shareButton("viewer " + file.key, [file], (words) => { error.textContent = words; })), error, place);
  history.pushState({ viewer: true }, "");
  box.showModal();
  fill(place, file).catch((err) => { if (mine === shown) error.textContent = err.message; }).finally(() => wait.remove());
}
