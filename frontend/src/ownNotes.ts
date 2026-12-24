// the user's own notes and files (an "own" folder next to each item, named in the install's language). Pure helpers
// for components/OwnNotes.tsx and
// components/NoteEditor.tsx, checked by scripts/test-own-notes.mjs.

export type OwnKind = "video" | "series" | "comic" | "article" | "watch_later";

export interface OwnTarget {
  kind: OwnKind;
  id: number;
  /** a video course's chapter, by its folder ("" = the course folder's own videos) */
  chapter?: string | null;
  /** a video course's lesson, by its path in the course */
  lesson?: string | null;
}

export interface OwnFile {
  name: string;
  /** from the entity's folder: what the file URL and trash / rename take */
  path: string;
  folder: string;
  size: number;
  mtime: number;
  kind: string;
}

/** The folder names of this install (the server's install language: "My notes" or "Moje", ...). */
export interface OwnNames {
  own: string;
  note: string;
  images: string;
  files: string;
}

export interface OwnLevel {
  text: string;
  version: string;
  exists: boolean;
  files: OwnFile[];
  level: string;
  title: string;
  writable: boolean;
  base: string;
  where: string;
  images_dir: string;
  /** the folder names of this install */
  names: OwnNames;
  /** 0.90: the pictures of the level's images folder (paths from the entity's folder) */
  images?: OwnFile[];
  /** 0.90: why the note is read only (too long, not UTF-8): an English server message */
  problem?: string | null;
}

/** The query string of a level ("?chapter=…" / "?lesson=…" / ""). */
export function levelQuery(target: OwnTarget, extra: Record<string, string> = {}): string {
  const q = new URLSearchParams();
  if (target.lesson != null) q.set("lesson", target.lesson);
  else if (target.chapter != null) q.set("chapter", target.chapter);
  for (const [k, v] of Object.entries(extra)) q.set(k, v);
  const s = q.toString();
  return s ? `?${s}` : "";
}

/** The react-query key and the localStorage draft key of a level. */
export function levelKey(target: OwnTarget): string {
  const level = target.lesson != null ? `l:${target.lesson}` : target.chapter != null ? `c:${target.chapter}` : "";
  return `${target.kind}:${target.id}:${level}`;
}

/** Path segments encoded for a URL ("Lessons/01 Intro" -> "Lessons/01%20Intro"). */
export function encodePath(path: string): string {
  return path.split("/").filter(Boolean).map(encodeURIComponent).join("/");
}

/** The address the level's relative links resolve to: ``base`` + the level folder + "/". */
export function levelBase(base: string, level: string): string {
  const rel = encodePath(level);
  return rel ? `${base}${rel}/` : base;
}

function decodeSegments(path: string): string {
  return path.split("/").map((seg) => {
    try {
      return decodeURIComponent(seg);
    } catch {
      return seg;
    }
  }).join("/");
}

const SCHEME = /^[a-z][a-z0-9+.-]*:/i;

/** A link target written relative to the note ("Images/x.png", "Files/a.pdf"), not a web address or an anchor. */
export function isRelative(url: string): boolean {
  return !!url && !SCHEME.test(url) && !url.startsWith("/") && !url.startsWith("#") && !url.startsWith("?");
}

const TARGET = /(\]\()(<[^>\n]*>|[^)\s]+)/g;
/** The folders of a level whose files the note links to: the images and the files folder of this install. */
export type OwnDirs = Pick<OwnNames, "images" | "files">;

/** 0.90: the note's own files (in ``dirs``): the only relative targets the app points at its file address (other
 *  relative links, "a?b=1" or "notes.md", stay exactly as written). */
