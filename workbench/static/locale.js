// Only Workbench's own labels go through ui(). Never translate terminal output,
// project names, filenames, chat messages, or text the user has entered.
const preference = "workbench-language";
function savedLanguage() {
  // The standalone Learn service can use another HTTPS port on this host.
  let value;
  try { value = document.cookie.match(/(?:^|;\s*)workbench-language=(en|zh-CN)(?:;|$)/)?.[1]; } catch {}
  try { value ||= localStorage.getItem(preference); } catch {}
  return value === "zh-CN" || value === "en" ? value : null;
}
const saved = savedLanguage();
export let language = saved || "en";
export function ui(english, chinese) {
  return language === "zh-CN" ? chinese : english;
}

// Page-lifetime components only. Transient panels read the current language
// when opened, without installing listeners on each render.
const listeners = [];
let pendingWrite = Promise.resolve();
export function onLanguageChange(update) { listeners.push(update); }

function rememberLanguage(next) {
  try { localStorage.setItem(preference, next); } catch {}
  if (location.protocol !== "https:") return;
  try { document.cookie = preference + "=" + next + "; Path=/; Max-Age=31536000; SameSite=Strict; Secure"; } catch {}
  // Browsers without a worker Cookie Store can read this one setting offline.
  pendingWrite = pendingWrite.then(async () => {
    if (next !== language) return;
    const cache = await caches.open("workbench-preferences");
    await cache.put("/.workbench-language", new Response(next));
  }).catch(() => {});
}

function selectLanguage(next) {
  if (next !== "en" && next !== "zh-CN") return;
  rememberLanguage(next);
  if (next === language) return;
  language = next;
  for (const update of listeners) update();
}

function setupLanguage() {
  // Renew an explicit preference on this host and repair a missing worker copy.
  if (saved) rememberLanguage(language);
  const bindings = [];
  // Only bind explicitly marked elements from the original page template.
  // Keep their children (counters, icons, inputs) and their event handlers.
  for (const el of document.querySelectorAll("[data-zh]")) {
    const node = [...el.childNodes].find(n => n.nodeType === 3 && n.data.trim());
    if (!node) continue;
    const original = node.data.trim();
    const leading = node.data.match(/^\s*/)[0], trailing = node.data.match(/\s*$/)[0];
    bindings.push(() => { node.data = leading + ui(original, el.dataset.zh) + trailing; });
  }
  for (const attr of ["aria-label", "placeholder", "title", "alt", "content"]) {
    const name = "data-zh-" + attr;
    for (const el of document.querySelectorAll("[" + name + "]")) {
      const english = el.getAttribute(attr);
      if (english === null) continue;
      bindings.push(() => el.setAttribute(attr, ui(english, el.getAttribute(name))));
    }
  }
  const switches = document.querySelectorAll("button[data-language]");
  for (const button of switches) {
    button.type = "button";
    button.addEventListener("click", () => selectLanguage(button.dataset.language));
  }
  function update() {
    document.documentElement.lang = language;
    for (const render of bindings) render();
    for (const button of switches) button.setAttribute("aria-pressed", String(button.dataset.language === language));
  }
  update();
  onLanguageChange(update);
}
if (globalThis.document?.querySelectorAll && document.documentElement) setupLanguage();
