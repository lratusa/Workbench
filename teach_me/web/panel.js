import { ui, language } from "./locale.js";
import { h, api, toast, codeBlock } from "./util.js";

let seq = 0;

export class Panel {
  constructor(ctx) {
    this.ctx = ctx; this.cards = new Map(); this.current = null;
    this.view = h("div", { class: "view" });
    this.history = h("ol", { class: "history" });
    this.el = h("div", { class: "pane panel", role: "region", "aria-label": ui("Code & diagrams", "图和代码") }, this.view, h("h3", {}, ui("History", "看过的")), this.history);
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "neutral",
      fontFamily: "inherit", flowchart: { useMaxWidth: true }, suppressErrorRendering: true });
  }

  title(c) { const p = c.payload; return c.kind === "diagram" ? (language === "en" ? `Diagram · ${p.title}` : `图：${p.title}`) : `${p.path}:${p.start}${p.end > p.start ? `-${p.end}` : ""}`; }

  load(cards) {
    this.cards.clear(); this.history.replaceChildren();
    cards.forEach(c => this.remember(c));
    if (cards.some(c => c.id === this.current)) return;
    const last = cards.findLast(c => c.kind === "diagram") || cards.at(-1);
    last ? this.show(last.id) : this.view.replaceChildren(h("p", { class: "empty" }, ui("Diagrams and code from the chat appear here. Tap a node to ask about it.", "讲解里画的图、引用的代码会出现在这里。点图上的节点可以接着问。")));
  }

  remember(c) {
    this.cards.set(c.id, c);
    this.history.prepend(h("li", {}, h("button", { "data-id": c.id, onclick: () => this.show(c.id) }, this.title(c))));
  }

  add(c) { if (!this.cards.has(c.id)) this.remember(c); this.ctx.showSide("panel"); this.show(c.id); }

  show(id, focus = false) {
    const c = this.cards.get(id);
    if (!c) return toast(ui("This card is no longer available.", "这张卡片不在了。"));
    this.current = id;
    this.history.querySelectorAll("button").forEach(b => b.setAttribute("aria-current", +b.dataset.id === id));
    if (focus) this.ctx.showTab("panel");
    c.kind === "diagram" ? this.diagram(c) : this.code(c);
  }

  async diagram(c) {
    const { title, mermaid: src, node_refs: refs } = c.payload, box = h("div", { class: "diagram" });
    const labels = {}, askNode = n => this.ctx.chat.ask((language === "en" ? `Tell me more about “${title}”, specifically “${labels[n] || n}” (${refs[n]}).` : `接着讲「${title}」这张图里的「${labels[n] || n}」（${refs[n]}）。`));
    const chips = h("div", { class: "nodes" });
    this.view.replaceChildren(h("div", { class: "bar" }, h("b", {}, title), h("button", { onclick: () => this.zoom(box) }, ui("Zoom in", "放大"))), box, chips);
    try {
      const { svg } = await mermaid.render(`m${++seq}`, src);
      if (this.current !== c.id) return;
      box.innerHTML = svg;   // mermaid strict 模式的输出，已经过它自带的 DOMPurify；页面 CSP 也禁内联脚本
      for (const g of box.querySelectorAll("[data-id]")) {   // Mermaid 13 把源码里的节点 id 放在 data-id
        const n = g.dataset.id;
        labels[n] = g.textContent.trim().replace(/\s+/g, " ").slice(0, 60);
        if (refs[n]) { g.classList.add("clickable"); g.addEventListener("click", () => { document.querySelector("dialog[open]")?.close(); askNode(n); }); }
      }
      if (Object.keys(refs).length) chips.append(h("p", { class: "cap" }, ui("Tap to ask more", "点一个接着问：")));
      for (const n of Object.keys(refs)) chips.append(h("button", { class: "chip", title: refs[n], onclick: () => askNode(n) }, labels[n] || n));
    } catch (x) {
      if (this.current !== c.id) return;
      box.replaceChildren(h("p", { class: "error" }, ui("This diagram has a syntax error and can’t be displayed.", "这张图的语法有错，画不出来。")),
        h("button", { onclick: () => this.ctx.chat.ask((language === "en" ? `Fix the syntax and redraw the diagram “${title}”. The error was ${String(x.message).slice(0, 400)}` : `「${title}」这张图渲染失败，请改正语法重画一张。错误信息：${String(x.message).slice(0, 400)}`)) }, ui("Redraw", "重画")),
        h("details", {}, h("summary", {}, ui("View source", "看源码")), h("pre", {}, src)));
    }
  }

  zoom(box) {
    const d = h("dialog", { class: "zoom", onclose: () => { this.view.querySelector(".bar")?.after(box); d.remove(); }, onclick: e => { if (e.target === d) d.close(); } },
      h("button", { onclick: () => d.close() }, ui("Close", "关闭")), box);
    document.body.append(d); d.showModal();
  }

  async code(c) {
    const { path, start, end, text } = c.payload, state = h("span", { class: "stale" }), slot = h("div", {}, codeBlock(text, path, start));
    this.view.replaceChildren(h("div", { class: "bar" }, h("b", {}, this.title(c)), state, h("button", { onclick: () => this.peek(path, start, end) }, ui("Show context", "看上下文"))), slot);
    try {
      const now = await this.snippet(path, start, end);
      if (now.text !== text) state.textContent = ui("The code changed. This is the version from the explanation.", "代码已变，这是讲解当时的样子");
    } catch { state.textContent = ui("This file is no longer available.", "这个文件现在不在了"); }
  }

  snippet(path, start, end) { return api(`${this.ctx.base}/snippet?${new URLSearchParams({ path, start, end })}`); }

  async peek(path, start, end) {
    this.current = null; this.ctx.showTab("panel");
    const request = this.peekRequest = Symbol();
    const from = Math.max(1, start - 12);
    try {
      const { text } = await this.snippet(path, from, end + 20);
      if (request !== this.peekRequest || this.current !== null) return;
      this.view.replaceChildren(h("div", { class: "bar" }, h("b", {}, `${path}:${start}${end > start ? `-${end}` : ""}`), h("span", { class: "stale" }, ui("Current code", "现在的代码"))), codeBlock(text, path, from));
      const nums = this.view.querySelector(".nums");
      const block = nums.parentElement;
      block.style.setProperty("--range-top", "calc(10px + " + (start - from) + "lh)");
      block.style.setProperty("--range-bottom", "calc(10px + " + (end - from + 1) + "lh)");
      block.classList.add("has-range");
      nums.replaceChildren(...text.split("\n").map((_, i) => h("span", { class: from + i >= start && from + i <= end ? "hit" : "" }, `${from + i}\n`)));
      const mark = nums.querySelector(".hit");
      mark?.scrollIntoView({ block: "center", inline: "nearest" });
    } catch (x) { if (request === this.peekRequest) toast(x.message); }
  }
}
