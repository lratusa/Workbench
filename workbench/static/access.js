import { ui } from "./locale.js";
import { $, el } from "./dom.js";
import { AGENTS } from "./pair.js";

const display = row => AGENTS[row.agent] || "CLI";
const suffix = row => row.key ? " · #"+row.key.slice(-6) : "";

export function showReadOnly(row, pending) {
  const box = $("desk-read-only");
  const visible = row?.type === "session" && !row.native && !row.can_send && !row.can_terminal && !pending;
  box.hidden = !visible;
  if (!visible) {
    $("desk-remote").open = false;
    $("desk-read-target").textContent = $("desk-read-info").textContent = "";
    return;
  }
  const claude = row.agent === "claude" && !row.background && !row.stale;
  $("desk-read-target").textContent = row.project+" · "+display(row)+suffix(row);
  $("desk-read-info").textContent = row.stale ? ui("This PC session is offline. You can still read its history.", "电脑会话暂时离线，当前只能查看记录。") :
    claude ? ui("This window started without phone control. Copies are disabled to avoid editing the same files twice.", "该窗口启动时未连接双控。已关闭副本，避免两个会话同时改文件。") :
    row.agent === "codex" ? ui("Workbench can’t confirm this Codex thread accepts input. Copies are disabled to prevent conflicting edits.", "无法确认这条 Codex 原线程能接收指令。为避免同时改文件，已关闭副本。") :
    ui("Phone control is unavailable for this window. Continue on the PC. Copies are disabled.", "此窗口没有连接双控。可在电脑上继续，已关闭副本。");
  $("desk-remote").hidden = !claude;
}

// Keep the selection editable so choosing another project never loses a draft.
export function launchConflict(index, project, pending) {
  const key = project?.toLowerCase();
  const target = key && !pending && index.projects.flatMap(g=>g.items)
    .find(s=>s.type==="session" && s.live_project?.toLowerCase()===key);
  const note = $("pc-conflict");
  if (!target) {
    note.hidden = true;
    note.replaceChildren();
    delete note.dataset.owner;
    return false;
  }
  const owner = project+" · "+display(target)+suffix(target);
  if (note.dataset.owner !== owner) {
    note.dataset.owner = owner;
    note.replaceChildren(el("strong",{textContent:owner}),
      el("div",{textContent:ui("A session is already open on the PC. Close it first to avoid conflicting edits.", "电脑上已有会话。请先关闭原会话，避免多个 CLI 同时修改这个项目。")}),
      ...(target.key ? [el("a",{className:"desk-link",href:"#/desk/"+target.key,textContent:ui("View existing session ›", "查看已有会话 ›")})] : []));
  }
  note.hidden = false;
  return true;
}
