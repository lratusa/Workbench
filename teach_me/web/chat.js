import { ui, language } from "./locale.js";
import { feedback } from "./feedback.js";
import { h, api, toast } from "./util.js";
import { probeCard } from "./learn.js";

const STARTERS = [ui("What does this project do? Draw a diagram of its modules.", "这个项目做什么？给我画一张模块图。"), ui("Which files handle the data in a typical run?", "运行一次，数据会经过哪些文件？"), ui("Which code should I read first, and why?", "哪段代码最值得先读？为什么？"), ui("What could break if I change this?", "如果我改这里，哪些地方可能受影响？")];
const REF = /(?<![\w./\\-])((?:[\w.\-\u4e00-\u9fff]+[/\\])*[\w.\-\u4e00-\u9fff]+\.[A-Za-z]\w*):(\d+)(?:-(\d+))?|\[\[card:(\d+)\]\]/g;
const TOOL = { Read: ui("Reading", "在读"), Grep: ui("Searching", "在搜"), Glob: ui("Finding files", "在找文件"), cite: ui("Citing", "引用"), draw: ui("Drawing", "画图"), get_events: ui("Reading agent history", "在看 agent 的记录"),
  set_learning_map: ui("Saving learning map", "在存学习地图"), ask_check: ui("Preparing a question", "在出题"), grade_check: ui("Recording results", "在记录结果"), record_signal: ui("Taking notes", "在记笔记"), save_sheet: ui("Saving reference sheet", "在存速查表") };

