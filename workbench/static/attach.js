import { el, size } from "./dom.js";

/* Files upload as soon as they are picked, so Send is instant even on a slow connection. */
const MAX_FILES = 20;
export function attacher(form, locked) {
  const box = form.querySelector(".attach"), send = form.querySelector(".primary"), error = form.querySelector(".error");
  const list = el("ul", { className: "picked" });
  const input = el("input", { type: "file", multiple: true, className: "unseen" });
  box.append(list, el("label", { className: "pick" }, input, "添加图片或文件"));
  let items = [];
  const update = () => { send.disabled = items.some((i) => i.busy); };
  const drop = (item) => { item.xhr?.abort(); item.row.remove(); items = items.filter((i) => i !== item); update(); };

  function show(item, name, words) {
    const status = el("small", { textContent: words });
    const remove = el("button", { type: "button", className: "quiet", textContent: "移除", ariaLabel: "移除 " + name, onclick: () => drop(item) });
    item.row = el("li", {}, el("span", { className: "name" }, name, status), remove);
    list.append(item.row);
    items.push(item);
    return status;
  }

  function add(file) {
    const item = { busy: true, id: null }, status = show(item, file.name, "等待中…");
    item.start = () => new Promise((next) => {
      const xhr = item.xhr = new XMLHttpRequest();
      const failed = (why) => { item.busy = false; item.failed = true; status.textContent = why; status.className = "error"; };
      xhr.open("POST", "api/uploads?name=" + encodeURIComponent(file.name));
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (e) => { status.textContent = "正在上传 " + Math.floor(100 * e.loaded / (e.total || 1)) + "% of " + size(file.size); };
      xhr.onload = () => {
        let data = {};
        try { data = JSON.parse(xhr.responseText); } catch { /* not from our service */ }
        if (xhr.status === 200) { item.busy = false; item.id = data.id; status.textContent = size(data.size); }
        else { failed(data.detail || "上传失败。请移除后重试。"); if (xhr.status === 401) locked(); }
      };
      xhr.onerror = () => failed("上传失败。请移除后重试。");
      xhr.onloadend = () => { update(); next(); };
      xhr.send(file);
    });
    return item;
  }

  input.addEventListener("change", async () => {
    const files = [...input.files], room = MAX_FILES - items.length;
    input.value = "";
    error.textContent = files.length > room ? "最多可添加 " + MAX_FILES + " 个文件。" : "";
    const added = files.slice(0, room).map(add);
    update();
    for (const item of added) if (items.includes(item)) await item.start();
  });
  return {
    ids() {
      if (items.some((i) => i.failed)) throw new Error("有附件上传失败。请移除或重新添加。");
      if (items.some((i) => i.busy)) throw new Error("请等待附件上传完成。");
      return items.map((i) => i.id);
    },
    /* files that are on the PC already, from a message taken back */
    restore(files) { for (const f of files) show({ busy: false, id: f.id }, f.name, size(f.size)); },
    clear() { [...items].forEach(drop); },
    get any() { return items.length > 0; },
  };
}
