import { projectDesk } from "./pc.js";
import { machineStatus } from "./status.js";
import { attacher } from "./attach.js";
import { $, ago, el, size, span } from "./dom.js";
import { markdown, plain } from "./markdown.js";
import * as notify from "./notify.js";
import { AGENTS, drawChanges, drawLine, drawTalk, stage } from "./pair.js";
import * as passkey from "./passkey.js";
import { canShare, forgetDetachedShares, LIMIT, forgetShares, shareButton, useFileSheet } from "./share.js";
import { close as closeViewer, saveAction, view } from "./viewer.js";

const JOB_STATES = {
  routing: ["选择项目中", "work"], needs_choice: ["等你处理", "need"], queued: ["排队中", ""],
  running: ["运行中", "work"], done: ["已完成", "good"], failed: ["失败", "bad"], cancelled: ["已停止", ""],
};
const PC_STATES = {
  working: ["运行中", "work"], "等你处理": ["等你处理", "need"], idle: ["空闲", ""], open: ["Open", ""],
  "暂无更新": ["暂无更新", "need"],
};
const BUSY = ["routing", "queued", "running"];

const drawn = {}; // what is on screen now, to skip redrawing the same
let version;
async function api(path, body) {
  let res;
  try {
    res = await fetch("/api/" + path, body === undefined ? {} : body instanceof Blob ? {
      method:"POST", headers:{"Content-Type":"application/octet-stream"}, body,
    } : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    $("offline").hidden = false;
    throw new Error("连接不上电脑，请稍后再试。");
  }
  const data = await res.json().catch(() => ({}));
  // 502 and the like come from Tailscale when the service on the PC is not running
  $("offline").hidden = res.status < 502;
  const now = res.headers.get("X-Workbench"), unread = Number(res.headers.get("X-Unread"));
  if (res.headers.has("X-Unread") && unread !== drawn.unread) {
    drawn.unread = unread;
    $("unread").hidden = !unread;
    $("unread").textContent = unread;
    notify.badge(unread);
  }
  if (now) version = version || now;
  if (now && now !== version && body === undefined && !busyHere()) location.reload();
  if (res.status === 401 && path !== "login") show("login");
  if (!res.ok) throw Object.assign(new Error(typeof data.detail === "string" ? data.detail : "Something went wrong (" + res.status + ")."), { status: res.status });
  return data;
}
/* Sends a message. If the phone is locked or changes network just after the tap, the PC may have it without us knowing.
   So sending it again carries the same ticket, and the PC takes each ticket once. Typing anything makes it a new message. */
let tickets = {};
async function deliver(path, message, how = {}) {
  const key = path + JSON.stringify(message);
  tickets[key] ??= crypto.randomUUID();
  const answered = await api(path, { ...message, ...how, ticket: tickets[key] });
  delete tickets[key];
  return answered;
}
/* A new version of the page waits until nothing would be lost. Typed text is saved, picked files and choices aren't. */
const busyHere = () => desk.dirty() || [newFiles, replyFiles, continueFiles].some((f) => f.any) || !!document.querySelector("dialog[open]")
  || /TEXTAREA|INPUT|SELECT/.test(document.activeElement?.tagName) || $("new-project").value || $("new-agent").value;

const stateTag = ([label, tone]) => el("span", { className: "state " + tone, textContent: label });
function jobState(j, started) {
  const [label, tone] = JOB_STATES[j.state];
  if (j.state === "routing" && j.copy_of) return stateTag(["正在复制会话", tone]);
  return stateTag([j.state === "running" && started ? label + " · " + span(Date.now() / 1000 - started) : label, tone]);
}
const attachedNames = (list) => !list?.length ? "" :
  el("p", { className: "meta attached", textContent: "附件 · " + list.map((a) => a.name + " (" + size(a.size) + ")").join(", ") });

/* Redraw only when the data changed, so scrolling, selection and open sections survive polling. */
function changed(key, data) {
  const now = JSON.stringify(data) + Math.floor(Date.now() / 60000);
  if (drawn[key] === now) return false;
  drawn[key] = now;
  return true;
}
function keepOpen(box) {
  const open = new Set([...box.querySelectorAll("details[open]")].map((d) => d.dataset.key));
  return (key, label, ...body) => {
    const d = el("details", { open: open.has(key) }, el("summary", { textContent: label }), ...body);
    d.dataset.key = key;
    return d;
  };
}

/* ---- the list of jobs */

let showAway = false;
function drawJobs(list, sessions) {
  const query = $("search").value.trim();
  if (!query) $("search").hidden = list.length < 6;
  if (!changed("jobs", [list, query, showAway, list.map((j) => j.lead && stage(j, sessions))])) return;
  const away = list.filter((j) => j.away).length, visible = list.filter((j) => query || showAway || !j.away);
  $("show-away").hidden = !away || !!query;
  $("show-away").textContent = showAway ? "隐藏已归档任务" : "显示 " + away + " 条归档";
  $("no-jobs").hidden = visible.length > 0;
  $("no-jobs").textContent = query ? "没有找到“" + query + "”." : "还没有任务。结果和文件会出现在这里。";
  $("job-list").replaceChildren(...visible.map((j) => el("li", { className: j.unread ? "unread" : "" }, el("a", { className: "row", href: "#/job/" + j.id },
    el("span", { className: "top" }, j.lead ? stateTag(stage(j, sessions)) : jobState(j, j.started), el("span", { className: "when", textContent: ago(j.updated) })),
    el("strong", { textContent: j.title }, j.unread && el("span", { className: "unseen", textContent: "（新）" })),
    el("span", { className: "now", textContent: [j.project, j.lead ? AGENTS[j.lead.agent] + " 指挥 " + AGENTS[j.agent] : AGENTS[j.agent], j.lead && "轮次 " + j.rounds, j.away && "已归档"].filter(Boolean).join(" · ") }),
    j.state === "running" && j.now ? el("span", { className: "now", textContent: j.now }) : "",
  ))));
}
$("show-away").addEventListener("click", () => { showAway = !showAway; refresh(); });
let typing;
$("search").addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(refresh, 250); });

