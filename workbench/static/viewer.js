import { ui } from "./locale.js";
/* Shows result files inside the page. In a Home Screen app, a file opened directly has no way back and no Share button. */
import { rows } from "./csv.js";
import { markdown } from "./markdown.js";
import { canShare, forgetShare, LIMIT, readBytes, shareButton, useFileSheet } from "./share.js";

const TEXT_LIMIT = 400000, BYTE_LIMIT = TEXT_LIMIT * 4; // a letter takes up to 4 bytes
const make = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids.filter(Boolean)); return n; };
const box = make("dialog", { id: "viewer" });
document.body.append(box);
let preview, returning;
box.setAttribute("aria-labelledby", "viewer-name");

function dismiss() {
  if (!preview) return;
  const { token, controller } = preview;
  preview = null;
  if (box.open) box.close();
  controller.abort();
  forgetShare(token);
  box.replaceChildren();
}

// Opening a second picture must not race the previous history.back().
// Some Home Screen apps ignore back(), so never require it to close the UI.
function markPreview() {
  try {
    // A restored tab or a WebView that ignored back() may have a stale marker.
    const state = { wbFile: preview.token };
    if (history.state?.wbFile) history.replaceState(state, "");
    else history.pushState(state, "");
  } catch { /* The visible button still works. */ }
}

function returned(delayed = false) {
  if (!returning) return;
  const { url, timer, next } = returning;
  clearTimeout(timer);
  if (url !== location.href) {
    returning = null;
    dismiss();
    return;
  }
  if (delayed) {
    // A Home Screen app can postpone or ignore history traversal. Let the
    // user open another file, but keep just one unacknowledged back().
    returning.delayed = true;
    returning.next = null;
  } else {
    returning = null;
    if (preview && history.state?.wbFile !== preview.token) markPreview();
  }
  next?.();
}

export function close() {
  if (returning) {
    returning.next = null;
    if (returning.url !== location.href) returned();
  }
  if (!preview) return;
  const ours = history.state?.wbFile === preview.token;
  dismiss();
  if (ours && !returning) {
    returning = { url: location.href, timer: setTimeout(() => returned(true), 300) };
    try { history.back(); } catch { returned(); }
  }
}
window.addEventListener("popstate", () => {
  if (returning) returned();
  else if (history.state?.wbFile !== preview?.token) dismiss();
});
box.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
box.addEventListener("close", () => { if (preview && !box.open) close(); });

async function get(url, signal, headers = {}) {
  let res;
  try { res = await fetch(url, { signal, headers }); } catch { throw new Error(ui("Can’t reach the PC. Go back and try again.", "连接不上电脑。请返回后再试。")); }
  if (res.ok) return res;
  if (res.status === 401 && !signal.aborted) window.dispatchEvent(new Event("workbench-lock"));
  const { detail } = await res.json().catch(() => ({}));
  throw new Error(detail || ui("Couldn’t load the file (", "无法加载文件（") + res.status + ui(").", "）。"));
}

const picture = (src, alt) => {
  const img = make("img", { src, alt, loading: "lazy", className: "sheet" });
  img.addEventListener("error", () => { if (img.isConnected) img.replaceWith(make("p", { className: "error", textContent: alt + ui(" couldn’t be displayed. Go back and try again.", " 无法显示，请返回后重试。") })); });
  return img;
};

function showMedia(place, file, src, signal) {
  const photo = file.view === "image";
  const media = photo ? make("img", { alt: file.name, className: "sheet", hidden: true }) :
    make(file.view, { controls: true, playsInline: true, preload: "metadata" });
  return new Promise((done) => {
    media.addEventListener(photo ? "load" : "loadedmetadata", () => {
      media.hidden = false;
      done();
    }, { once: true, signal });
    media.addEventListener("error", () => {
      media.replaceWith(make("p", { className: "error", role: "alert", textContent: ui("Can’t preview this file. Go back and try again.", "无法预览此文件，请返回后重试。") }));
      done();
    }, { once: true, signal });
    signal.addEventListener("abort", () => {
      if (!photo) media.pause();
      media.removeAttribute("src");
      if (!photo) media.load();
      done();
    }, { once: true });
    place.append(media);
    media.src = src;
  });
}

