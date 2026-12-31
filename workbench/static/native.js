import { $ } from "./dom.js";

export const channel = s => s.input_state === "version" ? "版本待验证" : "原生双控";
const messages = {
  wait:"请在电脑完成登录或确认，等命令行输入框就绪。",
  busy:"电脑正在执行或等待审批。审批请在电脑处理。",
  occupied:"电脑正在输入或刷新。手机草稿会保留。",
  draft:"电脑已有草稿，请先在电脑提交或清空。",
  unavailable:"正在重连这个窗口，草稿留在手机上。",
  closed:"窗口已关闭，请返回项目列表。",
  check:"正在确认电脑窗口…"
};
export function inputHint(s, text) {
  if (!s?.native) return "";
  const prefix = s.cli_version ? "CLI "+s.cli_version+" · " : "";
  if (s.input_state === "version")
    return prefix+"此版本尚未验证，暂时只读。电脑可照常使用，运行 wb doctor 查看。";
  if (!s.can_send) return prefix+(messages[s.input_state] || messages.wait);
  return inputIssue(s,text) || prefix+"发送到电脑原窗口 · 单行最多约 "+Math.floor(s.capacity/2)+" 个汉字";
}

export function inputIssue(s,text) {
  if (!s.native) return "";
  const content=text.trim();
  if (/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Cs}]/u.test(content))
    return "请合并为一行，避免在终端中误提交。";
  if (Array.from(content).length>600) return "原窗口只能接收 600 个字符，请缩短消息。";
  if (/^[/!@#?\\:>\x60\-+&$<|]/u.test(content) ||
      /^(y|n|yes|no|ok|[1-4]|确认|同意|批准|允许|拒绝)$/iu.test(content))
    return "手机仅发送普通消息。审批和快捷命令请在电脑处理。";
  const width=Array.from(content).reduce((n,c)=>n+(c.codePointAt(0)>127?2:1),0);
  if (width>s.capacity) return "已超出 "+(width-s.capacity)+" 格。请缩短消息或加宽电脑窗口。";
  return "";
}

export function syncNative(s, busy) {
  const text=$("desk-text");
  const send=$("desk-send");
  const form=$("desk-form");
  form.toggleAttribute("data-native",!!s?.native);
  text.placeholder=s?.native?"给原窗口发消息…":"输入指令…";
  if (!s?.native || form.hidden) {
    text.removeAttribute("aria-invalid");
    delete $("desk-notice").dataset.level;
    return;
  }
  const invalid = s.can_send && !!inputIssue(s,text.value);
  text.readOnly=s.input_state==="version";
  const ok=s.can_send && !invalid;
  send.disabled=busy || !ok;
  send.textContent=s.input_state==="version"?"只读":s.can_send?"发原窗口":"等待中";
  $("desk-notice").textContent=inputHint(s,text.value);
  $("desk-notice").dataset.level=s.can_send && !invalid ? "ready" : "hold";
  text.setAttribute("aria-invalid",String(invalid));
}