/* ---- agents open on the PC */

const desk = projectDesk(api, refresh);
const machine = machineStatus(()=>show("login"));
function drawSessions(list) {
  const active = list.filter((s) => s.status === "working").length;
  $("pc-count").textContent = active ? "(" + active + ")" : "";
}


function drawSession(s) {
  $("continue-form").hidden = true;
  if (!changed("session", s)) return;
  $("session-body").replaceChildren(
    el("h1", { textContent: s.title }),
    el("a", { className:"desk-link", href:"#/desk/"+s.agent+"-"+s.id, textContent:"查看电脑原会话 ›" }),
    el("p", { className: "meta" }, stateTag(PC_STATES[s.status] || [s.status, ""]), " · " + [AGENTS[s.agent], ago(s.updated)].filter(Boolean).join(" · ")),
    el("p", { className: "meta", textContent: s.path + (s.started ? " · opened " + ago(s.started) : "") }),
    ...s.recent.map((m) => m.who === "user" ? el("div", { className: "asked", textContent: m.text }) : markdown(m.text)),
    s.recent.length ? "" : el("p", { className: "hint", textContent: "No recent messages." }));
}

const lessonUrl = (_port, path) => "/learn" + path;
function drawLessons(t) {
  $("learn-off").hidden = t.running || Boolean($("learn-form").querySelector(".error").textContent);
  if ($("lesson-recent")) $("lesson-recent").hidden = !t.repos.length;
  if (!changed("learn", t)) return;
  $("lesson-list").replaceChildren(...t.repos.map((r) => el("li", {},
    el("a", { className: "row", href: lessonUrl(t.port, "/r/" + r.id) }, el("strong", { textContent: r.name })))));
}

/* ---- one job */

function answer(j, t, i) {
  const words = t.answer || (t.outcome !== "done" && t.said) || "";
  if (!words) return "";
  const copy = el("button", { type: "button", className: "act", textContent: "复制" });
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(plain(words)); copy.textContent = "已复制"; } catch { copy.textContent = "未能复制"; }
    setTimeout(() => { copy.textContent = "复制"; }, 2000);
  });
  const send = navigator.share && el("button", { type: "button", className: "act", textContent: "分享", ariaLabel: "分享回答",
    onclick: () => navigator.share({ text: plain(words) }).catch(() => {}) });
  return el("div", {}, !t.answer && el("p", { className: "meta", textContent: "最后一条消息" }), markdown(words),
    el("p", { className: "acts" }, copy, send));
}

