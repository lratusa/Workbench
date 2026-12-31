/* Reads a table from CSV text, with quotes. Shows the first rows only: thousands of table rows make a phone crawl. */
const MOST = 1000;
export function rows(text) {
  const out = [[]];
  const mark = [",", ";", "\t"].map((c) => [text.split("\n", 1)[0].split(c).length, c]).sort((a, b) => b[0] - a[0])[0][1];
  let cell = "", quoted = false, i = 0;
  for (; i < text.length && out.length <= MOST; i++) {
    const c = text[i];
    if (quoted) { if (c !== '"') cell += c; else if (text[i + 1] === '"') { cell += '"'; i++; } else quoted = false; }
    else if (c === '"' && !cell) quoted = true;
    else if (c === mark) { out.at(-1).push(cell); cell = ""; }
    else if (c === "\n") { out.at(-1).push(cell.replace(/\r$/, "")); cell = ""; out.push([]); }
    else cell += c;
  }
  if (cell || out.at(-1).length) out.at(-1).push(cell);
  return { rows: out.filter((r) => r.length), cut: i < text.length };
}
