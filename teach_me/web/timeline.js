import { ui, language } from "./locale.js";
import { h, api, toast, clock, diffBlock } from "./util.js";

const WHO = { claude: "Claude", codex: "Codex" };
const MAX = 1500, PAGE = 300;
const short = p => p.split(/[\\/]/).pop();

export class Timeline {
  constructor(ctx) {
    this.ctx = ctx; this.items = new Map(); this.colors = new Map(); this.filter = null;
    this.list = h("div", { class: "scroll", onscroll: () => { if (this.atEnd()) this.more.hidden = true; } });
    this.more = h("button", { class: "more", hidden: true, onclick: () => this.toEnd() }, ui("↓ New activity", "↓ 有新动静"));
    this.bar = h("div", { class: "filters" });
    this.el = h("section", { class: "col timeline", "aria-label": ui("Timeline", "时间线") }, h("h2", {}, ui("Agent timeline", "agent 时间线"), h("button", { title: ui("Predict which file the agent will edit next, then check your guess.", "先猜 agent 下一步改哪个文件，再看它怎么做"), onclick: () => ctx.act("/learn/predict") }, ui("Predict next", "猜下一步"))), this.bar, this.list, this.more);
  }

  load(events, sessions) {
    this.items.clear(); this.list.replaceChildren(); this.sessions = sessions;
    this.empty = h("p", { class: "empty" }, ui("No activity here yet. Start Claude Code or Codex in this repo, or edit a file to see activity.", "还没看到 agent 在这个 repo 里工作。开一个 Claude Code 或 Codex 会话，或者改个文件，这里就会动起来。"));
    this.earlier = h("button", { class: "earlier", hidden: events.length < PAGE, onclick: () => this.loadEarlier() }, ui("Load earlier", "加载更早的"));
    this.list.append(this.earlier, this.empty);
    events.forEach(e => this.put(e));
    this.drawBar(); this.toEnd();
  }

  add(e) {
    const end = this.atEnd(), known = this.colors.size;
    this.put(e);
    if (this.colors.size !== known) this.drawBar();
    if (end && this.items.size > MAX) {   // 只在看着最新处时丢掉最早的，别抽走用户正在看的
      const old = this.empty.nextElementSibling;
      if (old) { this.items.delete(old._key); old.remove(); this.earlier.hidden = false; }
    }
    if (end) this.toEnd(); else if (!this.hidden(e.session_id)) this.more.hidden = false;
  }

  async loadEarlier() {
    const shown = [...this.items.values()].flatMap(i => [...i.parts.values()]).filter(e => !this.hidden(e.session_id));
    const first = shown.reduce((a, b) => !a || b.ts < a.ts || (b.ts === a.ts && b.id < a.id) ? b : a, null);
    const q = new URLSearchParams();
    if (first) { q.set("before_ts", first.ts); q.set("before_id", first.id); }
    if (this.filter) q.set("session_id", this.filter);
    try {
      const rows = await api(`${this.ctx.base}/events?${q}`), height = this.list.scrollHeight;
      rows.forEach(e => this.put(e));
      this.earlier.hidden = rows.length < PAGE;
      this.drawBar(); this.list.scrollTop += this.list.scrollHeight - height;
    } catch (x) { toast(x.message); }
  }

  async openOlder(s) {
    try {
      await api(`${this.ctx.base}/follow`, { session_id: s.session_id });   // 没读过的，后台会读进来
      const rows = await api(`${this.ctx.base}/events?${new URLSearchParams({ session_id: s.session_id })}`);
      this.color(s.session_id, s.source); this.filter = s.session_id;
      rows.forEach(e => this.put(e));
      this.applyFilter(); this.earlier.hidden = false;
      if (!rows.length) toast(ui("Loading this session. This may take a few seconds.", "正在读取这个会话，稍等几秒。"));
    } catch (x) { toast(x.message); }
  }

  applyFilter() { for (const { el } of this.items.values()) el.hidden = this.hidden(el._sid); this.drawBar(); this.toEnd(); }

  // 一次工具调用、它的结果和造成的文件变化，合成一个步骤
  put(e) {
    if (e.session_id) this.color(e.session_id, e.source);
    const call = e.step_call_id || e.call_id, key = call ? `c:${call}` : `e:${e.id}`;
    let it = this.items.get(key);
    if (e.step_call_id) { const alone = this.items.get(`e:${e.id}`); if (alone) { alone.el.remove(); this.items.delete(`e:${e.id}`); } }
    if (!it) this.items.set(key, it = { parts: new Map(), el: null });
    const open = it.el?.querySelector("details")?.open;
    it.parts.set(e.id, e);
    const parts = [...it.parts.values()], main = parts.find(p => p.kind === "tool_call") || parts[0];
    const el = this.render(main, parts);
    if (open) el.querySelector("details").open = true;
    el._ts = main.ts; el._id = main.id; el._sid = main.session_id; el._key = key; el.hidden = this.hidden(main.session_id);
    this.empty.hidden = true;
    if (it.el && it.el._ts === el._ts) it.el.replaceWith(el);
    else {
      it.el?.remove();
      let after = this.list.lastElementChild;
      while (after && after._ts !== undefined && (after._ts > el._ts || (after._ts === el._ts && after._id > el._id))) after = after.previousElementSibling;
      after.after(el);   // 最前面总有「加载更早的」和空状态两个元素
    }
    it.el = el;
  }

