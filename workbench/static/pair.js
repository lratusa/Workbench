/* One agent directing another: the line between them, what they said to each other, and exactly what changed. */
import { ago, el, span } from "./dom.js";
import { markdown, plain } from "./markdown.js";

export const AGENTS = { claude: "Claude", codex: "Codex", kimi: "Kimi", gemini: "Gemini" };

/* What the pair is doing: words, tone, and where the work is now (worker, lead, closed, broken). */
export function stage(j, sessions) {
  const lead = AGENTS[j.lead.agent], worker = AGENTS[j.agent];
  if (j.approved) return ["已通过", "good", "closed"];
  if (j.state === "running") return [worker + " 正在执行", "work", "worker"];
  if (j.state === "queued" || j.state === "routing") return ["排队中", "", "worker"];
  if (j.state === "failed") return [worker + " 失败", "bad", "broken"];
  if (j.state === "cancelled") return ["已停止", "", "broken"];
  const status = j.lead.job ? "working" : sessions.find((s) => s.id === j.lead.session)?.status;
  if (status === "working") return [lead + " 正在检查", "lead", "lead"];
  if (status === "等你处理") return [lead + " 需要你处理", "need", "lead"];
  return [status ? lead + " 尚未检查" : "未检查，" + lead + " 的会话已关闭", "need", "lead"];
}

/* A git patch as [kind, old line, new line, text]. */
export function patchLines(patch) {
  const out = [];
  let before = 0, after = 0, inside = false;
  for (const line of patch.replace(/\n$/, "").split("\n")) {
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@ ?(.*)$/);
    if (hunk) {
      [before, after, inside] = [Number(hunk[1]), Number(hunk[2]), true];
      out.push(["gap", null, null, hunk[3]]);
    } else if (!inside || line.startsWith("\\")) continue;
    else if (line[0] === "+") out.push(["new", null, after++, line.slice(1)]);
    else if (line[0] === "-") out.push(["gone", before++, null, line.slice(1)]);
    else out.push(["same", before++, after++, line.slice(1)]);
  }
  return out;
}

const count = (c) => el("span", { className: "count-lines" }, c.added ? el("span", { className: "plus", textContent: "+" + c.added }) : "",
  c.removed ? el("span", { className: "minus", textContent: "−" + c.removed }) : "", c.binary ? "binary" : "");
const took = (seconds) => seconds < 60 ? Math.max(1, Math.round(seconds)) + " 秒" : span(seconds);
/* The latest step. Its own words are steps too; those are already on screen in full. */
function step(t) {
  const latest = t.activity.at(-1) || "正在查看目录…";
  return t.said && t.said.split(/\s+/).join(" ").startsWith(latest) ? "处理中…" : latest;
}
const many = (n, one, more = one + "s") => n + " " + (n === 1 ? one : more);

/* ---- the line between them */

export function drawLine(j, sessions) {
  const [label, tone, at] = stage(j, sessions), last = j.turns.at(-1);
  const now = j.state === "running" ? step(last) : at === "lead" && last ? many(last.changed || 0, "file") + " 修改于第 " + j.turns.length : "";
  const since = j.state === "running" && last.started ? " · " + took(Date.now() / 1000 - last.started) : "";
  return [
    el("h1", { textContent: j.title }),
    el("p", { className: "meta", textContent: [j.project, "started " + ago(j.created), j.source && "会话副本“" + j.source + "”"].filter(Boolean).join(" · ") }),
    el("div", { className: "line at-" + at },
      el("span", { className: "end lead", textContent: AGENTS[j.lead.agent] }),
      el("span", { className: "track", ariaHidden: "true" }, el("span", { className: "bead" })),
      el("span", { className: "end worker", textContent: AGENTS[j.agent] })),
    el("p", { className: "now-line", role: "status" }, el("span", { className: "state " + tone, textContent: label + since }),
      el("span", { className: "meta", textContent: (now ? now + " · " : "") + "第 " + Math.max(1, j.turns.length) })),
    ...(j.approved ? [el("div", { className: "said verdict" }, el("p", { className: "who" }, el("strong", { textContent: AGENTS[j.lead.agent] }), " 已通过",
      el("span", { className: "when", textContent: ago(j.approved.time) })), markdown(j.approved.text))] : []),
  ];
}

