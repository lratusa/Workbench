import { ui, onLanguageChange } from "./locale.js";
import { agentWords, feedback, refreshIssue, showIssue, conflictReason } from "./feedback.js";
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
  get routing() { return [ui("Choosing project", "选择项目中"), "work"]; }, get needs_choice() { return [ui("Needs you", "等你处理"), "need"]; }, get queued() { return [ui("Queued", "排队中"), ""]; },
  get running() { return [ui("Running", "运行中"), "work"]; }, get done() { return [ui("Done", "已完成"), "good"]; }, get failed() { return [ui("Failed", "失败"), "bad"]; }, get cancelled() { return [ui("Stopped", "已停止"), ""]; },
};
const PC_STATES = {
  get working() { return [ui("Running", "运行中"), "work"]; }, get "needs you"() { return [ui("Needs you", "等你处理"), "need"]; }, get idle() { return [ui("Idle", "空闲"), ""]; }, get open() { return [ui("Open", "已打开"), ""]; },
  get "gone quiet"() { return [ui("No recent updates", "暂无更新"), "need"]; },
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
    throw new Error(ui("Can’t reach the PC. Try again in a moment.", "连接不上电脑，请稍后再试。"));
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
  if (!res.ok) {
    const status = res.status;
    const detail = typeof data?.detail === "string" && data.detail.trim() ? data.detail : undefined;
    const render = () => ui("Request failed (" + status + ").", "请求失败（" + status + "）。");
    throw Object.assign(new Error(detail ? feedback(detail) : render()), { status, detail, render });
  }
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
  if (j.state === "routing" && j.copy_of) return stateTag([ui("Copying session", "正在复制会话"), tone]);
  return stateTag([j.state === "running" && started ? label + " · " + span(Date.now() / 1000 - started) : label, tone]);
}
const attachedNames = (list) => !list?.length ? "" :
  el("p", { className: "meta attached", textContent: ui("Attachments · ", "附件 · ") + list.map((a) => a.name + " (" + size(a.size) + ")").join(", ") });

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
  $("show-away").textContent = showAway ? ui("Hide archived tasks", "隐藏已归档任务") : ui("Show archived tasks (", "显示 ") + away + ui(")", " 条归档");
  $("no-jobs").hidden = visible.length > 0;
  $("no-jobs").textContent = query ? ui("No matches for “", "没有找到“") + query + ui("”.", "”。") : ui("No tasks yet. Your results and files will appear here.", "还没有任务。结果和文件会出现在这里。");
  $("job-list").replaceChildren(...visible.map((j) => el("li", { className: j.unread ? "unread" : "" }, el("a", { className: "row", href: "#/job/" + j.id },
    el("span", { className: "top" }, j.lead ? stateTag(stage(j, sessions)) : jobState(j, j.started), el("span", { className: "when", textContent: ago(j.updated) })),
    el("strong", { textContent: j.title }, j.unread && el("span", { className: "unseen", textContent: ui(" (new)", "（新）") })),
    el("span", { className: "now", textContent: [j.project, j.lead ? AGENTS[j.lead.agent] + ui(" directs ", " 指挥 ") + AGENTS[j.agent] : AGENTS[j.agent], j.lead && ui("Turn ", "轮次 ") + j.rounds, j.away && ui("Archived", "已归档")].filter(Boolean).join(" · ") }),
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
    el("a", { className:"desk-link", href:"#/desk/"+s.agent+"-"+s.id, textContent:ui("Open original PC session ›", "查看电脑原会话 ›") }),
    el("p", { className: "meta" }, stateTag(PC_STATES[s.status] || [s.status, ""]), " · " + [AGENTS[s.agent], ago(s.updated)].filter(Boolean).join(" · ")),
    el("p", { className: "meta", textContent: s.path + (s.started ? ui(" · opened ", " · 打开于 ") + ago(s.started) : "") }),
    ...s.recent.map((m) => m.who === "user" ? el("div", { className: "asked", textContent: m.text }) : markdown(m.text)),
    s.recent.length ? "" : el("p", { className: "hint", textContent: ui("No recent messages.", "暂无近期消息。") }));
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
  const words = agentWords(t.answer || (t.outcome !== "done" && t.said) || "");
  if (!words) return "";
  const copy = el("button", { type: "button", className: "act", textContent: ui("Copy", "复制") });
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(plain(words)); copy.textContent = ui("Copied", "已复制"); } catch { copy.textContent = ui("Copy failed", "未能复制"); }
    setTimeout(() => { copy.textContent = ui("Copy", "复制"); }, 2000);
  });
  const send = navigator.share && el("button", { type: "button", className: "act", textContent: ui("Share", "分享"), ariaLabel: ui("Share answer", "分享回答"),
    onclick: () => navigator.share({ text: plain(words) }).catch(() => {}) });
  return el("div", {}, !t.answer && el("p", { className: "meta", textContent: ui("Last message", "最后一条消息") }), markdown(words),
    el("p", { className: "acts" }, copy, send));
}