async function fill(place, file, signal) {
  const direct = file.url + "?view=1";
  if (["image", "video", "audio"].includes(file.view)) return showMedia(place, file, direct, signal);
  if (file.view === "pages") {
    const { pages } = await (await get(file.preview, signal)).json();
    const sheets = Array.from({ length: pages }, (_, i) => picture(file.preview + "?page=" + (i + 1), ui("Turn ", "第 ") + (i + 1)));
    return place.append(...sheets, make("p", { className: "hint", textContent: pages === 1 ? ui("1 page", "1 页") : pages + ui(" pages", " 页") }));
  }
  const big = file.size > BYTE_LIMIT, res = await get(direct, signal, big ? { Range: "bytes=0-" + (BYTE_LIMIT - 1) } : {});
  const data = await readBytes(res, BYTE_LIMIT);
  const whole = await new Blob(data.parts).text(), text = whole.slice(0, TEXT_LIMIT);
  let cut = big || data.cut || whole.length > text.length;
  if (/\.md$/i.test(file.name)) place.append(markdown(text));
  else if (/\.csv$/i.test(file.name)) {
    const read = rows(text);
    cut ||= read.cut;
    const table = make("table", {}, ...read.rows.map((r, i) => make("tr", {}, ...r.map((c) => make(i ? "td" : "th", { textContent: c })))));
    if (read.rows.length && !cut) {
      const count = Math.max(0, read.rows.length - 1);
      place.append(make("p", { className: "csv-note", textContent: ui("CSV · ", "CSV　·　") + count + ui(" rows · ", " 行数据　·　") + read.rows[0].length + ui(" columns", " 列") }));
    }
    place.append(make("div", { className: "scroll csv" }, table));
  } else place.append(make("pre", { textContent: text }));
  if (cut) place.append(make("p", { className: "notice", textContent: ui("Partial preview. Save the file to see the full content.", "仅显示部分内容。请保存文件查看全文。") }));
}

// On iPhone the Save button opens the system share sheet over an in-app
// preview. Cancelling, losing the network or lacking Share all leave a way back.
export function saveAction(file, className = "act", label = ui("Save", "保存")) {
  const props = { className, textContent: label, ariaLabel: label + " " + file.name };
  return useFileSheet
    ? make("button", { ...props, type: "button", onclick: () => view(file, true) })
    : make("a", { ...props, href: file.url, download: file.name });
}

// A browser tab can download types rejected by Web Share. Copy only a
// same-origin, authenticated file address and only on an explicit tap.
function downloadHelp(file) {
  const note = make("p", { className: "hint", role: "status", textContent: ui("Sign in to Workbench in Safari, then paste the link to download. Keep this link private.", "请先在 Safari 登录工作台，再粘贴地址下载。地址仅供自己使用。") });
  const button = make("button", { type: "button", className: "copy-download", textContent: ui("Copy download link", "复制下载地址") });
  const help = make("div", { className: "download-help" }, button, note);
  button.onclick = async () => {
    const url = new URL(file.url, location.href);
    if (url.origin !== location.origin || url.username || url.password || url.search || url.hash) return;
    try {
      await navigator.clipboard.writeText(url.href);
      button.textContent = ui("Link copied", "地址已复制");
    } catch {
      const field = make("input", { readOnly: true, value: url.href, ariaLabel: ui("Download link", "下载地址") });
      button.replaceWith(field);
      field.focus();
      field.setSelectionRange(0, field.value.length);
      note.textContent = ui("Press and hold to copy the link. Paste it into Safari while signed in to Workbench.", "请长按复制地址，在已登录工作台的 Safari 中粘贴下载。");
    }
  };
  return help;
}