/* ---- what they said */

const unfolded = new Set();
/* Long messages from the lead start short: the person mostly wants to see the exchange, not every brief in full. */
function clipped(key, words) {
  const box = markdown(words);
  if (words.length < 700 && words.split("\n").length < 12) return [box];
  const more = el("button", { type: "button", className: "act" });
  const draw = () => { box.classList.toggle("clip", !unfolded.has(key)); more.textContent = unfolded.has(key) ? "收起" : "展开全文"; more.ariaExpanded = unfolded.has(key); };
  more.onclick = () => { unfolded.has(key) ? unfolded.delete(key) : unfolded.add(key); draw(); };
  draw();
  return [box, more];
}

function copyButton(words) {
  const copy = el("button", { type: "button", className: "act", textContent: "复制" });
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(plain(words)); copy.textContent = "已复制"; } catch { copy.textContent = "未能复制"; }
    setTimeout(() => { copy.textContent = "复制"; }, 2000);
  };
  return copy;
}

const said = (who, name, did, when, ...body) => el("li", { className: "said " + who },
  el("p", { className: "who" }, el("strong", { textContent: name }), " " + did, when && el("span", { className: "when", textContent: when })), ...body.flat());

export function drawTalk(j, { fold, attachedNames, pick }) {
  const lead = AGENTS[j.lead.agent], worker = AGENTS[j.agent], out = [];
  j.turns.forEach((t, i) => {
    const last = i === j.turns.length - 1, live = last && j.state === "running", key = j.id + i;
    if (t.by === "person") out.push(said("person", "你", "发给 " + worker, "", el("div", { className: "answer" }, el("p", { textContent: t.text })), attachedNames(t.attachments)));
    else if (!t.retry) out.push(said("lead", lead, t.review ? "请求修改" : i ? "continued" : "briefed " + worker, "", clipped(key, t.text)));
    if (!t.started) return;
    const words = t.answer || t.said, steps = t.activity.length;
    const did = live ? "正在执行" : { failed: "failed", cancelled: "已停止", redirected: "已中断" }[t.outcome] || "完成轮次 " + (i + 1);
    const body = [];
    if (live) body.push(t.said ? markdown(t.said) : "", el("p", { className: "meta live", textContent: step(t) }));
    else if (words) body.push(!t.answer && el("p", { className: "meta", textContent: "最后一条消息" }), markdown(words));
    if (t.denied) body.push(el("p", { className: "notice", textContent: many(t.denied, "个操作被", "个操作被") + "拦截于 " + worker + " 的安全检查。" }));
    if (!live) body.push(el("p", { className: "acts" }, words && copyButton(words),
      t.changes?.length ? el("button", { type: "button", className: "act", textContent: "查看 " + many(t.changed, "变更的文件"), onclick: () => pick(i + 1) })
        : t.changes && el("span", { className: "meta", textContent: "没有文件变更" })));
    if (steps) body.push(fold("a" + i, "Steps (" + steps + (steps === 40 ? ", latest" : "") + ")", el("ol", {}, ...t.activity.map((a) => el("li", { textContent: a })))));
    out.push(said("worker", worker, did, t.ended && t.started ? took(t.ended - t.started) : "", body.filter(Boolean)));
  });
  if (j.error) out.push(el("li", {}, el("p", { className: "notice bad", textContent: j.error })));
  return el("ol", { className: "talk" }, ...out);
}

/* ---- what changed */

const shown = { key: "", files: null, open: new Set() };

