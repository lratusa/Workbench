import { ui } from "./locale.js";
/* Agents answer in Markdown. `parse` turns it into plain data; `markdown` turns that into elements.
   Everything is added as text, never as HTML, and only http(s) links become links. */

// Match a run of backticks only at its beginning. URLs may contain paired
// parentheses, while a closing parenthesis in prose still ends the link.
const INLINE = /(?<!`)(`+)(?!`)([\s\S]*?[^`])\1(?!`)|\*\*(?=\S)([\s\S]*?\S)\*\*|~~(?=\S)([^\n]*?\S)~~|(?<![\w*])\*(?=[^\s*])([^\n*]*[^\s*])\*(?![\w*])|\[([^\[\]\n]+)\]\(<?((?:[^\s()<>]|\([^\s()<>]*\))+)>?\)|(https?:\/\/(?:[^\s<>"'`|()\[\]，。；：！？、）】》」』“”]|\([^\s()<>]*\))+)/;

function inline(text, depth = 0) {
  if (depth > 16) return [text];
  const out = [];
  while (text) {
    const m = text.match(INLINE);
    if (!m) { out.push(text); break; }
    if (m.index) out.push(text.slice(0, m.index));
    let used = m[0].length;
    if (m[2] !== undefined) out.push(["code", m[2]]);
    else if (m[3] !== undefined) out.push(["strong", ...inline(m[3], depth+1)]);
    else if (m[4] !== undefined) out.push(["s", ...inline(m[4], depth+1)]);
    else if (m[5] !== undefined) out.push(["em", ...inline(m[5], depth+1)]);
    else if (m[6] !== undefined) out.push(/^https?:\/\//i.test(m[7]) ? ["a", m[7], ...inline(m[6], depth+1)] : ["span", ...inline(m[6], depth+1), " (", ["code", m[7]], ")"]);
    else {
      const url = m[8].replace(/[.,;:!?]+$/, "");
      used = url.length;
      out.push(["a", url, url]);
    }
    text = text.slice(m.index + used);
  }
  return out;
}

const LIST = /^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/;
// A pipe inside a code span or escaped by a backslash belongs to that cell.
function fields(line) {
  const text = line.trim(), out = [];
  let start = text.startsWith("|") ? 1 : 0;
  for (let i = start; i < text.length; i++) {
    if (text[i] === "\\") { i++; continue; }
    if (text[i] === "`") {
      const from = i;
      while (text[i+1] === "`") i++;
      const delimiter = text.slice(from, i+1), close = text.indexOf(delimiter, i+1);
      if (close >= 0) i = close + delimiter.length - 1;
    } else if (text[i] === "|") {
      out.push(text.slice(start,i).trim());
      start = i + 1;
    }
  }
  if (start < text.length) out.push(text.slice(start).trim());
  return out;
}
const cells = line => fields(line).map(c => inline(c.replace(/\\\|/g, "|")));
function tableStart(line, divider) {
  if (!line.includes("|") || !divider?.includes("|") || !divider.includes("-")) return false;
  const rules = fields(divider);
  return rules.length > 0 && rules.length === fields(line).length && rules.every(c => /^:?-+:?$/.test(c));
}
const indent = (line) => line.match(/^\s*/)[0].replace(/\t/g, "    ").length;

function list(lines, depth, display) {
  const first = lines[0].match(LIST), ordered = /\d/.test(first[2]), base = indent(lines[0]);
  const items = [];
  for (const line of lines) {
    const m = line.match(LIST);
    if (m && indent(line) <= base + 1) items.push({ text: m[3], inner: [] });
    else items.at(-1).inner.push(line);
  }
  return [ordered ? "ol" : "ul", { start: ordered ? parseInt(first[2]) : 1 }, ...items.map(({ text, inner }) => {
    const box = text.match(/^\[([ xX])\] (.*)$/);
    const head = box ? [box[1] === " " ? "☐ " : "☑ ", ...inline(box[2])] : inline(text);
    const width = Math.min(...inner.filter((l) => l.trim()).map(indent));
    return ["li", ...head, ...(inner.some((l) => l.trim()) ? parse(inner.map((l) => l.slice(Math.min(width, indent(l)))).join("\n"), true, depth+1, display) : [])];
  })];
}

export function parse(source, tight = false, depth = 0, display = false) {
  if (depth > 16) return [["p", source]];
  const lines = source.replace(/\r\n?/g, "\n").split("\n"), out = [];
  const take = (test) => { const got = []; while (lines.length && test(lines[0], got)) got.push(lines.shift()); return got; };
  while (lines.length) {
    const line = lines[0], fence = line.match(/^\s*(```+|~~~+)/);
    if (!line.trim()) lines.shift();
    else if (fence) {
      lines.shift();
      const body = take((l) => !l.trim().startsWith(fence[1]));
      lines.shift();
      out.push(["pre", ["code", body.join("\n")]]);
    } else if (/^ {0,3}#{1,6}\s+\S/.test(line)) {
      lines.shift();
      const title = line.trimStart();
      out.push([title.startsWith("###") ? "h3" : "h2", ...inline(title.replace(/^#+\s+|\s+#+\s*$/g, ""))]);
    } else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      lines.shift();
      out.push(["hr"]);
    } else if (tableStart(line, lines[1])) {
      const head = cells(lines.shift()), rules = fields(lines.shift());
      const rows = take(l => l.includes("|") && !/^\s*(?:#{1,6}\s|```|~~~|>)/.test(l));
      const table = ["table", head, rows.map(cells)];
      if (display) table.push(rules.map(c => c.endsWith(":") ? c.startsWith(":") ? "center" : "right" : "left"));
      out.push(table);
    } else if (/^\s*>/.test(line)) {
      out.push(["blockquote", ...parse(take((l) => /^\s*>/.test(l)).map((l) => l.replace(/^\s*> ?/, "")).join("\n"), false, depth+1, display)]);
    } else if (LIST.test(line)) {
      const base = indent(line);
      let blank = false;
      out.push(list(take((l) => {
        if (!l.trim()) return blank = true;
        const same = LIST.test(l) && indent(l) >= base, deeper = indent(l) > base;
        const kind = (x) => /\d/.test(x.match(LIST)[2]);
        if (LIST.test(l) && indent(l) <= base + 1 && kind(l) !== kind(line)) return false;
        return same || deeper || (!blank && !/^(#{1,6}\s|\s*(```|~~~|>))/.test(l) && !tableStart(l, lines[1]));
      }), depth, display));
    } else {
      const words = take((l, got) => l.trim() && (!got.length || !(/^ {0,3}#{1,6}\s|^\s*(```|~~~|>)/.test(l) || LIST.test(l) || tableStart(l, lines[1]))));
      out.push([tight ? "span" : "p", ...inline(words.join("\n"))]);
    }
  }
  return out;
}

function build(node) {
  if (typeof node === "string") return document.createTextNode(node);
  const [tag, ...rest] = node, made = document.createElement(tag);
  if (tag === "a") {
    Object.assign(made, { href: rest.shift(), target: "_blank", rel: "noopener noreferrer" });
  } else if (tag === "ol" || tag === "ul") {
    const { start } = rest.shift();
    if (start !== 1) made.start = start;
  } else if (tag === "table") {
    const [head, rows, align] = rest, row = (cell, list) => {
      const tr = document.createElement("tr");
      list.forEach((c, i) => {
        const td = document.createElement(cell);
        if (cell === "th") td.scope = "col";
        if (align?.[i] && align[i] !== "left") td.className = "align-" + align[i];
        td.append(...c.map(build));
        tr.append(td);
      });
      return tr;
    };
    made.createTHead().append(row("th", head));
    made.createTBody().append(...rows.map((r) => row("td", r)));
    const scroll = document.createElement("div");
    scroll.className = "scroll";
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", ui("Table. Swipe sideways to see more.", "表格，较宽时可左右滑动"));
    scroll.append(made);
    return scroll;
  }
  made.append(...rest.map(build));
  return made;
}

export function markdown(text) {
  const box = document.createElement("div");
  box.className = "answer";
  box.append(...parse(text, false, 0, true).map(build));
  return box;
}

/* The same words without the marks, for pasting into a chat. */
export function plain(source) {
  const flat = (n) => typeof n === "string" ? n : n[0] === "a" ? (n[1] === n[2] ? n[1] : n.slice(2).map(flat).join("") + " " + n[1]) : n.slice(1).map(flat).join("");
  const block = (n, pad = "") => {
    const [tag, ...rest] = n;
    if (tag === "hr") return "———";
    if (tag === "table") return [rest[0], ...rest[1]].map((r) => pad + r.map((c) => c.map(flat).join("")).join(" | ")).join("\n");
    if (tag === "blockquote") return rest.map((b) => block(b, pad)).join("\n");
    if (tag !== "ol" && tag !== "ul") return pad + flat(n);
    const [{ start }, ...items] = rest;
    return items.map(([, ...kids], i) => {
      const deep = kids.filter((k) => Array.isArray(k) && ["ol", "ul", "table", "pre", "blockquote", "p"].includes(k[0]));
      const head = kids.filter((k) => !deep.includes(k)).map((k) => k[0] === "span" ? " " + flat(k) : flat(k)).join("");
      return [pad + (tag === "ol" ? start + i + ". " : "• ") + head, ...deep.map((d) => block(d, pad + "   "))].join("\n");
    }).join("\n");
  };
  return parse(source).map((n) => block(n)).join("\n\n");
}