function turn(j, t, i, fold) {
  const last = i === j.turns.length - 1, live = last && j.state === "running";
  const parts = [el("div", { className: "asked", textContent: t.text }), attachedNames(t.attachments)];
  if (t.picture_names?.length) parts.push(el("p", { className: "meta attached", textContent: "图片 · " + t.picture_names.join("、") }));
  for (const removed of t.withdrawn_parts || []) {
    parts.push(el("div", { className: "asked", textContent: removed.text }),
      el("p", { className: "meta", textContent: "已撤回，不会发送。" + removed.names.join("、") }));
  }
  if (t.withdrawn) return [...parts, el("p", { className: "meta", textContent: "已撤回，不会发送。" })];
  if (live) parts.push(t.said ? markdown(t.said) : "", el("p", { className: "meta live", textContent: t.activity.at(-1) || "启动中…" }));
  else parts.push(answer(j, t, i));
  if (t.outcome === "redirected") parts.push(el("p", { className: "meta", textContent: "被后续消息中断。" }));
  if (t.outcome === "cancelled" || (!last && !t.outcome && !t.answer)) parts.push(el("p", { className: "meta", textContent: "任务中途停止。" }));
  if (t.outcome === "failed" && !last) parts.push(el("p", { className: "meta", textContent: t.started == null ? "这次没有启动。" : "本次执行失败。" }));
  if (t.denied) parts.push(el("p", { className: "notice", textContent: t.denied + (t.denied === 1 ? " 个操作" : " 个操作") + "未通过工具的安全检查。" }));
  if (t.activity.length) parts.push(fold("a" + i, "执行记录 (" + t.activity.length + (t.activity.length === 40 ? "，最近" : "") + ")", el("ol", {}, ...t.activity.map((a) => el("li", { textContent: a })))));
  return parts;
}

function fileList(j) {
  const say = (words) => {
    const issue = $("job-body").querySelector(".files-error");
    if (issue) issue.textContent = words;
  };
  const since = j.turns.at(-1)?.started || 0, latest = j.files.filter((f) => f.time >= since), older = j.files.filter((f) => f.time < since);
  const address = (f, kind) => "api/jobs/" + j.id + "/" + kind + "/" + f.name.split("/").map(encodeURIComponent).join("/");
  const group = (title, files) => {
    if (!files.length) return "";
    const list = files.map((f) => ({ name: f.name.split("/").pop(), size: f.size, url: address(f, "files"), preview: address(f, "preview"), view: f.view, key: JSON.stringify([j.id, f.name, f.size, f.time]) }));
    const total = files.reduce((n, f) => n + f.size, 0);
    return el("section", {}, el("div", { className: "head" }, el("h2", { textContent: title }),
      canShare && files.length > 1 && total <= LIMIT && shareButton("all " + list.map((f) => f.key).join("|"), list, say, "全部分享 · " + files.length)),
      el("ul", { className: "files" }, ...files.map((f, i) => {
        const thumb = f.view === "image" && el("img", { src: list[i].preview + "?thumb=1&v=" + f.time, alt: "", loading: "lazy" });
        const label = [el("span", { className: "name" }, f.name, el("small", { textContent: size(f.size) }))];
        return el("li", {}, f.view ? el("button", { type: "button", className: "open", onclick: () => view(list[i]) }, thumb, ...label) : label[0],
          saveAction(list[i]),
          !useFileSheet && canShare && list[i].size <= LIMIT && shareButton(list[i].key, [list[i]], say));
      })));
  };
  return [group(older.length ? "新文件" : "文件", latest), group(latest.length ? "之前的文件" : "文件", older), el("p", { className: "error files-error", role: "alert" })];
}

function waitingList(j, busy) {
  if (!j.waiting?.length) return "";
  const problem = el("p", { className: "error", role: "alert" });
  const act = (label, run) => el("button", { type: "button", className: "act", textContent: label, onclick: async (e) => {
    e.target.disabled = true;
    try { await run(); } catch (err) { problem.textContent = err.message; }
    e.target.disabled = false;
    refresh();
  } });
  return el("section", { className: "waiting" }, ...j.waiting.map((w) => el("div", {}, el("div", { className: "asked", textContent: w.text }), attachedNames(w.attachments),
    el("p", { className: "acts" }, el("span", { className: "meta", textContent: busy ? "当前步骤结束后发送。" : "尚未发送。" }),
      act("撤回", async () => {
        const { text, attachments } = await api("jobs/" + j.id + "/withdraw", { id: w.id });
        replyFiles.restore(attachments);
        $("reply-text").value = [$("reply-text").value, text].filter(Boolean).join("\n\n");
        $("reply-text").dispatchEvent(new Event("input"));
      })))), busy ? "" : act("立即发送", () => api("jobs/" + j.id + "/send", {})), problem);
}

let round = 0; // whose changes are shown: one round, or 0 for everything since the start
function drawPair(j, sessions) {
  const pick = (n, go = true) => {
    round = n;
    drawChanges($("pair-changes"), j, round, { api, pick });
    if (go) $("pair-changes").scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };
  $("pair-head").replaceChildren(...drawLine(j, sessions));
  $("job-body").replaceChildren(...[drawTalk(j, { fold: keepOpen($("job-body")), attachedNames, pick }), ...(j.files.length ? fileList(j) : []), waitingList(j, BUSY.includes(j.state))].filter(Boolean));
  forgetDetachedShares();
  drawChanges($("pair-changes"), j, round, { api, pick });
}

