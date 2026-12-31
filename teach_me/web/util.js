import { language } from "./locale.js";
import { feedback } from "./feedback.js";
// 小工具。文字一律走 textContent，绝不拼 HTML。
export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat(Infinity).filter(x => x != null && x !== false));
  return el;
}

/** 纯文字，只把 `反引号` 变成代码样式。 */
export function rich(text) {
  return String(text ?? "").split(/`([^`\n]+)`/).map((s, i) => i % 2 ? h("code", {}, s) : s);
}

export async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json", "X-Workbench-Language": language }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const detail = typeof data.detail === "string" ? data.detail : (language === "en" ? `Request failed (${r.status})` : `请求失败（${r.status}）`);
    throw Object.assign(new Error(feedback(detail)), { detail });
  }
  return data;
}

let toastTimer;
export function toast(text) {
  const host = document.querySelector("dialog[open]") || document.body;   // 弹窗开着时，外面的提示会被挡住
  document.querySelector(".toast")?.remove();
  host.append(h("div", { class: "toast", role: "status" }, text));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => document.querySelector(".toast")?.remove(), 6000);
}

export function clock(ts) {
  const d = new Date(ts * 1000), time = { hour12: false, hour: "2-digit", minute: "2-digit" };
  return d.toDateString() === new Date().toDateString() ? d.toLocaleTimeString(language, time) : d.toLocaleString(language, { month: "numeric", day: "numeric", ...time });
}

const LANG = { py: "python", js: "javascript", mjs: "javascript", ts: "typescript", tsx: "typescript", jsx: "javascript", sh: "bash", ps1: "powershell",
  yml: "yaml", yaml: "yaml", md: "markdown", html: "xml", vue: "xml", svg: "xml", h: "c", hpp: "cpp", cc: "cpp", cs: "csharp", kt: "kotlin", rs: "rust", rb: "ruby", toml: "ini" };

export function codeBlock(text, path, start) {
  const name = path.split(/[\\/]/).pop().toLowerCase(), ext = name.split(".").pop();
  const lang = name === "dockerfile" ? "dockerfile" : LANG[ext] || ext;
  const code = h("code");
  if (window.hljs?.getLanguage(lang)) code.innerHTML = DOMPurify.sanitize(hljs.highlight(text, { language: lang }).value);
  else code.textContent = text;
  const nums = text.split("\n").map((_, i) => start + i).join("\n");
  return h("div", { class: "code" }, h("pre", { class: "nums", "aria-hidden": "true" }, nums), h("pre", {}, code));
}

export function diffBlock(diff) {
  return h("pre", { class: "diff" }, diff.split("\n").map(l => {
    const c = /^(\+\+\+|---)/.test(l) ? "meta" : l[0] === "+" ? "add" : l[0] === "-" ? "del" : l.startsWith("@@") ? "meta" : "";
    return h("span", { class: c }, l || " ");
  }));
}