// A device can keep its page zoom when rotating or dismissing the keyboard.
// Follow the visible viewport with the toolbar only. Pinch zoom still enlarges the image.
function pinToolbar(bar, signal) {
  const viewport = window.visualViewport;
  if (!viewport) return;
  function align() {
    bar.style.width = Math.min(viewport.width, box.clientWidth) + "px";
    bar.style.transform = "translate(" + Math.max(0, viewport.offsetLeft) + "px," + Math.max(0, viewport.offsetTop) + "px)";
  }
  viewport.addEventListener("resize", align, { signal });
  viewport.addEventListener("scroll", align, { signal });
  align();
}

/* file: { name, size, url, preview, view } */
export function view(file, save = false) {
  if (returning && !returning.delayed) {
    returning.next = () => view(file, save);
    return;
  }
  if (preview) return;
  const token = crypto.randomUUID(), controller = new AbortController();
  preview = { token, controller };
  const error = make("p", { className: "error", role: "alert" });
  const wait = make("p", { className: "hint", role: "status", textContent: /\.(doc|xls|ppt|od|rtf)/i.test(file.name) ? ui("Preparing preview. The first one may take 30 seconds…", "正在准备预览，首次打开可能需要半分钟…") : ui("Loading…", "加载中…") });
  const place = make("div", { className: "sheets" });
  const tooLarge = file.size > LIMIT;
  const lazy = save && file.size > 8 * 1024 * 1024;
  const available = canShare && !tooLarge;
  const fallback = useFileSheet && downloadHelp(file);
  if (useFileSheet) {
    const message = tooLarge ? ui("Use Safari for large downloads.", "大文件请用 Safari 下载。") :
      available ? ui("Choose Save to Files in the share menu.", "在分享菜单里选「存储到文件」。") : ui("Sharing isn’t available in this browser.", "当前浏览器不支持分享。");
    place.append(make("p", { className: "hint save-hint", textContent:
      message + (file.view === "image" ? ui("Press and hold the image to save it to Photos.", "可在预览中长按图片存入相册。") : "") }));
    fallback.hidden = available;
    place.append(fallback);
  }
  // Tap a sheet to zoom without hiding the header or changing the route.
  place.addEventListener("click", (e) => {
    if (!e.target.matches("img.sheet")) return;
    const x = e.offsetX / e.target.clientWidth, y = e.offsetY / e.target.clientHeight;
    place.classList.toggle("large");
    const at = e.target.getBoundingClientRect(), frame = place.getBoundingClientRect();
    place.scrollBy(at.left + x * at.width - frame.left - frame.width / 2, at.top + y * at.height - frame.top - frame.height / 2);
  });
  const share = available && shareButton(token, [file], (words) => {
    error.textContent = words;
    if (words && fallback) {
      fallback.hidden = false;
      place.scrollTop = 0;
    }
  }, useFileSheet ? ui("Save or share", "保存或分享") : ui("Share", "分享"));
  box.replaceChildren(make("header", {},
    make("button", { type: "button", className: "act viewer-back", textContent: ui("‹ Back", "‹ 返回"), onclick: close }),
    make("strong", { id: "viewer-name", textContent: file.name, title: file.name }),
    !useFileSheet && saveAction(file), share), error, place);
  box.showModal();
  pinToolbar(box.querySelector("header"), controller.signal);
  markPreview();
  const load = () => {
    place.append(wait);
    fill(place, file, controller.signal).catch((err) => {
      if (!controller.signal.aborted) place.append(make("p", { className: "error", textContent: err.message }));
    }).finally(() => wait.remove());
  };
  if (file.view && lazy) {
    const open = make("button", { type: "button", textContent: ui("File preview", "预览文件"), className: "act" });
    open.onclick = () => { open.remove(); load(); };
    place.append(open);
  } else if (file.view) load();
  if (save && share) share.click();
}