function diff(file) {
  if (file.binary) return el("p", { className: "meta", textContent: "仅支持对比文本文件。" });
  if (file.secret) return el("p", { className: "meta", textContent: "可能包含敏感信息，已隐藏。" });
  if (!file.patch) return el("p", { className: "meta", textContent: "文件过大，无法预览。" });
  const lines = patchLines(file.patch);
  if (lines[0] && !lines[0][3]) lines.shift(); // nothing above it to mark
  const rows = lines.map(([kind, a, b, text]) => el("div", { className: "ln " + kind },
    el("span", { className: "no", textContent: a ?? "" }), el("span", { className: "no", textContent: b ?? "" }),
    el("code", { textContent: kind === "gap" ? text || "…" : text })));
  return el("div", { className: "diff" + (file.status === "new" ? " only-new" : "") }, rows.length ? el("div", { className: "lines" }, ...rows) : el("p", { className: "meta", textContent: "Only its name or mode changed." }),
    file.cut && el("p", { className: "meta", textContent: "其余内容过长，未显示。" }));
}

function fileRow(c) {
  const cut = c.path.lastIndexOf("/") + 1, box = el("details", { className: "file", open: shown.open.has(c.path) });
  const fill = () => { if (box.open && box.children.length < 2) box.append(diff(c)); };
  box.append(el("summary", {}, el("span", { className: "path" }, el("span", { className: "dir", textContent: c.path.slice(0, cut) }), c.path.slice(cut),
    c.was && el("small", { textContent: "was " + c.was })), c.status !== "changed" && el("span", { className: "tag " + c.status, textContent: c.status }), count(c)));
  box.addEventListener("toggle", () => { box.open ? shown.open.add(c.path) : shown.open.delete(c.path); fill(); });
  fill();
  return box;
}

/* `round` is a number, or 0 for everything since the start. */
export async function drawChanges(box, j, round, { api, pick }) {
  const finished = j.turns.filter((t) => t.changes), worker = AGENTS[j.agent], key = [j.id, round, finished.length, j.untracked].join("|");
  if (shown.key === key && box.children.length) return;
  if (shown.key.split("|")[0] !== j.id) shown.open.clear();
  shown.key = key;
  const select = el("select", { ariaLabel: "选择要查看的改动" }, el("option", { value: 0, textContent: "从开始到现在" }),
    ...j.turns.map((t, i) => t.changes && el("option", { value: i + 1, textContent: "第 " + (i + 1) })));
  select.value = round;
  select.onchange = () => pick(Number(select.value), false);
  const head = (total) => el("div", { className: "head" }, el("h2", {}, "变更 ", total), finished.length > 1 && select);
  if (!finished.length) {
    box.replaceChildren(head(""), el("p", { className: "hint", textContent: j.untracked ? "Changes can't be shown for this folder. " + j.untracked : "The files " + worker + " changes show up here at the end of each round." }));
    return;
  }
  let files;
  try { files = await api("jobs/" + j.id + "/changes" + (round ? "?round=" + round : "")); } catch (err) {
    if (shown.key === key) { shown.key = ""; box.replaceChildren(head(""), el("p", { className: "error", textContent: err.message })); }
    return;
  }
  if (shown.key !== key) return; // the person has moved on meanwhile
  // side by side there is room, so start with something to read
  if (files.length && !files.some((c) => shown.open.has(c.path)) && (files.length === 1 || matchMedia("(min-width: 64rem)").matches)) shown.open.add(files[0].path);
  const sum = (what) => files.reduce((n, c) => n + c[what], 0);
  box.replaceChildren(head(files.length ? count({ added: sum("added"), removed: sum("removed") }) : ""),
    files.length ? el("div", { className: "file-list" }, ...files.map(fileRow)) : el("p", { className: "hint", textContent: "没有文件变更。" }),
    j.untracked && el("p", { className: "notice", textContent: "后续改动未记录。" + j.untracked }) || "");
}
