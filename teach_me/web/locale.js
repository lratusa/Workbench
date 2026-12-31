// Only Workbench's own labels go through ui(). Never translate terminal output,
// project names, filenames, chat messages, or text the user has entered.
const preference = "workbench-language";
function savedLanguage() {
  // The standalone Learn service can use another HTTPS port on this host.
  let value;
  try { value = document.cookie.match(/(?:^|;\s*)workbench-language=(en|zh-CN)(?:;|$)/)?.[1]; } catch {}
  try { value ||= localStorage.getItem(preference); } catch {}
  return value === "zh-CN" || value === "en" ? value : null;
}
const saved = savedLanguage();
export let language = saved || "en";
export function ui(english, chinese) {
  return language === "zh-CN" ? chinese : english;
}

document.documentElement.lang = language;