  render(e, parts) {
    const who = e.session_id && h("span", { class: "who", style: `--c:${this.color(e.session_id, e.source)}` }, this.label(e.session_id));
    const head = (...x) => h("div", { class: "head" }, h("time", {}, clock(e.ts)), who, ...x);
    const ask = h("button", { class: "ask", onclick: () => this.ctx.chat.ask(ui("Explain this step. What changed, and why?", "讲讲这一步：做了什么，为什么这么做？"), e.id) }, ui("Explain step", "讲讲这一步"));
    if (e.kind === "turn_end") return h("div", { class: "item end" }, h("span", {}, (language === "en" ? `${this.label(e.session_id)} finished a turn · ${clock(e.ts)}` : `${this.label(e.session_id)} 一轮结束 · ${clock(e.ts)}`)));
    if (e.kind === "digest") return h("div", { class: "item digest" }, head(h("b", {}, ui("Summary", "小结"))), h("p", {}, e.text), ask);
    if (e.kind === "user_prompt") return h("div", { class: "item prompt" }, head(h("b", {}, ui("Instructions", "给 agent 的要求"))), this.long(e.text), ask);
    if (e.kind === "assistant_text") return h("div", { class: "item says" }, head(), this.long(e.text), ask);
    if (e.kind === "reasoning") return h("div", { class: "item" }, head(), h("details", {}, h("summary", {}, ui("Agent notes", "它的想法")), h("p", {}, e.text)), ask);
    const result = parts.find(p => p.kind === "tool_result"), files = [...new Set(parts.flatMap(p => p.files))];
    const diffs = parts.filter(p => p.diff && p.kind === "file_change");
    if (!diffs.length) diffs.push(...parts.filter(p => p.diff));
    const line = files.length ? files.map(short).join(ui(", ", "、")) : e.text.split("\n").find(l => l.trim() && !l.startsWith("#")) || "";
    return h("div", { class: "item step" }, head(), h("details", {},
      h("summary", {}, h("b", {}, e.tool || (e.kind === "tool_result" ? ui("Result", "结果") : ui("Steps", "步骤"))), " ", h("code", {}, line.slice(0, 120))),
      files.length ? h("p", { class: "files" }, files.join("\n")) : null,
      diffs.length ? diffs.map(d => diffBlock(d.diff)) : e.kind !== "file_change" && h("pre", {}, e.text),
      result?.text && [h("p", { class: "cap" }, ui("Output", "输出")), h("pre", {}, result.text)]), ask);
  }

  long(text) {
    if (text.length < 280) return h("p", {}, text);
    return h("details", { class: "long" }, h("summary", {}, text.slice(0, 200) + "…"), h("p", {}, text));
  }

  color(sid, source) {
    if (!this.colors.has(sid)) this.colors.set(sid, { source: source === "teach" ? null : source, c: `var(--s${this.colors.size % 6})` });
    const v = this.colors.get(sid);
    if (!v.source && source !== "teach") v.source = source;
    return v.c;
  }
  label(sid) { return `${WHO[this.colors.get(sid)?.source] || "agent"} ${sid.slice(-4)}`; }
  hidden(sid) { return this.filter !== null && sid !== this.filter; }

  drawBar() {
    const chip = (sid, text) => h("button", { class: "chip", "aria-pressed": this.filter === sid, style: sid && `--c:${this.colors.get(sid).c}`,
      onclick: () => { this.filter = sid; this.applyFilter(); } }, text);
    const older = (this.sessions || []).filter(s => !this.colors.has(s.session_id));
    const pick = older.length && h("select", { "aria-label": ui("View earlier sessions", "看更早的会话"), onchange: e => this.openOlder(older.find(s => s.session_id === e.target.value)) }, h("option", { value: "" }, ui("Earlier sessions…", "更早的会话…")), older.map(s => h("option", { value: s.session_id },
      `${WHO[s.source]} ${s.session_id.slice(-4)} · ${new Date(s.mtime * 1000).toLocaleString(language, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false })}`)));
    this.bar.replaceChildren(...[chip(null, ui("All", "全部")), ...[...this.colors.keys()].map(s => chip(s, this.label(s))), pick].filter(Boolean));
  }

  atEnd() { return this.list.scrollHeight - this.list.scrollTop - this.list.clientHeight < 60; }
  toEnd() { this.list.scrollTop = this.list.scrollHeight; this.more.hidden = true; }
}
