import { language, ui } from "./locale.js";
import { feedback } from "./feedback.js";
import { h, api, toast } from "./util.js";
import { Timeline } from "./timeline.js";
import { Chat } from "./chat.js";
import { Panel } from "./panel.js";
import { Learn } from "./learn.js";

const root = document.getElementById("app");
const rid = location.pathname.match(/^\/learn\/r\/([^/]+)/)?.[1];
if (rid) openRepo(rid);
else location.replace("/#/learn");

function openRepo(rid) {
  const base = `/learn/api/repos/${rid}`;
  const title = h("b", {}, "…"), path = h("span", { class: "path" }), live = h("span", { class: "live" }, ui("Connecting", "连接中"));
  const ctx = { base, rid };
  const timeline = ctx.timeline = new Timeline(ctx), panel = ctx.panel = new Panel(ctx), learn = ctx.learn = new Learn(ctx), chat = ctx.chat = new Chat(ctx);
  // 宽屏三栏，右栏在「图和代码」「学习」之间切换；窄屏四个页签
  const button = ([k, t]) => h("button", { "data-k": k, onclick: () => ctx.showTab(k) }, t);
  const side = [["panel", ui("Code & diagrams", "图和代码")], ["learn", ui("Learn", "学习")]], sideTabs = side.map(button);
  const tabs = [["timeline", ui("Timeline", "时间线")], ["chat", ui("Chat", "对话")], ...side].map(button);
  const cols = h("div", { class: "cols" }, timeline.el, chat.el, h("section", { class: "col side" }, h("nav", { class: "side-tabs" }, sideTabs), panel.el, learn.el));
  const press = (bs, k) => bs.forEach(b => b.setAttribute("aria-pressed", b.dataset.k === k));
  ctx.showSide = k => { cols.dataset.side = k; press(sideTabs, k); };
  ctx.showTab = k => { cols.dataset.tab = k; press(tabs, k); if (k === "panel" || k === "learn") ctx.showSide(k); };
  ctx.showSide("panel"); ctx.showTab("chat");
  // 学习相关的操作：成功返回 true；失败把原因说出来
  ctx.act = async (path, body = {}, toChat = true) => {
    try { await api(`${base}${path}`, body); if (toChat) ctx.showTab("chat"); return true; }
    catch (x) { toast(x.message); if (x.detail?.includes("学习地图")) ctx.showTab("learn"); if (x.detail?.includes("没答")) { ctx.showTab("chat"); chat.showOpen(); } return false; }
  };
  root.replaceChildren(h("header", {}, h("a", { href: "/#/learn", class: "brand", title: ui("Back to Workbench", "返回工作台") }, ui("‹ Workbench", "‹ 工作台")), title, path,
    h("nav", { class: "tabs" }, tabs), live), cols);

  // 先连上推送再取全量，中间到的先攒着，这样不漏也不重
  let pending = null, attempt = 0;
  const handlers = {
    event: d => timeline.add(d), message: d => chat.message(d), delta: d => chat.delta(d), tool: d => chat.tool(d),
    card: d => panel.add(d), done: d => chat.finish(d), error: d => chat.finish(d), watch_error: d => toast(feedback(d.text)),
    probe: d => chat.probe(d), learn: async d => { await learn.refresh(); d.sheet ? learn.sheet(d.sheet) : d.map && ctx.showSide("learn"); },
  };
  async function load() {
    const mine = ++attempt;
    pending = [];
    try {
      const s = await api(`${base}/state`);
      if (mine !== attempt) return;
      document.title = `${s.repo.name} · teach_me`;
      title.textContent = s.repo.name; path.textContent = s.repo.path;
      panel.load(s.cards); timeline.load(s.events, s.sessions); chat.load(s); learn.load(s.learn);
      const queued = pending; pending = null;
      queued.forEach(([t, d]) => handlers[t](d));
      live.textContent = ui("Live", "旁观中"); live.className = "live on";
    } catch (x) {
      if (mine !== attempt) return;
      pending = null; live.textContent = x.message; live.className = "live off";
    }
  }
  ctx.reload = load;
  const es = new EventSource(`${base}/stream?language=${language}`);
  es.addEventListener("ready", load);
  for (const t of Object.keys(handlers)) es.addEventListener(t, e => {
    if (e.data === undefined) return;   // EventSource 自己的断线事件也叫 error
    const d = JSON.parse(e.data);
    pending ? pending.push([t, d]) : handlers[t](d);
  });
  es.onerror = () => { live.textContent = ui("Disconnected. Reconnecting…", "断开了，正在重连"); live.className = "live off"; };
}