function turn(j, t, i, fold) {
  const last = i === j.turns.length - 1, live = last && j.state === "running";
  const parts = [el("div", { className: "asked", textContent: t.text }), attachedNames(t.attachments)];
  if (t.picture_names?.length) parts.push(el("p", { className: "meta attached", textContent: ui("Image · ", "图片 · ") + t.picture_names.join(ui(", ", "、")) }));
  for (const removed of t.withdrawn_parts || []) {
    parts.push(el("div", { className: "asked", textContent: removed.text }),
      el("p", { className: "meta", textContent: ui("Withdrawn. This won’t be sent. ", "已撤回，不会发送。") + removed.names.join(ui(", ", "、")) }));
  }
  if (t.withdrawn) return [...parts, el("p", { className: "meta", textContent: ui("Withdrawn. This won’t be sent.", "已撤回，不会发送。") })];
  if (live && t.asked) parts.push(el("p", { className: "notice" }, el("a", { href: "#/desk/job-" + j.id, textContent: ui("This task is waiting for your decision. Open it ›", "这条任务在等你确认，点这里查看 ›") })));
  if (live) parts.push(t.said ? markdown(t.said) : "", el("p", { className: "meta live", textContent: t.activity.at(-1) || ui("Starting…", "启动中…") }));
  else parts.push(answer(j, t, i));
  if (t.outcome === "redirected") parts.push(el("p", { className: "meta", textContent: ui("Interrupted by your next message.", "被后续消息中断。") }));
  if (t.outcome === "cancelled" || (!last && !t.outcome && !t.answer)) parts.push(el("p", { className: "meta", textContent: ui("This task stopped early.", "任务中途停止。") }));
  if (t.outcome === "failed" && !last) parts.push(el("p", { className: "meta", textContent: t.started == null ? ui("This attempt didn’t start.", "这次没有启动。") : ui("This attempt failed.", "本次执行失败。") }));
  if (t.denied) parts.push(el("p", { className: "notice", textContent: t.denied + (t.denied === 1 ? ui(" action", " 个操作") : ui(" actions", " 个操作")) + ui(" didn’t pass the tool’s safety checks.", "未通过工具的安全检查。") }));
  if (t.activity.length) parts.push(fold("a" + i, (t.activity.length === 40 ? ui("Latest 40 steps", "最近 40 条记录") : ui("Steps (", "执行记录 (") + t.activity.length + ")"), el("ol", {}, ...t.activity.map((a) => el("li", { textContent: a })))));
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
      canShare && files.length > 1 && total <= LIMIT && shareButton("all " + list.map((f) => f.key).join("|"), list, say, ui("Share all · ", "全部分享 · ") + files.length)),
      el("ul", { className: "files" }, ...files.map((f, i) => {
        const thumb = f.view === "image" && el("img", { src: list[i].preview + "?thumb=1&v=" + f.time, alt: "", loading: "lazy" });
        const label = [el("span", { className: "name" }, f.name, el("small", { textContent: size(f.size) }))];
        return el("li", {}, f.view ? el("button", { type: "button", className: "open", onclick: () => view(list[i]) }, thumb, ...label) : label[0],
          saveAction(list[i]),
          !useFileSheet && canShare && list[i].size <= LIMIT && shareButton(list[i].key, [list[i]], say));
      })));
  };
  return [group(older.length ? ui("New files", "新文件") : ui("Files", "文件"), latest), group(latest.length ? ui("Earlier files", "之前的文件") : ui("Files", "文件"), older), el("p", { className: "error files-error", role: "alert" })];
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
    el("p", { className: "acts" }, el("span", { className: "meta", textContent: busy ? ui("Will send when the current step finishes.", "当前步骤结束后发送。") : ui("Not sent yet.", "尚未发送。") }),
      act(ui("Withdraw", "撤回"), async () => {
        const { text, attachments } = await api("jobs/" + j.id + "/withdraw", { id: w.id });
        replyFiles.restore(attachments);
        $("reply-text").value = [$("reply-text").value, text].filter(Boolean).join("\n\n");
        $("reply-text").dispatchEvent(new Event("input"));
      })))), busy ? "" : act(ui("Send now", "立即发送"), () => api("jobs/" + j.id + "/send", {})), problem);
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
    const which = bad.count > 1
      ? ui("Follow-up " + (bad.part + 1) + " of " + bad.count, "这 " + bad.count + " 条追加中的第 " + (bad.part + 1) + " 条")
      : ui("This follow-up", "这条追加");
    const issue = el("p", { className: "notice bad", role: "alert",
      textContent: which + ui(" was not sent. The attachment “", "没有发出。上次检查时，附件「") + bad.name + ui("” had changed or couldn’t be read at the last check.", "」已变化或无法读取。") });
    const undo = el("button", { type: "button", className: "withdraw-invalid", textContent: ui("Withdraw this follow-up", "撤回这条追加") });
    undo.onclick = async () => {
      if (here()[1] !== j.id || !confirm(ui(
        "Withdraw this follow-up and its attachments (" + filenames.length + ")? Files will stay on the PC. Other messages won’t be sent automatically.",
        "撤回" + which + "的文字和 " + filenames.length + " 个附件？文件会保留，其他消息不会自动发送。"))) return;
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
      conflict && el("p", { className: "notice bad", textContent: feedback(j.error) + ui(" Attachments haven’t been checked again.", "本次未重新检查附件。") }),
      issue,
      el("div", { className: "asked", textContent: bad.text ?? original.text }),
      el("p", { className: "meta attached", textContent: ui("Attachments · ", "这条消息的附件 · ") + filenames.join(ui(", ", "、")) }),
      el("p", { textContent: ui("Restore the original file and retry, or withdraw this follow-up and write it again.", "可以恢复原文件后重试，或撤回这条追加再重新填写。") }), undo);
  }
  // Only attempts that never started are carried into the next prompt.
  let kept = 0;
  for (let i = j.turns.length - 1; i >= 0 && j.turns[i].started == null; --i) {
    if (j.turns[i].reply && !j.turns[i].retry && !j.turns[i].withdrawn) kept += j.turns[i].pending_count || 1;
  }
  const error = el("p", { className: "notice bad", textContent: feedback(j.error) });
  const recover = j.turns.at(-1)?.recover_text;
  if (j.state === "failed" && recover) {
    const copy = el("button", { type: "button", textContent: ui("Copy request text", "复制本次请求的文字") });
    copy.onclick = async () => {
      try { await navigator.clipboard.writeText(recover); copy.textContent = ui("Copied. Nothing sent.", "已复制，尚未发送"); }
      catch { copy.textContent = ui("Expand the text below, then press and hold to copy.", "请展开下方文字，长按选择并复制"); }
    };
    return el("section", {}, error, copy, fold("recover-text", ui("View request text", "查看可复制的文字"), el("div", { className: "asked", textContent: recover })));
  }
  if (!kept || j.state !== "failed" || !j.error.startsWith("项目保护 · ")) return error;
  const retry = $("again-form");
  const label = retry?.querySelector("button")?.textContent;
  if (!label) return error;
  const reason = conflictReason(j.error.slice("项目保护 · ".length).split("。")[0]);
  return el("section", {},
    el("p", { className: "notice", textContent: ui("At the last check, ", "上次检查时，") + reason + ui(". ", "。") }),
    el("p", { textContent: ui("Saved follow-ups · ", "已保留 ") + kept + ui(". No need to resend.", " 条追加记录，无需重发。") }),
    el("p", { textContent: ui("Check the PC session first. Choose ", "请先核对电脑上的会话。选 ") + (AGENTS[j.agent] || ui("the original tool", "原工具")) + ui(" and tap “", "，点「") + label + ui("”. ", "」。") +
      (j.session_id ? ui("Once the project is available, the messages will go to the original session together. Changing tools starts a separate session. You may need to reattach images.", "项目检查通过后会在原会话里一起发送。换工具会另开会话，图片可能需要重新选择。") :
        ui("There’s no session to resume yet. Workbench will start one with your saved text when the project is available.", "还没有可接续的会话。通过项目检查后会重新启动，并带上保留的文字。")) }),
    fold("last-block", ui("View previous warning", "查看上次的拦截提示"), error),
    el("button", { type: "button", textContent: ui("See retry options ↓", "查看重试选项 ↓"),
      onclick: () => retry.scrollIntoView({ block: "center" }) }));
}

