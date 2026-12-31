import { ui, language } from "./locale.js";
import { feedback } from "./feedback.js";
import { h, api, toast, clock, rich } from "./util.js";

const STATE = { untouched: ui("Not started", "没碰过"), unknown: ui("Unsure", "说不准"), shaky: ui("Needs practice", "不牢"), solid: ui("Solid", "牢固") };
const LEVELS = [ui("Explain what the project does", "说得出它干什么"), ui("Map the modules and data flow", "画得出模块和数据流"), ui("Trace a complete flow", "跟得完一条主线"), ui("Explain key decisions and pitfalls", "讲得出关键决定和踩过的坑"), ui("Predict the impact of a change", "能预判改一处影响哪里")];
const LAYER = { L0: ui("General knowledge", "通用知识"), L1: ui("Project structure", "项目结构"), L2: ui("Design decisions", "项目决定") };
const SURE = { 1: ui("Guessing", "没把握"), 2: ui("Fairly sure", "大概对"), 3: ui("Very sure", "很有把握") };
const RESULT = { right: ui("Correct", "答对了"), partial: ui("Partly correct", "对了一部分"), wrong: ui("Incorrect", "答错了") };
let seq = 0;

/** 一道题的正反面：判完之后才有参考答案；复述题没有参考答案，用漏掉的要点代替。 */
export function cardOf(p) {
  if (p.kind === "predict") return null;   // 过后再问「下一步改什么」没有意义
  const a = p.expected || [...(p.feedback?.missing || []), ...(p.feedback?.vague || [])].join("；");
  return p.status === "graded" && a ? { q: p.question, a } : null;
}