function launchNotice(j, fold) {
  const bad = j.state === "failed" && j.turns.at(-1)?.invalid_input;
  if (bad) {
    const original = j.turns[bad.turn - 1];
    const filenames = bad.names || [...original.attachments.map((f) => f.name), ...(original.picture_names || [])];
    const which = bad.count > 1 ? "这 " + bad.count + " 条追加中的第 " + (bad.part + 1) + " 条" : "这条追加";
    const issue = el("p", { className: "notice bad", role: "alert",
      textContent: which + "没有发出。上次检查时，附件「" + bad.name + "」已变化或无法读取。" });
    const undo = el("button", { type: "button", className: "withdraw-invalid", textContent: "撤回这条追加" });
    undo.onclick = async () => {
      if (here()[1] !== j.id || !confirm("撤回" + which + "的文字和 " + filenames.length + " 个附件？文件会保留，其他消息不会自动发送。")) return;
      undo.disabled = true;
      try {
        await api("jobs/" + j.id + "/withdraw", { id: bad.id });
        if (here()[1] === j.id) refresh();
      } catch (err) {
        if (here()[1] !== j.id) return;
        issue.textContent = err.message;
        undo.disabled = false;
        if (err.status === 400 || err.status === 409) refresh();
      }
    };
    const conflict = j.error.startsWith("项目保护 · ");
    return el("section", {},
      conflict && el("p", { className: "notice bad", textContent: j.error + "本次未重新检查附件。" }),
      issue,
      el("div", { className: "asked", textContent: bad.text ?? original.text }),
      el("p", { className: "meta attached", textContent: "这条消息的附件 · " + filenames.join("、") }),
      el("p", { textContent: "可以恢复原文件后重试，或撤回这条追加再重新填写。" }), undo);
  }
  // Only attempts that never started are carried into the next prompt.
  let kept = 0;
  for (let i = j.turns.length - 1; i >= 0 && j.turns[i].started == null; --i) {
    if (j.turns[i].reply && !j.turns[i].retry && !j.turns[i].withdrawn) kept += j.turns[i].pending_count || 1;
  }
  const error = el("p", { className: "notice bad", textContent: j.error });
  const recover = j.turns.at(-1)?.recover_text;
  if (j.state === "failed" && recover) {
    const copy = el("button", { type: "button", textContent: "复制本次请求的文字" });
    copy.onclick = async () => {
      try { await navigator.clipboard.writeText(recover); copy.textContent = "已复制，尚未发送"; }
      catch { copy.textContent = "请展开下方文字，长按选择并复制"; }
    };
    return el("section", {}, error, copy, fold("recover-text", "查看可复制的文字", el("div", { className: "asked", textContent: recover })));
  }
  if (!kept || j.state !== "failed" || !j.error.startsWith("项目保护 · ")) return error;
  const retry = $("again-form");
  const label = retry?.querySelector("button")?.textContent;
  if (!label) return error;
  const reason = j.error.slice("项目保护 · ".length).split("。")[0];
  return el("section", {},
    el("p", { className: "notice", textContent: "上次检查时，" + reason + "。" }),
    el("p", { textContent: "已保留 " + kept + " 条追加记录，无需重发。" }),
    el("p", { textContent: "请先核对电脑上的会话。选 " + (AGENTS[j.agent] || "原工具") + "，点「" + label + "」。" +
      (j.session_id ? "项目检查通过后会在原会话里一起发送。换工具会另开会话，图片可能需要重新选择。" :
        "还没有可接续的会话。通过项目检查后会重新启动，并带上保留的文字。") }),
    fold("last-block", "查看上次的拦截提示", error),
    el("button", { type: "button", textContent: "查看重试选项 ↓",
      onclick: () => retry.scrollIntoView({ block: "center" }) }));
}