function drawJob(j, sessions) {
  $("job-desk").hidden = false;
  $("job-desk").href = "#/desk/job-" + j.id;
  $("job").classList.toggle("pair", !!j.lead);
  $("pair-head").hidden = $("pair-changes").hidden = !j.lead;
  $("reply-form").querySelector("label").textContent = j.lead ? ui("Send to ", "发给 ") + AGENTS[j.agent] : ui("Follow up", "补充要求");
  $("reply-text").placeholder = j.lead ? AGENTS[j.lead.agent] + ui(" will also see this. Your instructions take priority.", " 也会看到。你的要求优先。") : ui("Continue this task…", "继续这条任务…");
  const busy = BUSY.includes(j.state), choosing = j.state === "needs_choice", stuck = j.state === "failed" || j.state === "cancelled";
  $("choose-form").hidden = !choosing;
  $("again-form").hidden = !stuck || !!j.turns.at(-1)?.no_retry;
  $("reply-form").hidden = choosing;
  $("reply-form").querySelector(".primary").textContent = busy ? ui("Queue for next turn", "本轮结束后发送") : ui("Send", "发送");
  $("send-now").hidden = j.state !== "running";
  $("stop").hidden = !busy && !choosing;
  $("away").hidden = busy || choosing;
  $("away").textContent = j.away ? ui("Unarchive", "取消归档") : ui("Archive", "归档");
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
    $("again-agent").replaceChildren(...options([...(j.agent ? [] : [["", ui("Auto", "自动")]]), ...Object.entries(AGENTS)]));
    $("again-agent").value = j.agent || "";
  }
  if (j.lead) return drawPair(j, sessions);
  const fold = keepOpen($("job-body")), earlier = j.turns.slice(0, -1);
  const parts = [
    el("h1", { textContent: j.title.split(/[。！？\n]/u)[0] || j.title }),
    el("p", { className: "meta" }, jobState(j, j.turns.at(-1)?.started), " · " + [j.project, AGENTS[j.agent], ago(j.updated)].filter(Boolean).join(" · ")),
  ];
  if (j.source) parts.push(el("p", { className: "meta", textContent: ui("Continue in a copy of “", "接着“") + j.source + ui("”.", "”的副本继续。") }));
  if (!j.turns.length) parts.push(el("div", { className: "asked", textContent: j.text }), attachedNames(j.attachments));
  if (earlier.length) parts.push(fold("earlier", ui("Earlier messages (", "先前的记录 (") + earlier.length + ")", el("div", { className: "earlier" }, ...earlier.flatMap((t, i) => turn(j, t, i, fold)).filter(Boolean))));
  if (j.turns.length) parts.push(...turn(j, j.turns.at(-1), j.turns.length - 1, fold));
  if (choosing) parts.push(el("p", { className: "notice", textContent: feedback(j.error) || ui("Choose a project.", "请选择项目。") + j.reason }));
  else if (j.error) parts.push(launchNotice(j, fold));
  if (j.files.length) parts.push(...fileList(j));
  parts.push(waitingList(j, busy));
  if (j.prompt !== j.text) parts.push(fold("p", ui("Send to ", "发给 ") + (AGENTS[j.agent] || ui("Tool", "工具")), el("pre", { textContent: j.prompt })));
  $("job-body").replaceChildren(...parts.filter(Boolean));
  forgetDetachedShares();
}

