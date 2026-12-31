export const $ = (id) => document.getElementById(id);
export const el = (tag, props = {}, ...kids) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids.filter((k) => k !== null && k !== undefined && k !== "" && k !== false));
  return node;
};
export function span(seconds) {
  const m = Math.max(0, Math.floor(seconds / 60));
  return m < 60 ? m + " 分钟" : m < 48 * 60 ? Math.floor(m / 60) + " 小时" + (m < 600 && m % 60 ? " " + m % 60 + " 分钟" : "") : Math.round(m / 1440) + " 天";
}
export function ago(seconds) {
  if (!seconds) return "";
  const passed = Date.now() / 1000 - seconds;
  return passed < 60 ? "刚刚" : span(passed) + "前";
}
export const size = (n) => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(0) + " KB" : (n / 1048576).toFixed(1) + " MB";