export function exportCard(ctx, card, button) {
  const blob = new Blob([ui("# Review card\n\n", "# 复习卡\n\n"), card.q, "\n\n", card.a, "\n"], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = h("a", { download: ui("review-card.md", "复习卡.md"), href: url });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}

export function probeCard(ctx, p, draft, busy) {
  const kids = [h("p", { class: "q" }, rich(p.question))];
  if (p.status === "open") kids.push(...answerForm(ctx, p, draft));
  if (p.answer && p.status !== "open") kids.push(h("p", { class: "pre mine" }, (language === "en" ? `Your answer — ${p.answer}` : `你答：${p.answer}`)));
  if (p.status === "answered") kids.push(h("p", { class: "cap" }, busy && p.kind !== "predict" ? ui("Checking against the code…", "正在对照代码判…") : p.kind === "predict" ? ui("Saved. Check your prediction after the agent changes a file.", "记下了。等 agent 改了文件，再对答案。") : ui("Not graded yet.", "还没判出来。")),
    busy ? null : h("button", { onclick: () => ctx.act(`/probes/${p.id}/regrade`) }, p.kind === "predict" ? ui("Check answer", "对答案") : ui("Check again", "再判一次")),
    busy && p.kind !== "predict" ? null : h("button", { onclick: () => ctx.act(`/probes/${p.id}/skip`) }, ui("Discard question", "放弃这道题")));
  if (p.status === "graded") kids.push(h("p", { class: `result ${p.result}` }, (language === "en" ? `${RESULT[p.result]} · Confidence — ${SURE[p.confidence]}` : `${RESULT[p.result]} · 你当时${SURE[p.confidence]}`)));
  if (p.status === "skipped") kids.push(h("p", { class: "cap" }, ui("This question won’t count toward your progress.", "这道题不计入记录。")));
  if (["graded", "skipped"].includes(p.status) && p.expected) kids.push(h("details", {}, h("summary", {}, ui("Sample answer", "参考答案")), h("p", { class: "pre" }, rich(p.expected))));
  const card = p.result !== "right" && cardOf(p);
  if (card) kids.push(h("button", { onclick: e => exportCard(ctx, card, e.currentTarget) }, ui("Download review card", "下载复习卡")));
  if (p.status === "graded") kids.push(h("button", { class: "quiet", onclick: () => ctx.act(`/probes/${p.id}/void`) }, ui("Exclude incorrect grading", "判得不对，不计入")));
  const name = { check: p.round ? ui("Confirm", "再确认一次") : ui("Check my work", "检查一下"), teach: ui("Explain it back", "你来讲"), predict: ui("Predict next", "猜下一步") }[p.kind];
  return h("section", { class: `probe ${p.status}`, "data-id": p.id, "aria-label": name }, h("h4", {}, name), kids);
}

function answerForm(ctx, p, draft) {
  const box = h("textarea", { rows: p.kind === "teach" ? 6 : 3, "aria-label": ui("Your answer", "你的回答"), placeholder: ui("Give it a try. A partial answer is fine.", "先自己想，写不全也没关系"), oninput: () => { draft.text = box.value; draft.save(); } });
  box.value = draft.text || "";
  const sure = h("div", { class: "sure", role: "group", "aria-label": ui("Confidence", "把握") }, h("span", {}, ui("Confidence", "把握：")), [1, 2, 3].map(n =>
    h("button", { "aria-pressed": String(draft.confidence === n), onclick: e => { draft.confidence = n; draft.save(); [...sure.querySelectorAll("button")].forEach(b => b.setAttribute("aria-pressed", b === e.currentTarget)); } }, SURE[n])));
  const go = async e => {
    if (!box.value.trim()) { box.focus(); return toast(ui("Write an answer first. “I don’t know” is fine.", "先写点什么。不知道就写「不知道」。")); }
    if (!draft.confidence) return toast(ui("Choose your confidence level.", "先选一下你有多大把握。"));
    const b = e.currentTarget; b.disabled = true;
    if (!await ctx.act(`/probes/${p.id}/answer`, { text: box.value, confidence: draft.confidence })) b.disabled = false;
  };
  return [box, sure, h("div", { class: "row" }, h("button", { class: "primary", onclick: go }, ui("Submit", "提交")), h("button", { onclick: () => ctx.act(`/probes/${p.id}/skip`) }, ui("Skip", "跳过")))];
}

export class Learn {
  constructor(ctx) {
    this.ctx = ctx; this.data = null; this.open = new Set();
    this.el = h("div", { class: "pane learn", role: "region", "aria-label": ui("Learn", "学习") });
  }

  load(data) { this.data = data; this.render(); }
  async refresh() { try { this.load(await api(`${this.ctx.base}/learn`)); } catch (x) { toast(x.message); } }
  name(key) { return this.data?.concepts.find(c => c.key === key)?.name || key; }

  render() {
    const d = this.data, top = this.el.scrollTop;
    if (!d.has_map) {
      this.el.replaceChildren(h("div", { class: "intro" }, h("p", {}, ui("Build a learning map to see the main concepts, five learning stages, and which files to read first.", "先建一份学习地图：讲解器会通读这个 repo，列出该懂的概念、五级学习路径和最值得读的几个文件。")),
        h("p", { class: "cap" }, ui("The model will read the repo, then use your questions and answers to suggest what to review. This takes a few minutes.", "之后它会根据你的提问和回答，标出你卡在哪里。用讲解的模型，要几分钟。")),
        h("button", { class: "primary", onclick: () => this.ctx.act("/learn/map") }, ui("Build learning map", "建学习地图"))));
      return;
    }
    this.el.replaceChildren(...[this.path(d), this.nextUp(d), this.gaps(d), this.concepts(d), this.reading(d), this.settings(d)].filter(Boolean));
    this.el.scrollTop = top;
  }

  path(d) {
    return h("section", {}, h("h3", {}, d.finished ? ui("All five levels complete", "五级都过了") : (language === "en" ? `Level ${d.level}` : `你在第 ${d.level} 级`)), h("ol", { class: "levels" }, d.levels.map((l, i) => {
      const n = i + 1, core = d.concepts.filter(c => c.core && c.level === n), ok = core.filter(c => c.state === "solid").length;
      return h("li", { class: d.finished || n < d.level ? "past" : n === d.level ? "now" : "" }, h("details", { open: !d.finished && n === d.level }, h("summary", {}, h("b", {}, LEVELS[i]), h("span", {}, `${ok}/${core.length}`)),
        h("p", {}, rich(l.goal)), h("p", {}, h("b", {}, ui("Common pitfalls", "容易误解：")), rich(l.mistakes)), h("p", {}, h("b", {}, ui("Practice", "练习：")), rich(l.practice)), h("p", {}, h("b", {}, ui("To pass", "过关：")), rich(l.pass)),
        h("p", { class: "cap" }, ui("To pass, answer questions about each core concept correctly twice, with time in between.", "这一级的核心概念都隔一阵答对两次，才算过。"))));
    })));
  }

  actions(c) {
    return h("div", { class: "row" },
      h("button", { onclick: () => this.ctx.chat.ask((language === "en" ? `Explain “${c.name}”. What does it do in this project, how does it work, and why is it needed?` : `给我讲讲「${c.name}」：它在这个 repo 里做什么、怎么运作、为什么需要它。`)) }, ui("Explain this", "讲给我听")),
      h("button", { onclick: () => this.ctx.act("/learn/teach", { concept: c.key }) }, ui("Let me explain", "我来讲一遍")),
      h("button", { onclick: () => this.ctx.act("/learn/quiz", { concept: c.key }) }, ui("Quiz me", "考考我")));
  }

  nextUp(d) {
    const c = d.concepts.find(x => x.key === d.next);
    return c && !d.gaps.length ? h("section", {}, h("h3", {}, ui("Up next", "下一个该学的")), h("p", {}, h("b", {}, c.name), " ", this.badge(c)), h("p", {}, rich(c.about)), this.actions(c)) : null;
  }

  gaps(d) {
    if (!d.gaps.length) return null;
    return h("section", { class: "gaps" }, h("h3", {}, ui("Worth reviewing", "你卡在这里")), h("ol", {}, d.gaps.map(g => {
      const c = d.concepts.find(x => x.key === g.key), p = [...this.ctx.chat.probes.values()].reverse().find(x => x.key === g.key && x.result !== "right" && cardOf(x));
      const from = g.start ? (language === "en" ? `Start with the prerequisite “${this.name(g.start)}”, then explain this concept. ` : `先从它的前置「${this.name(g.start)}」补起，再讲它。`) : "";
      return h("li", {}, h("b", {}, g.name), h("p", {}, feedback(g.reason)), c.evidence[0] ? this.evidence(c.evidence[0]) : null, g.start ? h("p", {}, d.concepts.find(x => x.key === g.start).state === "shaky" ? (language === "en" ? `You may need to revisit “${this.name(g.start)}” first.` : `根子可能在它的前置「${this.name(g.start)}」，那里也不牢。`) : (language === "en" ? `Consider starting with “${this.name(g.start)}” (${d.concepts.find(x => x.key === g.start).state === "untouched" ? ui("new to you", "还没碰过") : ui("needs practice", "还没考稳")}).` : `它的前置「${this.name(g.start)}」${d.concepts.find(x => x.key === g.start).state === "untouched" ? ui("new to you", "还没碰过") : ui("needs practice", "还没考稳")}，可以先看。`)) : null,
        h("div", { class: "row" }, h("button", { class: "primary", onclick: () => this.ctx.chat.ask((language === "en" ? `I’m still unsure about “${g.name}”. ${from}Focus on what I missed last time. Give me a five-minute refresher.` : `我在「${g.name}」上不牢。${from}请针对我之前没答好的地方，用五分钟能读完的篇幅帮我补上。`)) }, ui("Review this", "从这里补")),
          h("button", { onclick: () => this.ctx.act("/learn/quiz", { concept: g.key }) }, ui("Quiz me", "考考我")),
          p ? h("button", { onclick: e => exportCard(this.ctx, cardOf(p), e.currentTarget) }, ui("Download review card", "下载复习卡")) : null));
    })));
  }

  badge(c) { return h("span", { class: `state ${c.state}` }, STATE[c.state]); }

  evidence(e) {
    const from = e.repo_id === this.ctx.rid ? "" : (language === "en" ? ` (in ${e.repo})` : `（在 ${e.repo}）`);
    return h("p", { class: "evidence" }, h("span", {}, `${clock(e.ts)}${from} `), e.source === "probe"
      ? [(language === "en" ? `Question — ` : `问：`), rich(e.note.length > 60 ? `${e.note.slice(0, 60)}…` : e.note), (language === "en" ? ` You answered “${e.quote}” → ${RESULT[e.result]}, ${SURE[e.confidence]}${e.first ? "" : ui(" (after review)", "（补讲后）")}` : `　你答：「${e.quote}」→ ${RESULT[e.result]}，${SURE[e.confidence]}${e.first ? "" : ui(" (after review)", "（补讲后）")}`)]
      : (language === "en" ? `You said “${e.quote}”` : `你说：「${e.quote}」`));
  }

  concepts(d) {
    const count = Object.entries(STATE).map(([k, t]) => `${t} ${d.concepts.filter(c => c.state === k).length}`).join(" · ");
    return h("section", {}, h("h3", {}, ui("Concepts ", "概念 "), h("button", { onclick: () => this.graph() }, ui("Concept graph", "关系图"))), h("p", { class: "cap" }, count), LEVELS.map((name, i) => {
      const rows = d.concepts.filter(c => c.level === i + 1);
      return rows.length ? [h("h4", {}, `${i + 1} ${name}`), h("ul", { class: "concepts" }, rows.map(c => h("li", {}, this.concept(c))))] : [];
    }).flat());
  }

  concept(c) {
    return h("details", { open: this.open.has(c.key), ontoggle: e => this.open[e.currentTarget.open ? "add" : "delete"](c.key) },
      h("summary", {}, h("span", {}, c.name, c.core ? h("em", {}, ui("Prerequisites", "先懂")) : null), this.badge(c)),
      h("p", {}, rich(c.about)), h("p", { class: "cap" }, LAYER[c.layer], c.prereqs.length ? (language === "en" ? ` · First learn ${c.prereqs.map(k => this.name(k)).join(ui(", ", "、"))}` : `，前置：${c.prereqs.map(k => this.name(k)).join(ui(", ", "、"))}`) : ""),
      c.reason ? h("p", {}, (language === "en" ? `Why “${STATE[c.state]}”? ${feedback(c.reason)}` : `为什么是「${STATE[c.state]}」：${feedback(c.reason)}`)) : null, c.evidence.map(e => this.evidence(e)), this.actions(c),
      this.data.sheets.includes(c.key) ? h("button", { onclick: () => this.sheet(c.key) }, ui("View reference", "看速查表")) : h("button", { onclick: () => this.ctx.act("/learn/sheet", { concept: c.key }) }, ui("Create a quick reference", "做一页速查表")));
  }

  reading(d) {
    return d.reading.length ? h("section", {}, h("h3", {}, ui("Files to read first", "最值得读的文件")), h("ol", { class: "reading" }, d.reading.map(r => h("li", {},
      h("button", { class: "ref", onclick: () => this.ctx.panel.peek(r.path, 1, 1) }, r.path), h("p", {}, rich(r.why)), h("p", {}, h("b", {}, ui("Read — ", "看：")), rich(r.focus)), h("p", { class: "cap" }, ui("Skip — ", "可跳过："), rich(r.skip)))))) : null;
  }

  settings(d) {
    const box = h("input", { type: "checkbox", checked: !d.probing, onchange: async () => { if (!await this.ctx.act("/learn/probing", { on: !box.checked }, false)) box.checked = !box.checked; else d.probing = !box.checked; } });
    return h("section", {}, h("label", {}, box, ui(" Explanations only. Turn off periodic quizzes.", " 只讲不问（不再每隔几轮出一道题）")), h("p", {}, h("button", { onclick: () => this.ctx.act("/learn/map") }, ui("Update learning map", "更新学习地图")), h("span", { class: "cap" }, ui(" Your progress will be kept.", " 学习记录会保留"))));
  }

  dialog(title, ...kids) {
    const d = h("dialog", { class: "sheet", "aria-label": title, onclose: () => d.remove(), onclick: e => { if (e.target === d) d.close(); } }, h("div", { class: "bar" }, h("b", {}, title), h("button", { onclick: () => d.close() }, ui("Close", "关闭"))), kids);
    document.body.append(d); d.showModal();
    return d;
  }

  async sheet(key) {
    let s;
    try { s = await api(`${this.ctx.base}/learn/sheet/${encodeURIComponent(key)}`); } catch (x) { return toast(x.message); }
    const m = s.ref.match(/^(.+?):(\d+)(?:-(\d+))?$/);
    const list = (title, xs) => xs.length ? [h("h4", {}, title), h("ul", {}, xs.map(x => h("li", {}, rich(x))))] : [];
    const d = this.dialog((language === "en" ? `Quick reference · ${this.name(key)}` : `速查表：${this.name(key)}`), h("p", { class: "cap" }, ui("Try answering before you look. It’s easier to recognize an answer than to recall it.", "先答再看。直接看内容容易觉得「都记得」，其实没有。")),
      h("ol", { class: "tests" }, s.tests.map(t => h("li", {}, h("p", {}, rich(t.q)), h("details", {}, h("summary", {}, ui("Show answer", "看答案")), h("p", {}, rich(t.a))), h("button", { onclick: e => exportCard(this.ctx, t, e.currentTarget) }, ui("Download review card", "下载复习卡"))))),
      h("details", {}, h("summary", {}, ui("Quick reference", "速查内容")), h("p", {}, h("b", {}, rich(s.one_line))), list(ui("Key points", "要点"), s.ideas), h("h4", {}, ui("Examples", "例子")), h("p", {}, rich(s.example), " ",
        h("button", { class: "ref", onclick: () => { d.close(); this.ctx.panel.peek(m[1], +m[2], +(m[3] || m[2])); } }, s.ref)), list(ui("Common mistakes", "常见误解"), s.mistakes), list(ui("Before you start", "动手前检查"), s.checklist)),
      h("p", {}, h("button", { onclick: () => { d.close(); this.ctx.act("/learn/sheet", { concept: key }); } }, ui("Rebuild", "重做一页"))));
  }

  async graph() {
    const cs = this.data.concepts, id = new Map(cs.map((c, i) => [c.key, `n${i}`]));
    const label = s => s.replace(/[\r\n]+/g, " ").replace(/[&<>"#;]/g, x => `#${x.codePointAt(0)};`);
    const src = ["flowchart LR", ...cs.map(c => `${id.get(c.key)}["${label(c.name)}<br/>${STATE[c.state]}"]:::${c.state}`), ...cs.flatMap(c => c.prereqs.map(k => `${id.get(k)} --> ${id.get(c.key)}`)),
      "classDef solid fill:#cfe9d6,stroke:#2e7d4f,color:#12301f", "classDef shaky fill:#f9d5cf,stroke:#b3261e,color:#3d0f0b", "classDef unknown fill:#fbe9b7,stroke:#a07400,color:#352700", "classDef untouched fill:#e9ecea,stroke:#8a9490,color:#2a302e"].join("\n");
    const box = h("div", { class: "diagram" });
    this.dialog(ui("Arrows point from prerequisites to the concepts that depend on them.", "概念关系：箭头从前置指向后面的概念"), box).classList.add("wide");
    try { box.innerHTML = (await mermaid.render(`g${++seq}`, src)).svg; }   // mermaid strict 模式的输出，同 panel.js
    catch (x) { box.replaceChildren(h("p", { class: "error" }, (language === "en" ? `Couldn’t draw the concept graph. ${String(x.message).slice(0, 200)}` : `关系图画不出来：${String(x.message).slice(0, 200)}`))); }
  }
}