export function isOwnFile(url: string, dirs: OwnDirs): boolean {
  if (!isRelative(url)) return false;
  const path = url.replace(/^\.\//, "");
  return [dirs.images, dirs.files].some((d) => !!d && path.startsWith(`${d}/`));
}

/** 0.90: ``fn`` applied to the Markdown outside code (fenced blocks and inline code spans stay as written: a
 *  "handlers[name](event, data)" in code is no link). */
export function outsideCode(markdown: string, fn: (text: string) => string): string {
  const out: string[] = [];
  let prose = "";
  const flush = () => {
    if (prose) out.push(inlineOutside(prose, fn));
    prose = "";
  };
  const lines = markdown.split(/(?<=\n)/);
  let fence: string | null = null;
  for (const line of lines) {
    const m = /^ {0,3}(`{3,}|~{3,})/.exec(line);
    if (fence) {
      out.push(line);
      if (m && m[1][0] === fence[0] && m[1].length >= fence.length && !line.trim().slice(m[1].length).trim()) fence = null;
    } else if (m && !(m[1][0] === "`" && line.slice(line.indexOf(m[1]) + m[1].length).includes("`"))) {
      flush();
      fence = m[1];
      out.push(line);
    } else {
      prose += line;
    }
  }
  flush();
  return out.join("");
}

function inlineOutside(text: string, fn: (text: string) => string): string {
  // inline code: a run of backticks up to the same run (CommonMark); an unmatched run is plain text
  let out = "";
  let plain = "";
  let i = 0;
  while (i < text.length) {
    if (text[i] === "`" && text[i - 1] !== "\\") {
      let n = 0;
      while (text[i + n] === "`") n++;
      const run = "`".repeat(n);
      let end = text.indexOf(run, i + n);
      while (end >= 0 && (text[end + n] === "`" || text[end - 1] === "`")) end = text.indexOf(run, end + 1);
      if (end >= 0) {
        out += fn(plain) + text.slice(i, end + n);
        plain = "";
        i = end + n;
        continue;
      }
      plain += run;
      i += n;
      continue;
    }
    plain += text[i];
    i++;
  }
  return out + fn(plain);
}

/** The note as stored -> as the editor shows it: links and pictures of the note's own files point at the app's file
 *  address. */
export function toEditor(markdown: string, base: string, dirs: OwnDirs): string {
  return outsideCode(markdown, (text) => text.replace(TARGET, (all, open: string, url: string) => {
    const bare = url.startsWith("<") ? url.slice(1, -1) : url;
    if (!isOwnFile(bare, dirs)) return all;
    return `${open}${base}${encodePath(decodeSegments(bare.replace(/^\.\//, "")))}`;
  }));
}

/** The editor's Markdown -> as stored: the app's file addresses of this level become relative again (readable in
 *  a file manager and any Markdown viewer). */
export function fromEditor(markdown: string, base: string): string {
  if (!base) return markdown;
  return outsideCode(markdown, (text) => text.replace(TARGET, (all, open: string, url: string) => {
    const bare = url.startsWith("<") ? url.slice(1, -1) : url;
    return bare.startsWith(base) && bare.length > base.length ? `${open}${bare.slice(base.length)}` : all;
  }));
}

/** 0.90: a note in a canonical spelling, to tell whether the editor keeps it: list markers, emphasis, rules,
 *  headings, escapes, table padding, autolinks and blank lines written in another (equivalent) way compare equal;
 *  what the editor drops or rewrites (raw HTML, footnotes, unknown syntax) does not. */
export function canonicalNote(markdown: string): string {
  let text = markdown.replace(/\r\n?/g, "\n");
  // setext headings
  text = text.replace(/^([^\n]*\S[^\n]*)\n=+[ \t]*$/gm, "# $1").replace(/^([^\n\-*+>|#][^\n]*\S[^\n]*)\n-+[ \t]*$/gm, "## $1");
  const lines = text.split("\n").map((raw) => {
    let line = raw.replace(/(\\| {2,})$/, "\u23ce").replace(/\s+$/, "").replace(/^\s+/, "");
    line = line.replace(/^(#{1,6}\s.*?)\s+#+$/, "$1");
    if (/^([-*_])(\s*\1){2,}$/.test(line)) return "---";
    line = line.replace(/^~~~+/, "```").replace(/^```+/, "```");
    line = line.replace(/^[*+-]\s+/, "- ").replace(/^\d+[.)]\s+/, "1. ");
    if (/^\|.*\|$/.test(line)) {
      line = line.slice(1, -1).split(/(?<!\\)\|/).map((cell) => {
        const c = cell.trim();
        if (/^:?-+:?$/.test(c)) return (c.startsWith(":") ? ":" : "") + "-" + (c.endsWith(":") ? ":" : "");
        return c;
      }).join("|");
    }
    return line;
  }).filter((line) => line !== "");
  return lines.join("\n")
    .replace(/__(?=\S)([^\n]*?\S)__/g, "**$1**")
    .replace(/(^|[^\w*\\])_(?=\S)([^_\n]*?\S)_(?!\w)/g, "$1*$2*")
    .replace(/<((?:https?|mailto):[^>\s]+)>/g, "$1")
    .replace(/\[([^\]\n]+)\]\(\1\)/g, "$1")
    .replace(/\\([!-/:-@[-`{-~])/g, "$1");
}

/** 0.90: the editor keeps this note (its own Markdown of the parsed note says the same). */
export function sameNote(stored: string, fromEditorMarkdown: string): boolean {
  return canonicalNote(stored) === canonicalNote(fromEditorMarkdown);
}

/** 0.90: a link the "Open link" button may open: a web address (http, https) or one of the app's own files. */
export function openableLink(href: string | null | undefined): string | null {
  if (!href) return null;
  const h = href.trim();
  if (/^https?:\/\//i.test(h)) return h;
  if (/^\/api\/own\/(video|series|comic|article|watch_later)\/\d+\/file\//.test(h)) return h;
  return null;
}

/** 0.90: the pictures of the level's images folder the note no longer shows (a picture deleted from the text
 *  stays on disk): offered for the trash. ``images``: paths from the entity's folder; ``level``: the level folder
 *  from there ("" = the entity's own level). */
export function unusedImages<T extends { path: string }>(note: string, images: T[], level: string, dirs: OwnDirs): T[] {
  const used = new Set<string>();
  outsideCode(note, (text) => {
    for (const m of text.matchAll(TARGET)) {
      const bare = m[2].startsWith("<") ? m[2].slice(1, -1) : m[2];
      if (isOwnFile(bare, dirs)) used.add(decodeSegments(bare.replace(/^\.\//, "").split(/[?#]/)[0]));
    }
    return text;
  });
  const prefix = level ? `${level}/` : "";
  return images.filter((img) => !(img.path.startsWith(prefix) && used.has(img.path.slice(prefix.length))));
}

export type SaveState = "saved" | "dirty" | "saving" | "error" | "conflict" | "offline";

/** The status line under the editor (English keys of pl.ts). */
export function saveLabel(state: SaveState): string {
  switch (state) {
    case "saved":
      return "Saved";
    case "dirty":
      return "Not saved yet…";
    case "saving":
      return "Saving…";
    case "conflict":
      return "Changed elsewhere";
    case "offline":
      return "Not saved: kept in this browser";
    default:
      return "Save failed";
  }
}

export interface Draft {
  text: string;
  /** the version on disk the draft was written over */
  base: string;
  at: number;
}

/** What to show when the page opens: the server's note, or an unsaved draft of this browser (which then goes to
 *  the server: "apply"; or, written over another version than the one there now, a conflict to decide). */
export function pickStart(serverText: string, serverVersion: string, draft: Draft | null):
  { text: string; state: "clean" | "apply" | "conflict" } {
  if (!draft || draft.text === serverText) return { text: serverText, state: "clean" };
  if (draft.base === serverVersion) return { text: draft.text, state: "apply" };
  return { text: draft.text, state: "conflict" };
}

/** 0.90: the draft kept after a save: none when the editor still shows what was sent, else the newer text written
 *  over the version just saved (a draft on the old version would come back as a false conflict). */
export function draftAfterSave(current: string, sent: string, version: string, at = Date.now()): Draft | null {
  return current === sent ? null : { text: current, base: version, at };
}

/** 0.90: browsers refuse keepalive bodies over 64 KB (all in flight together): leave room. */
export const KEEPALIVE_MAX = 60_000;

export function keepaliveFits(body: string): boolean {
  return new TextEncoder().encode(body).length <= KEEPALIVE_MAX;
}

/** A pasted picture's file name: the browser names screenshots "image.png"; the server makes its own name. */
export function imageExt(file: { type: string; name: string }): string | null {
  const byType: Record<string, string> = { "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp" };
  if (byType[file.type]) return byType[file.type];
  const m = /\.(png|jpe?g|gif|webp)$/i.exec(file.name);
  return m ? `.${m[1].toLowerCase()}` : null;
}

/** 0.90: one row of the "My notes" page (``GET /own-notes``). */
export interface NotesRow {
  id: number;
  kind: string;
  /** the kind without "orphan-" */
  base_kind: string;
  entity_id: number;
  name: string;
  library: string;
  path: string;
  updated_at: string | null;
  orphan: boolean;
  gone?: boolean;
  exists: boolean;
  files: number;
  has_note: boolean;
  series_id?: number | null;
  /** a video course: lessons / chapters of its notes no longer in the course */
  stray?: number;
}

export interface NotesHit extends Omit<NotesRow, "exists" | "files" | "has_note"> {
  level: string;
  snippet: string;
}

/** The page of a row's series / item / course (none for an orphan). */
export function notesLink(row: Pick<NotesRow, "kind" | "entity_id" | "orphan" | "gone">): string | null {
  if (row.orphan || row.gone) return null;
  if (row.kind === "series") return `/series/${row.entity_id}`;
  if (row.kind === "comic") return `/comic/${row.entity_id}`;
  if (row.kind === "video") return `/video/${row.entity_id}`;
  if (row.kind === "article") return `/article/${row.entity_id}`;
  if (row.kind === "watch_later") return `/watch-later/${row.entity_id}`;
  return null;
}

/** The id an orphan is attached to, from what the user pasted: a page address ("…/series/123", "/comic/45?x") or
 *  a number. */
export function orphanTarget(text: string): number | null {
  const m = /(?:^|\/)(\d{1,15})\/?(?:[?#].*)?$/.exec(text.trim());
  if (!m) return null;
  const n = Number(m[1]);
  return n >= 1 ? n : null;
}