export class Chat {
  constructor(ctx) {
    this.ctx = ctx; this.items = new Map(); this.probes = new Map(); this.drafts = new Map(); this.busy = false;
    this.list = h("div", { class: "scroll", "aria-live": "polite" });
    this.input = h("textarea", { rows: 2, placeholder: ui("Ask about this code…", "问问这段代码…"), "aria-label": ui("Question", "问题"),
      onkeydown: e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.send(); } } });
    this.button = h("button", { class: "primary", onclick: () => this.busy ? this.stop() : this.send() }, ui("Send", "发送"));
    this.el = h("section", { class: "col chat", "aria-label": ui("Chat", "对话") }, this.list, h("div", { class: "composer" },
      h("div", { class: "row quick" }, h("button", { onclick: () => ctx.act("/learn/teach") }, ui("Let me explain", "我来讲一遍")), h("button", { onclick: () => ctx.act("/learn/quiz") }, ui("Quiz me", "考考我"))), this.input, this.button));
  }

  load(s) {
    const at = document.activeElement?.closest?.(".probe")?.dataset.id, caret = document.activeElement?.selectionStart;   // 重连时他可能正在写答案
    this.items.clear(); this.probes.clear(); this.list.replaceChildren();
    if (!s.messages.length) this.list.append(this.starters = h("div", { class: "starters" }, h("p", {}, ui("Try asking", "试试这样问")), STARTERS.map(q => h("button", { onclick: () => this.ask(q) }, q))));
    for (const m of s.messages) this.message(m.meta.running && s.partial != null ? { ...m, text: s.partial } : m);
    s.probes.forEach(p => this.probe(p));
    this.setBusy(s.busy); this.toEnd();
    const box = at && this.list.querySelector(`.probe[data-id="${at}"] textarea`);
    if (box) { box.focus(); box.setSelectionRange(caret, caret); }
  }

  probe(p) {
    const end = this.atEnd(), first = !this.probes.has(p.id);
    // 太早的消息不再加载；没答完的题还是要能看到，挂在最后一条下面
    const it = [...this.items.values()].find(i => i.cards.has(p.id)) || this.items.get(p.message_id) || (["open", "answered"].includes(p.status) ? [...this.items.values()].pop() : null);
    this.probes.set(p.id, p);
    if (!it) return;
    if (!this.drafts.has(p.id)) this.drafts.set(p.id, this.draft(p.id));
    if (["graded", "skipped"].includes(p.status)) sessionStorage.removeItem(`${this.ctx.rid}:${p.id}`);
    const card = probeCard(this.ctx, p, this.drafts.get(p.id), this.busy);
    first ? it.note.parentElement.append(card) : it.cards.get(p.id)?.replaceWith(card);
    it.cards.set(p.id, card);
    if (end && first) this.toEnd();
  }

  draft(id) {   // 没交的答案存在本标签页里，刷新也不丢
    const key = `${this.ctx.rid}:${id}`, d = JSON.parse(sessionStorage.getItem(key) || "{}");
    Object.defineProperty(d, "save", { value: () => sessionStorage.setItem(key, JSON.stringify(d)) });
    return d;
  }

  showOpen() { this.list.querySelector(".probe.open")?.scrollIntoView({ block: "center" }); }

  message(m) {
    if (this.items.has(m.id)) return;
    this.starters?.remove(); this.starters = null;
    const body = h("div", { class: "body" }), note = h("p", { class: "note" });
    const el = h("article", { class: m.role }, m.role === "user" && (m.meta.step || m.meta.probe) ? h("p", { class: "tag" }, m.meta.step ? ui("About a step on the timeline", "关于时间线上的一步") : ui("My answer", "我的回答")) : null, body, note);
    const it = { ...m, body, note, cards: new Map() };
    this.items.set(m.id, it); this.list.append(el);
    if (m.role === "user") body.textContent = m.text;
    else { this.render(it); this.notes(it); if (m.meta.running) this.setBusy(true); }
    this.toEnd();
  }

  delta(d) {
    const it = this.items.get(d.message_id);
    if (!it || d.at < it.text.length) return;
    if (d.at > it.text.length) return this.ctx.reload();   // 漏了一段，重新取
    it.text += d.text; it.note.textContent = "";
    if (it.frame) return;
    it.frame = requestAnimationFrame(() => { it.frame = 0; const end = this.atEnd(); this.render(it); if (end) this.toEnd(); });
  }

  tool(d) {
    const it = this.items.get(d.message_id);
    if (!it) return;
    const end = this.atEnd();
    it.note.className = "note working";
    it.note.textContent = `${TOOL[d.name] || d.name} ${d.detail.split(/[\\/]/).slice(-2).join("/")}…`;
    if (end) this.toEnd();
  }

  finish(m) {
    const it = this.items.get(m.id);
    if (it) {
      cancelAnimationFrame(it.frame); it.frame = 0;
      it.meta = m.meta; it.text = m.partial ?? m.text;
      const end = this.atEnd();
      this.render(it); this.notes(it);
      if (end) this.toEnd();
    }
    this.setBusy(false);
  }

  notes(it) {
    const m = it.meta;
    it.note.className = m.error ? "note error" : m.running ? "note working" : "note";
    it.note.textContent = m.error ? (language === "en" ? `Answer interrupted. ${feedback(m.error)}` : `没答完：${feedback(m.error)}`) : m.stopped ? ui("Stopped", "已停止") : m.running ? ui("Thinking…", "在想…") :
      m.bad_refs?.length ? (language === "en" ? `Couldn’t verify ${m.bad_refs.length} references in this repo. Check the ones marked in red.` : `标红的 ${m.bad_refs.length} 处出处在 repo 里对不上，别直接相信。`) : "";
  }

  render(it) {
    it.body.innerHTML = DOMPurify.sanitize(marked.parse(it.text), { FORBID_TAGS: ["style", "form", "img", "video", "audio", "iframe"], FORBID_ATTR: ["style", "class", "id"] });
    it.body.querySelectorAll("a").forEach(a => { a.target = "_blank"; a.rel = "noopener noreferrer"; });
    const bad = new Set(it.meta.bad_refs || []), walk = document.createTreeWalker(it.body, NodeFilter.SHOW_TEXT), texts = [];
    while (walk.nextNode()) texts.push(walk.currentNode);
    for (const t of texts) {
      if (t.parentElement.closest("a, pre")) continue;
      const out = []; let last = 0;
      for (const m of t.data.matchAll(REF)) {
        out.push(t.data.slice(last, m.index)); last = m.index + m[0].length;
        if (m[4]) out.push(this.card(+m[4]));
        else if (bad.has(m[0])) out.push(h("span", { class: "ref bad", title: ui("Location not found in this repo", "repo 里没有这个位置") }, m[0]));
        else out.push(h("button", { class: "ref", title: ui("View this code", "看这段代码"), onclick: () => this.ctx.panel.peek(m[1], +m[2], +(m[3] || m[2])) }, m[0]));
      }
      if (out.length) t.replaceWith(...out, t.data.slice(last));
    }
  }

  card(id) {
    const c = this.ctx.panel.cards.get(id);
    return h("button", { class: "card-link", onclick: () => this.ctx.panel.show(id, true) }, c ? this.ctx.panel.title(c) : (language === "en" ? `Code or diagram #${id}` : `图或代码 #${id}`));
  }

  send() { const t = this.input.value.trim(); if (t) this.ask(t, null, true); }

  async ask(text, step = null, typed = false) {
    this.ctx.showTab("chat");
    if (this.busy) {
      if (!typed && !this.input.value) this.input.value = text;
      return toast(ui("Wait for the current answer or stop it first.", "上一个问题还在回答，等它答完或者先停止。"));
    }
    this.setBusy(true);
    try { await api(`${this.ctx.base}/ask`, { text, step_event_id: step, canned: !typed }); if (typed) this.input.value = ""; this.toEnd(); }
    catch (x) { this.setBusy(false); toast(x.message); }
  }

  async stop() { try { await api(`${this.ctx.base}/cancel`, {}); } catch (x) { toast(x.message); } }
  setBusy(b) { this.busy = b; this.button.textContent = b ? ui("Stop", "停止") : ui("Send", "发送"); this.button.classList.toggle("stop", b);
    for (const p of [...this.probes.values()]) if (p.status === "answered") this.probe(p); }
  atEnd() { return this.list.scrollHeight - this.list.scrollTop - this.list.clientHeight < 80; }
  toEnd() { this.list.scrollTop = this.list.scrollHeight; }
}