function drawJob(j, sessions) {
  $("job-desk").hidden = false;
  $("job-desk").href = "#/desk/job-" + j.id;
  $("job").classList.toggle("pair", !!j.lead);
  $("pair-head").hidden = $("pair-changes").hidden = !j.lead;
  $("reply-form").querySelector("label").textContent = j.lead ? "发给 " + AGENTS[j.agent] : "补充要求";
  $("reply-text").placeholder = j.lead ? AGENTS[j.lead.agent] + " 也会看到。你的要求优先。" : "继续这条任务…";
  const busy = BUSY.includes(j.state), choosing = j.state === "needs_choice", stuck = j.state === "failed" || j.state === "cancelled";
  $("choose-form").hidden = !choosing;
  $("again-form").hidden = !stuck || !!j.turns.at(-1)?.no_retry;
  $("reply-form").hidden = choosing;
  $("reply-form").querySelector(".primary").textContent = busy ? "本轮结束后发送" : "发送";
  $("send-now").hidden = j.state !== "running";
  $("stop").hidden = !busy && !choosing;
  $("away").hidden = busy || choosing;
  $("away").textContent = j.away ? "取消归档" : "归档";
  $("away").onclick = async () => { await api("jobs/" + j.id + "/away", { away: !j.away }).catch(() => {}); j.away ? refresh() : location.hash = "#/"; };
  $("notify-offer").hidden = !busy || !offerNews;
  if (!changed("job", [j, j.lead && stage(j, sessions)])) return;
  if (choosing && $("choose-form").dataset.job !== j.id) {
    $("choose-form").dataset.job = j.id;
    if (j.project) $("choose-project").value = j.project;
    $("choose-agent").value = j.agent || "claude";
  }
  if (stuck && $("again-form").dataset.job !== j.id + j.updated) {
    $("again-form").dataset.job = j.id + j.updated;
    $("again-agent").replaceChildren(...options([...(j.agent ? [] : [["", "自动"]]), ...Object.entries(AGENTS)]));
    $("again-agent").value = j.agent || "";
  }
  if (j.lead) return drawPair(j, sessions);
  const fold = keepOpen($("job-body")), earlier = j.turns.slice(0, -1);
  const parts = [
    el("h1", { textContent: j.title.split(/[。！？\n]/u)[0] || j.title }),
    el("p", { className: "meta" }, jobState(j, j.turns.at(-1)?.started), " · " + [j.project, AGENTS[j.agent], ago(j.updated)].filter(Boolean).join(" · ")),
  ];
  if (j.source) parts.push(el("p", { className: "meta", textContent: "接着“" + j.source + "”的副本继续。" }));
  if (!j.turns.length) parts.push(el("div", { className: "asked", textContent: j.text }), attachedNames(j.attachments));
  if (earlier.length) parts.push(fold("earlier", "先前的记录 (" + earlier.length + ")", el("div", { className: "earlier" }, ...earlier.flatMap((t, i) => turn(j, t, i, fold)).filter(Boolean))));
  if (j.turns.length) parts.push(...turn(j, j.turns.at(-1), j.turns.length - 1, fold));
  if (choosing) parts.push(el("p", { className: "notice", textContent: j.error || "请选择项目。" + j.reason }));
  else if (j.error) parts.push(launchNotice(j, fold));
  if (j.files.length) parts.push(...fileList(j));
  parts.push(waitingList(j, busy));
  if (j.prompt !== j.text) parts.push(fold("p", "发给 " + (AGENTS[j.agent] || "工具"), el("pre", { textContent: j.prompt })));
  $("job-body").replaceChildren(...parts.filter(Boolean));
  forgetDetachedShares();
}

/* ---- moving around */