/* ---- moving around */

const VIEWS = ["jobs", "pc", "desk", "session", "learn", "settings", "job"];
const beginMonitor=view=>machine.begin(view,()=>{for(const id of VIEWS)$(id).hidden=true;});
const handshake=el("p",{className:"page meta",role:"status",textContent:ui("Connecting to Workbench and checking sign-in…", "正在连接工作台并核对登录…"),hidden:true});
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
  if (which === "login") { attachmentOwner = ""; newFiles.clear(); replyFiles.clear(); continueFiles.clear(); ++asked; projectsLoaded=false; clearTimeout(timer); closeViewer(); forgetShares(); desk.lock(); offerUnlock(); }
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
  $("new-project").replaceChildren(...options([["", ui("Auto", "自动")], ...names.map((n) => [n, n])]));
  $("choose-project").replaceChildren(...options(names.map((n) => [n, n])));
  $("learn-project").replaceChildren(...options([["", ui("Choose a project on your PC", "选择电脑上的项目")], ...folders.map((n) => [n, n])]));
  $("new-agent").replaceChildren(...options([["", ui("Auto", "自动")], ...Object.entries(AGENTS)]));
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
  const composer = composers.get(form);
  const key = composer?.name();
  if (button.disabled || pendingSends.has(key)) return;
  const origin = here().join("/");
  const error = form.querySelector(":scope > .error");
  if (composer) {
    pendingSends.add(key);
    composer.files.setSending(true);
  } else button.disabled = true;
  error.textContent = "";
  try {
    await action();
  } catch (err) {
    // A shared form may now be showing an entirely different recipient.
    if (origin === here().join("/") || !form.closest("#job, #session"))
      showIssue(error, err.detail ?? err.render ?? err.message);
  } finally {
    if (composer) {
      pendingSends.delete(key);
      updateSending();
    } else button.disabled = false;
  }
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
const cancelled = (err) => { throw err.name === "NotAllowedError" ? new Error(ui("Canceled. You can try again.", "已取消，可以重试。")) : err; };

