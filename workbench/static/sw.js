/* Runs in the background on the phone: shows notifications, and a helpful page when the PC can't be reached.
   The worker also reads the language preference. */
const CACHE = "mobile-offline-3", KEPT = ["offline.html", "offline.js", "locale.js", "style.css", "icon.png"];
const here = (path) => new URL(path, self.registration.scope).href;

self.addEventListener("install", (e) => { self.skipWaiting(); e.waitUntil(caches.open(CACHE).then((c) => c.addAll(KEPT))); });
self.addEventListener("activate", (e) => e.waitUntil((async () => {
  for (const name of await caches.keys()) if (name.startsWith("mobile-offline-") && name !== CACHE) await caches.delete(name);
  await self.clients.claim();
})()));

const kept = (name) => caches.match(here(name)).then((r) => r || Response.error());
async function open(request) {
  const slow = new Promise((_, fail) => setTimeout(fail, 10000, new Error("slow")));
  try {
    const res = await Promise.race([fetch(request), slow]);
    return res.status >= 502 ? kept("offline.html") : res; // Tailscale answers, Workbench doesn't
  } catch {
    return kept("offline.html");
  }
}
self.addEventListener("fetch", (e) => {
  const { url, mode } = e.request, page = url.split(/[?#]/)[0];
  if (mode === "navigate" && page === here("./")) e.respondWith(open(e.request));
  else if (KEPT.some((name) => page === here(name))) {
    e.respondWith(fetch(e.request).then((r) => r.status >= 502 ? kept(page) : r, () => kept(page)));
  }
});

// A service worker has no localStorage. Only the selected language is kept
// here. No task content, credentials or notification data is stored.
async function notificationLanguage() {
  try {
    const cookie = await self.cookieStore?.get("workbench-language");
    if (cookie?.value === "zh-CN" || cookie?.value === "en") return cookie.value;
  } catch {}
  try {
    const cache = await caches.open("workbench-preferences");
    const pref = await cache.match("/.workbench-language");
    if (pref && await pref.text() === "zh-CN") return "zh-CN";
  } catch {}
  return "en";
}
async function notify(news) {
  const lang = await notificationLanguage();
  const zh = lang === "zh-CN";
  let { title, body } = news;
  if (title === "手机工作台" && body === "任务状态已更新，请解锁查看。") {
    title = zh ? title : "Workbench";
    body = zh ? body : "Task updated. Unlock Workbench to view it.";
  } else if (body === "有一项操作等你确认，请解锁查看。") {
    title = zh ? title : "Workbench";
    body = zh ? body : "An action is waiting for your decision. Unlock Workbench to view it.";
  } else if (news.tag === "test" && body === "Notifications work.") {
    body = zh ? "通知已开启。" : body;
  }
  return self.registration.showNotification(title || "Workbench", {
    body: body || "", lang, tag: news.tag, renotify: !!news.tag, icon: "icon.png", data: news.url || "#/",
  });
}

self.addEventListener("push", (e) => {
  let news = {};
  try { news = e.data.json(); } catch { /* iOS wants something shown for every message */ }
  if (news.unread) self.navigator.setAppBadge?.(news.unread).catch(() => {});
  e.waitUntil(notify(news));
});
self.addEventListener("notificationclick", (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const open = (await self.clients.matchAll({ type: "window" })).find(c => c.url.startsWith(self.registration.scope));
    if (!open) return self.clients.openWindow(here("./") + e.notification.data);
    open.postMessage({ go: e.notification.data });
    return open.focus();
  })());
});