const VIEWS = ["jobs", "pc", "desk", "session", "learn", "settings", "job"];
const beginMonitor=view=>machine.begin(view,()=>{for(const id of VIEWS)$(id).hidden=true;});
const handshake=el("p",{className:"page meta",role:"status",textContent:"正在连接工作台并核对登录…",hidden:true});
$("home").before(handshake);
const handshakeTimer=setTimeout(()=>{handshake.hidden=false;},650);
function show(which) {
  clearTimeout(handshakeTimer);handshake.hidden=true;
  const arriving = which !== "login" && $("home").hidden;
  $("login").hidden = which !== "login";
  $("home").hidden = which === "login";
  for (const id of VIEWS) $(id).hidden = which !== id;
  machine.show(which);
  const tab = { job: "jobs", session: "pc", desk: "pc" }[which] || which;
  for (const a of document.querySelectorAll("[data-tab]")) a.toggleAttribute("aria-current", a.dataset.tab === tab);
  if (which === "login") { ++asked; projectsLoaded=false; clearTimeout(timer); closeViewer(); forgetShares(); desk.lock(); offerUnlock(); }
  if (arriving) { offerSetup(); checkNews(); }
}
if (!location.hash) history.replaceState(null, "", "#/pc");
const here = () => {
  const [, kind, id] = location.hash.match(/^#\/(job|pc|desk)\/([\w-]+)(?:\/(?:review|notice))?$/) || [];
  return kind ? [kind === "pc" ? "session" : kind, id] : [{ "#/pc": "pc", "#/learn": "learn", "#/settings": "settings" }[location.hash] || "jobs"];
};

const options = (list) => list.map(([value, text]) => el("option", { value, textContent: text }));
let projectsLoaded = false;
async function loadProjects() {
  if (projectsLoaded) return;
  const names = (await api("projects")).map((p) => p.name);
  const folders = names.filter((n) => !n.startsWith("("));
  $("new-project").replaceChildren(...options([["", "自动"], ...names.map((n) => [n, n])]));
  $("choose-project").replaceChildren(...options(names.map((n) => [n, n])));
  $("learn-project").replaceChildren(...options([["", "选择电脑上的项目"], ...folders.map((n) => [n, n])]));
  $("new-agent").replaceChildren(...options([["", "自动"], ...Object.entries(AGENTS)]));
  $("choose-agent").replaceChildren(...options(Object.entries(AGENTS)));
  projectsLoaded = true;
}

let timer, asked = 0;
async function refresh() {
  clearTimeout(timer);
  const mine = ++asked;
  let finishRead;
  try {
    await loadProjects();
    if (mine !== asked || !$("login").hidden) return;
    const [view, id] = here();
    // During a cold boot, wait for the first authenticated endpoint, not the
    // much heavier project/session listing, before starting host measurements.
    if($("home").hidden&&!machine.showingLoader){
      clearTimeout(handshakeTimer);handshake.hidden=true;
      beginMonitor(view);
    }
    const wanted = { pc:"pc", desk:desk.requestPath(id), job: "jobs/" + id, jobs: "jobs?q=" + encodeURIComponent($("search").value.trim()), session: "sessions/" + id, learn: "teach" }[view];
    finishRead=machine.measure(view);
    const [main, sessions] = await Promise.all([wanted && api(wanted), !["pc","desk"].includes(view) && api("sessions")]);
    if (mine !== asked) return;
    finishRead(true);
    show(view);
    if (sessions) drawSessions(sessions);
    if (view === "pc") desk.drawIndex(main);
    if (view === "desk") desk.draw(main);
    if (view === "jobs") drawJobs(main, sessions);
    if (view === "job") drawJob(main, sessions);
    if (view === "session") drawSession(main);
    if (view === "learn") drawLessons(main);
  } catch (err) {
    if (mine !== asked) return;
    finishRead?.(false);
    if (err.status===422 && here()[0]==="desk" && location.hash.endsWith("/notice")) {
      location.hash="#/pc";
      return;
    }
    if (err.status === 404 && here()[1]) location.hash = ["session","desk"].includes(here()[0]) ? "#/pc" : "#/";
  }
  if (mine === asked && !document.hidden && $("login").hidden) timer = setTimeout(refresh, 2500);
}

async function attempt(form, button, action) {
  const error = form.querySelector(".error");
  button.disabled = true;
  error.textContent = "";
  try { await action(); } catch (err) { error.textContent = err.message; }
  button.disabled = false;
}
const onSubmit = (form, action) => form.addEventListener("submit", (event) => {
  event.preventDefault();
  attempt(form, form.querySelector("button:not([type=button])"), action);
});

const enter = () => { unlocking.used(); show(here()[0]); arrive(); }; // ask afresh at the next lock: a passkey may have been added
onSubmit($("login-form"), async () => {
  await api("login", { passcode: $("passcode").value });
  $("passcode").value = "";
  if (localStorage.getItem(PASSKEY) === "no") localStorage.removeItem(PASSKEY);
  enter();
});

/* ---- Face ID. PASSKEY remembers what this device chose: "yes" (set up), "no" (not now) or nothing yet. */

const PASSKEY = "workbench-passkey";
const unlocking = passkey.question(() => api("login/passkey/options", {}));
const adding = passkey.question(() => api("passkeys/options", {}));
const cancelled = (err) => { throw err.name === "NotAllowedError" ? new Error("已取消，可以重试。") : err; };

async function offerUnlock() {
  if (!passkey.supported) return;
  $("unlock").querySelector("button").textContent = passkey.label === "Face ID" ? "用 Face ID 登录" : "用通行密钥登录";
  const options = await unlocking.get().catch(() => undefined);
  $("unlock").hidden = !options;
  if (options === null) localStorage.removeItem(PASSKEY); // a new passcode removes saved passkeys
}
onSubmit($("unlock"), async () => {
  const credential = await passkey.answer(await unlocking.get()).catch(cancelled);
  unlocking.used();
  await api("login/passkey", { credential });
  localStorage.setItem(PASSKEY, "yes");
  enter();
});

async function offerSetup() {
  $("offer").hidden = true;
  if (localStorage.getItem(PASSKEY) || !await passkey.deviceReady()) return;
  $("offer-text").textContent = "下次用 " + passkey.label + " 解锁吗？";
  for (const b of $("offer").querySelectorAll("button")) b.hidden = false;
  $("offer").hidden = false;
  adding.get().catch(() => {});
}
async function setUpPasskey() {
  let already = false;
  const credential = await passkey.create(await adding.get()).catch((err) => {
    if (err.name !== "InvalidStateError") return cancelled(err);
    already = true; // this phone's keychain has one, for example set up in Safari before adding the Home Screen icon
  });
  adding.used();
  if (!already) await api("passkeys", { credential });
  localStorage.setItem(PASSKEY, "yes");
}
onSubmit($("offer"), async () => {
  await setUpPasskey();
  $("offer-text").textContent = "已设置，下次可以用 " + passkey.label + ".";
  for (const b of $("offer").querySelectorAll("button")) b.hidden = true;
});
$("offer-no").addEventListener("click", () => { localStorage.setItem(PASSKEY, "no"); $("offer").hidden = true; });

/* ---- notifications. NEWS remembers "no" (not now). Everything else is known to the browser. */

const NEWS = "workbench-mobile-notify";
const pushKey = passkey.question(() => api("push").then((p) => p.key));
let offerNews = false;
async function checkNews() {
  const state = await notify.state();
  offerNews = state === "off" && localStorage.getItem(NEWS) !== "no";
  if (state === "off") pushKey.get().catch(() => {});
  // the PC forgets phones after a new passcode, or when Apple says a phone is gone
  if (state === "on") api("push", { subscription: (await notify.current()).toJSON() }).catch(() => {});
}
async function turnOnNews() {
  await api("push", { subscription: await notify.turnOn(await pushKey.get()) });
  localStorage.removeItem(NEWS);
  offerNews = false;
}
onSubmit($("notify-offer"), async () => { await turnOnNews(); $("notify-offer").hidden = true; });
$("notify-no").addEventListener("click", () => { localStorage.setItem(NEWS, "no"); offerNews = false; $("notify-offer").hidden = true; });

/* ---- settings */

const NEWS_WORDS = {
  on: "通知已开启。任务完成、失败或等待选择时会提醒你。",
  off: "任务完成、失败或等待选择时接收通知。",
  blocked: "通知被禁用。请在手机设置的通知列表中允许 Workbench 发送通知。",
  home: "请在 Safari 里打开这个页面，通过分享菜单添加到主屏幕。再从主屏幕打开 Workbench，回到设置启用通知。",
  never: "当前浏览器无法接收通知。",
};
async function drawSettings() {
  const state = await notify.state(), button = $("notify-form").querySelector("button");
  $("notify-text").textContent = NEWS_WORDS[state];
  button.hidden = !["on", "off"].includes(state);
  button.textContent = state === "on" ? "关闭" : "开启";
  $("notify-test").hidden = state !== "on";
  if (state === "off") pushKey.get().catch(() => {});
  const ready = await passkey.deviceReady(), done = localStorage.getItem(PASSKEY) === "yes";
  $("passkey-title").textContent = passkey.label === "Face ID" ? "Face ID" : "通行密钥";
  $("passkey-text").textContent = !ready ? "当前设备或网址不支持。" : done ? "已开启。仍然可以使用工作台口令。" : "登录时免输工作台口令。";
  $("passkey-form").querySelector("button").hidden = !ready || done;
  if (ready && !done) adding.get().catch(() => {});
}
onSubmit($("notify-form"), async () => {
  const subscription = await notify.current();
  if (await notify.state() === "on") {
    await api("push/off", { endpoint: subscription.endpoint });
    await subscription.unsubscribe();
    localStorage.setItem(NEWS, "no");
  } else await turnOnNews();
  await drawSettings();
});
$("notify-test").addEventListener("click", () => attempt($("notify-form"), $("notify-test"), async () => {
  await api("push/test", { endpoint: (await notify.current()).endpoint });
}));
onSubmit($("passkey-form"), async () => { await setUpPasskey(); $("offer").hidden = true; await drawSettings(); });

/* ---- writing */

const locked = () => show("login");
window.addEventListener("workbench-lock", locked);
const newFiles = attacher($("new-form"), locked), replyFiles = attacher($("reply-form"), locked), continueFiles = attacher($("continue-form"), locked);

/* What was typed but not sent survives leaving the page. */
const drafts = { "new-text": () => "workbench-mobile-draft", "reply-text": () => "workbench-mobile-draft-job-" + here()[1], "continue-text": () => "workbench-mobile-draft-session-" + here()[1] };
for (const [id, name] of Object.entries(drafts)) {
  $(id).addEventListener("input", (e) => {
    tickets = {};
    e.target.value ? localStorage.setItem(name(), e.target.value) : localStorage.removeItem(name());
  });
}
const restore = (id) => { $(id).value = localStorage.getItem(drafts[id]()) || ""; };
const sent = (id) => { $(id).value = ""; localStorage.removeItem(drafts[id]()); };
restore("new-text");

onSubmit($("new-form"), async () => {
  const job = await deliver("jobs", { text: $("new-text").value, project: $("new-project").value, agent: $("new-agent").value, attachments: newFiles.ids() });
  newFiles.clear();
  sent("new-text");
  $("new-project").value = $("new-agent").value = "";
  location.hash = "#/job/" + job.id;
});
onSubmit($("continue-form"), async () => {
  const job = await deliver("sessions/" + here()[1] + "/continue", { text: $("continue-text").value, attachments: continueFiles.ids() });
  continueFiles.clear();
  sent("continue-text");
  location.hash = "#/job/" + job.id;
});
onSubmit($("learn-form"), async () => {
  const button = $("learn-form").querySelector("button");
  const project = $("learn-project");
  const selected = project.value;
  if (!selected || project.disabled) return;
  button.textContent = "正在打开…";
  project.disabled = true;
  $("learn-off").hidden = true;
  try {
    const opened = await api("teach", { project: selected });
    if (here()[0] === "learn" && project.value === selected)
      location.href = lessonUrl(opened.port, opened.path);
  } finally {
    button.textContent = "打开项目";
    project.disabled = false;
  }
});
onSubmit($("choose-form"), async () => {
  await api("jobs/" + here()[1] + "/choose", { project: $("choose-project").value, agent: $("choose-agent").value });
  refresh();
});
onSubmit($("again-form"), async () => {
  await api("jobs/" + here()[1] + "/again", { agent: $("again-agent").value });
  refresh();
});
async function reply(now) {
  await deliver("jobs/" + here()[1] + "/reply", { text: $("reply-text").value, attachments: replyFiles.ids() }, { now });
  sent("reply-text");
  replyFiles.clear();
  refresh();
}
onSubmit($("reply-form"), () => reply(false));
$("send-now").addEventListener("click", () => attempt($("reply-form"), $("send-now"), () => reply(true)));

let armed;
const disarm = () => { clearTimeout(armed); armed = null; $("stop").textContent = "停止任务"; };
$("stop").addEventListener("click", async () => {
  if (!armed) {
    $("stop").textContent = "再点一次确认停止";
    armed = setTimeout(disarm, 4000);
    return;
  }
  disarm();
  await api("jobs/" + here()[1] + "/cancel", {}).catch(() => {});
  refresh();
});
$("logout").addEventListener("click", async () => {
  const subscription = await notify.current().catch(() => null);
  if (subscription) {
    await subscription.unsubscribe().catch(() => {});
    await api("push/off", {endpoint:subscription.endpoint}).catch(() => {});
  }
  await api("logout", {}).catch(() => {});
  show("login");
});

function arrive() {
  closeViewer();
  disarm();
  forgetShares();
  delete drawn.job;
  delete drawn.session;
  round = 0;
  $("pair-head").replaceChildren();
  $("pair-changes").replaceChildren();
  $("job-body").replaceChildren();
  $("job-desk").hidden = true;
  $("session-body").replaceChildren();
  desk.enter(here()[0] === "desk" ? here()[1] : "");
  for (const id of ["choose-form", "again-form", "reply-form", "continue-form", "notify-offer", "stop", "away"]) $(id).hidden = true;
  for (const form of [$("reply-form"), $("continue-form"), $("again-form")]) form.querySelector(".error").textContent = "";
  const [view] = here();
  if (view === "job") restore("reply-text");
  if (view === "session") restore("continue-text");
  if (view === "settings") drawSettings();
  replyFiles.clear();
  continueFiles.clear();
  scrollTo(0, 0);
  if(!$("home").hidden||(projectsLoaded&&$("login").hidden))beginMonitor(view);
  refresh();
}
window.addEventListener("hashchange", arrive);
navigator.serviceWorker?.addEventListener("message", (e) => { if (/^#\//.test(e.data?.go)) location.hash = e.data.go; });
document.addEventListener("visibilitychange", () => { if (!document.hidden) $("login").hidden ? refresh() : offerUnlock(); });
arrive();
