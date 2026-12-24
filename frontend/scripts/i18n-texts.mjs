// The UI texts of one source file, as check-i18n.mjs looks for them in pl.ts (pure; scripts/test-i18n-texts.mjs):
//  - t("text") and both texts of tn(n, "one", "other");
//  - labels that reach t() through a variable: the texts in a constant table (const SORTS = [["saved", "Saved date"]])
//    and those written as label: "...", hint: "...", title: "..." and the like.
// A text there starts with a capital letter and holds a lower-case word; ids ("saved") and names of things that are the
// same in every language (NAMES) are none.

/** what looks like a text in a table and is a name, a key of the keyboard or a header */
export const NAMES = new Set(["Polski", "SearXNG", "Brave Search", "X-Data-Version", "Space · PageDown · ↓", "PageUp · ↑", "Home · End", "Esc"]);

const LITERAL = '"((?:[^"\\\\\\n]|\\\\.)*)"';
const TABLE = /^(?:export )?const [A-Z][A-Z0-9_]*\b[^\n]*(?:\n(?=[ \t)\]}/]|$)[^\n]*)*/gm;
const PROPERTY = new RegExp(`\\b(?:label|hint|title|text|name|why|note|heading|desc)\\??:\\s*${LITERAL}`, "g");

const isText = (s) => /^[A-Z“(+{]/.test(s) && /[A-Z“][a-z’'-]+/.test(s) && !NAMES.has(s);
/** without comments (an address "https://..." is none: a line comment starts the line or follows a space) */
const code = (source) => source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|\s)\/\/[^\n]*/gm, "$1");

/** the arguments of a call, from the character after its "(" */
function callArguments(source, from) {
  const args = [""];
  let depth = 1;
  let quote = "";
  for (let i = from; i < source.length; i++) {
    const c = source[i];
    if (quote) {
      args[args.length - 1] += c === "\\" ? c + source[++i] : c;
      if (c === quote) quote = "";
      continue;
    }
    if ("\"'`".includes(c)) quote = c;
    else if ("([{".includes(c)) depth++;
    else if (")]}".includes(c) && --depth === 0) return args;
    if (c === "," && depth === 1) args.push("");
    else args[args.length - 1] += c;
  }
  return args;
}

/** every text of the file that needs a translation, as written between the quotes */
export function textsOf(source) {
  const src = code(source);
  const out = new Set();
  for (const m of src.matchAll(new RegExp(`\\bt\\(\\s*${LITERAL}`, "g"))) out.add(m[1]);
  for (const m of src.matchAll(/\btn\(/g)) {
    for (const arg of callArguments(src, m.index + m[0].length).slice(1, 3)) {
      const text = arg.trim().match(new RegExp(`^${LITERAL}$`));
      if (text) out.add(text[1]);
    }
  }
  for (const m of src.matchAll(TABLE)) for (const x of m[0].matchAll(new RegExp(LITERAL, "g"))) if (isText(x[1])) out.add(x[1]);
  for (const m of src.matchAll(PROPERTY)) if (isText(m[1])) out.add(m[1]);
  return out;
}
