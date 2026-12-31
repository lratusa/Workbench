import { ui } from "./locale.js";
/* Notifications when a job ends or needs an answer. iPhones allow them only for an app added to the Home Screen. */
const iPhone = /iPhone|iPad/.test(navigator.userAgent);
const possible = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
const bytes = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const same = (a, b) => a && a.byteLength === b.byteLength && new Uint8Array(a).every((n, i) => n === b[i]);

export const worker = "serviceWorker" in navigator && location.protocol === "https:"
  ? navigator.serviceWorker.register("/sw.js", {scope:"/"}).catch(() => null) : Promise.resolve(null);

/* "on", "off", "blocked", "home" (must be added to the Home Screen first) or "never" */
export async function state() {
  if (iPhone && !navigator.standalone && !matchMedia("(display-mode: standalone)").matches) return "home";
  if (!possible || !await worker) return "never";
  if (Notification.permission === "denied") return "blocked";
  return Notification.permission === "granted" && await current() ? "on" : "off";
}
export const current = async () => possible ? (await worker)?.pushManager.getSubscription() : null;

/* Must follow a tap directly: the key is fetched beforehand. */
export async function turnOn(key) {
  if (await Notification.requestPermission() !== "granted") throw new Error(ui("Allow notifications in your phone settings.", "请在手机设置中允许接收通知。"));
  const wanted = { userVisibleOnly: true, applicationServerKey: bytes(key) }, ready = await worker;
  if (!ready?.active) throw new Error(ui("Wait a few seconds before enabling notifications.", "请等几秒后再开启提醒。"));
  const old = await ready.pushManager.getSubscription();
  if (old && !same(old.options.applicationServerKey, wanted.applicationServerKey)) await old.unsubscribe();
  return (await ready.pushManager.subscribe(wanted)).toJSON();
}

export function badge(count) {
  const done = count ? navigator.setAppBadge?.(count) : navigator.clearAppBadge?.();
  done?.catch(() => {});
}
