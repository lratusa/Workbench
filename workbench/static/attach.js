import { ui, onLanguageChange } from "./locale.js";
import { refreshIssue, showIssue } from "./feedback.js";
import { el, size } from "./dom.js";

/* Files upload as soon as they are picked, so Send is instant even on a slow connection. */
const MAX_FILES = 20;
export function attacher(form, locked) {
  const box = form.querySelector(".attach"), send = form.querySelector(".primary"), error = form.querySelector(":scope > .error");
  const list = el("ul", { className: "picked" });
  const input = el("input", { type: "file", multiple: true, className: "unseen" });
  box.append(list, el("label", { className: "pick" }, input, ui("Add photos or files", "添加图片或文件")));
  let items = [];
  onLanguageChange(() => {
    box.querySelector(".pick").lastChild.textContent = ui("Add photos or files", "添加图片或文件");
    for (const item of items) {
      const remove = item.row.querySelector("button");
      const status = item.row.querySelector("small");
      if (item.failed) refreshIssue(status);
      else if (item.busy) status.textContent = item.progress ? item.progress() : ui("Waiting…", "等待中…");
      remove.textContent = ui("Remove", "移除");
      remove.setAttribute("aria-label", ui("Remove ", "移除 ") + item.name);
    }
  });
  let sending = false;
  const now = form.querySelector("#send-now");
  const update = () => {
    send.disabled = sending || items.some((i) => i.busy);
    if (now) now.disabled = send.disabled;
  };
  const drop = (item) => { item.xhr?.abort(); item.row.remove(); items = items.filter((i) => i !== item); update(); };

  function show(item, name, words) {
    const status = el("small", { textContent: words });
    const remove = el("button", { type: "button", className: "quiet", textContent: ui("Remove", "移除"), ariaLabel: ui("Remove ", "移除 ") + name, onclick: () => drop(item) });
    item.name = name;
    item.row = el("li", {}, el("span", { className: "name" }, name, status), remove);
    list.append(item.row);
    items.push(item);
    return status;
  }

  function add(file) {
    const item = { busy: true, id: null }, status = show(item, file.name, ui("Waiting…", "等待中…"));
    item.start = () => new Promise((next) => {
      const xhr = item.xhr = new XMLHttpRequest();
      const failed = (why) => { item.busy = false; item.failed = true; showIssue(status, why); status.className = "error"; };
      xhr.open("POST", "api/uploads?name=" + encodeURIComponent(file.name));
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (e) => {
        const percent = Math.floor(100 * e.loaded / (e.total || 1));
        item.progress = () => ui("Uploading ", "正在上传 ") + percent + ui("% of ", "% · ") + size(file.size);
        status.textContent = item.progress();
      };
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch { /* not from our service */ }
        if (xhr.status === 200) { item.busy = false; item.id = data.id; status.textContent = size(data.size); }
        else { failed(typeof data?.detail === "string" && data.detail.trim() ? data.detail : () => ui("Upload failed. Remove the file and try again.", "上传失败。请移除后重试。")); if (xhr.status === 401) locked(); }
      };
      xhr.onerror = () => failed(() => ui("Upload failed. Remove the file and try again.", "上传失败。请移除后重试。"));
      xhr.onloadend = () => { update(); next(); };
      xhr.send(file);
    });
    return item;
  }

  input.addEventListener("change", async () => {
    const files = [...input.files], room = MAX_FILES - items.length;
    input.value = "";
    showIssue(error, files.length > room ? () => ui("You can add up to ", "最多可添加 ") + MAX_FILES + ui(" files.", " 个文件。") : "");
    const added = files.slice(0, room).map(add);
    update();
    for (const item of added) if (items.includes(item)) await item.start();
  });
  return {
    setSending(value) { sending = value; update(); },
    snapshot() {
      const fail = (render) => { throw Object.assign(new Error(render()), { render }); };
      if (items.some((i) => i.failed)) fail(() => ui("Some uploads failed. Remove those files or add them again.", "有附件上传失败。请移除或重新添加。"));
      if (items.some((i) => i.busy)) fail(() => ui("Wait for uploads to finish.", "请等待附件上传完成。"));
      const included = [...items];
      return { ids: included.map((i) => i.id), sent: () => included.filter((i) => items.includes(i)).forEach(drop) };
    },
    /* files that are on the PC already, from a message taken back */
    restore(files) { for (const f of files) show({ busy: false, id: f.id }, f.name, size(f.size)); },
    clear() { [...items].forEach(drop); },
    get any() { return items.length > 0; },
  };
}
