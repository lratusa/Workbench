/* Runs in the background on the phone: shows notifications, and a helpful page when the PC can't be reached.
   Nothing else is kept on the phone. */
const CACHE = "mobile-offline-2", KEPT = ["offline.html", "offline.js", "style.css", "icon.png"];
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

self.addEventListener("push", (e) => {
  let news = {};
  try { news = e.data.json(); } catch { /* iOS wants something shown for every message */ }
  if (news.unread) self.navigator.setAppBadge?.(news.unread).catch(() => {});
  e.waitUntil(self.registration.showNotification(news.title || "Workbench", {
    body: news.body || "", tag: news.tag, renotify: !!news.tag, icon: "icon.png", data: news.url || "#/",
  }));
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
