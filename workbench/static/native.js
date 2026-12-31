import { ui } from "./locale.js";
import { $ } from "./dom.js";

export const channel = s => s.input_state === "version" ? ui("Version unverified", "版本待验证") : ui("Native CLI", "原生双控");
const messages = {
  get wait() { return ui("Finish signing in or confirming on your PC. Wait for the prompt.", "请在电脑完成登录或确认，等命令行输入框就绪。"); },
  get busy() { return ui("The PC is busy or waiting for approval. Approve requests on the PC.", "电脑正在执行或等待审批。审批请在电脑处理。"); },
  get occupied() { return ui("The PC is typing or refreshing. Your draft is safe.", "电脑正在输入或刷新。手机草稿会保留。"); },
  get draft() { return ui("There’s a draft on the PC. Send or clear it there first.", "电脑已有草稿，请先在电脑提交或清空。"); },
  get unavailable() { return ui("Reconnecting to this window. Your draft is still on the phone.", "正在重连这个窗口，草稿留在手机上。"); },
  get closed() { return ui("This window closed. Return to the project list.", "窗口已关闭，请返回项目列表。"); },
  get check() { return ui("Checking PC window…", "正在确认电脑窗口…"); }
};
export function inputHint(s, text) {
  if (!s?.native) return "";
  const prefix = s.cli_version ? "CLI "+s.cli_version+" · " : "";
  if (s.input_state === "version")
    return prefix+ui("Read-only on this unverified version. You can still use the PC. Run wb doctor to check.", "此版本尚未验证，暂时只读。电脑可照常使用，运行 wb doctor 查看。");
  if (!s.can_send) return prefix+(messages[s.input_state] || messages.wait);
  return inputIssue(s,text) || prefix+ui("Original window · up to about ", "发送到电脑原窗口 · 单行最多约 ")+Math.floor(s.capacity/2)+ui(" full-width characters on one line", " 个汉字");
}

export function inputIssue(s,text) {
  if (!s.native) return "";
  const content=text.trim();
  if (/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}]/u.test(content))
    return ui("Use a single line to avoid submitting by accident.", "请合并为一行，避免在终端中误提交。");
  if (Array.from(content).length>600) return ui("The original window accepts up to 600 characters. Shorten the message.", "原窗口只能接收 600 个字符，请缩短消息。");
  if (/^[/!@#?\\:>\x60\-+&$<|]/u.test(content) ||
      /^(y|n|yes|no|ok|[1-4]|确认|同意|批准|允许|拒绝)$/iu.test(content))
    return ui("Only regular messages can be sent here. Handle approvals and commands on the PC.", "手机仅发送普通消息。审批和快捷命令请在电脑处理。");
  const width=Array.from(content).reduce((n,c)=>n+(c.codePointAt(0)>127?2:1),0);
  if (width>s.capacity) return ui("Over by ", "已超出 ")+(width-s.capacity)+ui(" columns. Shorten the message or widen the PC window.", " 格。请缩短消息或加宽电脑窗口。");
  return "";
}

export function syncNative(s, busy) {
  const text=$("desk-text");
  const send=$("desk-send");
  const form=$("desk-form");
  form.toggleAttribute("data-native",!!s?.native);
  text.placeholder=s?.native?ui("Message the original window…", "给原窗口发消息…"):ui("Enter instructions…", "输入指令…");
  if (!s?.native || form.hidden) {
    text.removeAttribute("aria-invalid");
    delete $("desk-notice").dataset.level;
    return;
  }
  const invalid = s.can_send && !!inputIssue(s,text.value);
  text.readOnly=s.input_state==="version";
  const ok=s.can_send && !invalid;
  send.disabled=busy || !ok;
  send.textContent=s.input_state==="version"?ui("Read-only", "只读"):s.can_send?ui("Send to PC", "发原窗口"):ui("Waiting", "等待中");
  $("desk-notice").textContent=inputHint(s,text.value);
  $("desk-notice").dataset.level=s.can_send && !invalid ? "ready" : "hold";
  text.setAttribute("aria-invalid",String(invalid));
}