async function offerUnlock() {
  if (!passkey.supported) return;
  showUnlockLabel();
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
  showOfferLabel(false);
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
  showOfferLabel(true);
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
  get on() { return ui("Notifications are on. You’ll hear when a task finishes, fails, or needs your input.", "通知已开启。任务完成、失败或等待选择时会提醒你。"); },
  get off() { return ui("Get notified when a task finishes, fails, or needs your input.", "任务完成、失败或等待选择时接收通知。"); },
  get blocked() { return ui("Notifications are blocked. Allow notifications for Workbench in your phone settings.", "通知被禁用。请在手机设置的通知列表中允许 Workbench 发送通知。"); },
  get home() { return ui("Open this page in Safari. Tap Share, then Add to Home Screen. Open Workbench from the Home Screen and turn on notifications here.", "请在 Safari 里打开这个页面，通过分享菜单添加到主屏幕。再从主屏幕打开 Workbench，回到设置启用通知。"); },
  get never() { return ui("This browser doesn’t support notifications.", "当前浏览器无法接收通知。"); },
};
async function drawSettings(warmUp = true) {
  const state = await notify.state(), button = $("notify-form").querySelector("button");
  $("notify-text").textContent = NEWS_WORDS[state];
  button.hidden = !["on", "off"].includes(state);
  button.textContent = state === "on" ? ui("Turn off", "关闭") : ui("Turn on", "开启");
  $("notify-test").hidden = state !== "on";
  if (warmUp && state === "off") pushKey.get().catch(() => {});
  const ready = await passkey.deviceReady(), done = localStorage.getItem(PASSKEY) === "yes";
  $("passkey-title").textContent = passkey.label() === "Face ID" ? "Face ID" : ui("Passkey", "通行密钥");
  $("passkey-text").textContent = !ready ? ui("Unavailable on this device or site.", "当前设备或网址不支持。") : done ? ui("Enabled. You can still use your Workbench passcode.", "已开启。仍然可以使用工作台口令。") : ui("Sign in without typing your Workbench passcode.", "登录时免输工作台口令。");
  $("passkey-form").querySelector("button").hidden = !ready || done;
  if (warmUp && ready && !done) adding.get().catch(() => {});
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
const composers = new Map([
  [$("new-form"), { name: drafts["new-text"], files: newFiles }],
  [$("reply-form"), { name: drafts["reply-text"], files: replyFiles }],
  [$("continue-form"), { name: drafts["continue-text"], files: continueFiles }],
]);
const pendingSends = new Set();
function updateSending() {
  for (const { name, files } of composers.values()) files.setSending(pendingSends.has(name()));
}

// Capture the recipient, text and exact set of uploads before the request.
// Only acknowledge those items, even if the user has since started typing.
function captureDraft(id, files) {
  const field = $(id), key = drafts[id](), text = field.value;
  const owner = here().join("/"), upload = files.snapshot();
  return {
    message: { text, attachments: upload.ids },
    sent() {
      if (localStorage.getItem(key) === text) localStorage.removeItem(key);
      upload.sent();
      if (id !== "new-text" && owner !== attachmentOwner) return false;
      if (field.value === text) field.value = "";
      return owner === here().join("/") && !field.value && !files.any && $("login").hidden;
    },
  };
}
restore("new-text");

onSubmit($("new-form"), async () => {
  const draft = captureDraft("new-text", newFiles);
  const project = $("new-project").value, agent = $("new-agent").value;
  const job = await deliver("jobs", { ...draft.message, project, agent });
  if (draft.sent() && project === $("new-project").value && agent === $("new-agent").value) {
    $("new-project").value = $("new-agent").value = "";
    location.hash = "#/job/" + job.id;
  }
});
onSubmit($("continue-form"), async () => {
  const draft = captureDraft("continue-text", continueFiles);
  const job = await deliver("sessions/" + here()[1] + "/continue", draft.message);
  if (draft.sent()) location.hash = "#/job/" + job.id;
});
onSubmit($("learn-form"), async () => {
  const button = $("learn-form").querySelector("button");
  const project = $("learn-project");
  const selected = project.value;
  if (!selected || project.disabled) return;
  button.textContent = ui("Opening…", "正在打开…");
  project.disabled = true;
  $("learn-off").hidden = true;
  try {
    const opened = await api("teach", { project: selected });
    if (here()[0] === "learn" && project.value === selected)
      location.href = lessonUrl(opened.port, opened.path);
  } finally {
    button.textContent = ui("Open project", "打开项目");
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
  const draft = captureDraft("reply-text", replyFiles);
  await deliver("jobs/" + here()[1] + "/reply", draft.message, { now });
  draft.sent();
  refresh();
}
onSubmit($("reply-form"), () => reply(false));
$("send-now").addEventListener("click", () => attempt($("reply-form"), $("send-now"), () => reply(true)));

let armed;
const disarm = () => { clearTimeout(armed); armed = null; $("stop").textContent = ui("Stop task", "停止任务"); };
$("stop").addEventListener("click", async () => {
  if (!armed) {
    $("stop").textContent = ui("Tap again to stop", "再点一次确认停止");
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

let attachmentOwner = "";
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
  for (const form of [$("reply-form"), $("continue-form"), $("again-form")]) form.querySelector(":scope > .error").textContent = "";
  const [view] = here();
  if (view === "job") restore("reply-text");
  if (view === "session") restore("continue-text");
  if (view === "settings") drawSettings();
  // Returning from Settings to this task keeps its uploads. A different
  // recipient must never inherit them, even if the two ids happen to match.
  if (view === "job" || view === "session") {
    const owner = view + "/" + here()[1];
    if (owner !== attachmentOwner) { replyFiles.clear(); continueFiles.clear(); }
    attachmentOwner = owner;
    updateSending();
  }
  scrollTo(0, 0);
  if(!$("home").hidden||(projectsLoaded&&$("login").hidden))beginMonitor(view);
  refresh();
}
window.addEventListener("hashchange", arrive);
navigator.serviceWorker?.addEventListener("message", (e) => { if (/^#\//.test(e.data?.go)) location.hash = e.data.go; });
document.addEventListener("visibilitychange", () => { if (!document.hidden) $("login").hidden ? refresh() : offerUnlock(); });
arrive();

function showUnlockLabel() {
  $("unlock").querySelector("button").textContent = passkey.label() === "Face ID" ? ui("Sign in with Face ID", "用 Face ID 登录") : ui("Sign in with a passkey", "用通行密钥登录");
}
function showOfferLabel(done) {
  $("offer-text").textContent = done ? ui("Set up. Next time, sign in with ", "已设置，下次可以用 ") + passkey.label() + ui(".", "。") : ui("Use ", "下次用 ") + passkey.label() + ui(" to sign in next time?", " 解锁吗？");
}

// Keep the open page, drafts, attachments and in-flight requests intact.
onLanguageChange(() => {
  for (const key of Object.keys(drawn)) delete drawn[key];
  for (const id of ["new-project", "new-agent", "learn-project", "again-agent"]) {
    const option = $(id)?.querySelector('option[value=""]');
    if (option) option.textContent = id === "learn-project" ? ui("Choose a project on your PC", "选择电脑上的项目") : ui("Auto", "自动");
  }
  for (const box of document.querySelectorAll("form .error")) {
    refreshIssue(box);
  }
  showUnlockLabel();
  if (!$("offer").hidden) showOfferLabel($("offer-no").hidden);
  $("learn-form").querySelector("button").textContent = $("learn-project").disabled
    ? ui("Opening…", "正在打开…") : ui("Open project", "打开项目");
  if (!$("settings").hidden) drawSettings(false);
});
