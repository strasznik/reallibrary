// "What's new" after an update (backend services/whats_new.py): when the dialog opens by itself, and how a long
// HISTORY.md line is cut into a bold lead and the rest. Pure logic, checked by scripts/test-whats-new.mjs.

export interface WhatsNewEntry {
  text: string;
  points: string[];
}

export interface WhatsNewVersion {
  version: string;
  date: string | null;
  features: WhatsNewEntry[];
  fixes: WhatsNewEntry[];
  /** Polish asked, but this section has no Polish twin: shown in English */
  features_in_english?: boolean;
  fixes_in_english?: boolean;
}

export interface WhatsNewData {
  current: string;
  last_seen: string | null;
  /** there is something new since the user's last seen version (else: the running version's notes) */
  pending: boolean;
  versions: WhatsNewVersion[];
}

interface StatusLike {
  user?: unknown;
  whats_new?: boolean;
  tour_pending?: boolean;
  setup_pending?: boolean;
}

/** The dialog opens by itself: signed in, something new, and neither the setup wizard nor the tour is waiting. */
export function opensByItself(status: StatusLike | null | undefined): boolean {
  return !!status?.user && !!status.whats_new && !status.tour_pending && !status.setup_pending;
}

// words before a full stop that do not end a sentence (English and Polish)
const ABBREVIATIONS = new Set(["e.g", "i.e", "etc", "vs", "vol", "no", "np", "tj", "itd", "itp", "m.in", "nr", "tzw", "ok", "wg", "r"]);
const OPEN: Record<string, string> = { "(": ")", "[": "]", "„": "”", "“": "”" };

const SHORT = 160;

/** No place to cut: a short line is all lead, a long one has none (a whole bold paragraph reads badly). */
function uncut(text: string): [string, string] {
  return text.length <= SHORT ? [text, ""] : ["", text];
}

/** Cuts a change note into its lead (shown bold: up to the first ": " or the end of the first sentence, outside
 *  brackets, quotes and `code`) and the rest. Without such a place, or when the lead would be most of the line, see
 *  ``uncut``. ``lead + " " + rest`` is the text again. */
export function splitLead(text: string): [string, string] {
  const stack: string[] = [];
  let straightQuote = false;
  let code = false;
  for (let i = 0; i < text.length - 1; i++) {
    const c = text[i];
    if (c === "`") {
      code = !code;
      continue;
    }
    if (code) continue;
    if (c === '"') {
      straightQuote = !straightQuote;
      continue;
    }
    if (OPEN[c]) {
      stack.push(OPEN[c]);
      continue;
    }
    if (stack.length && c === stack[stack.length - 1]) {
      stack.pop();
      continue;
    }
    if (stack.length || straightQuote) continue;
    if ((c !== "." && c !== ":") || text[i + 1] !== " ") continue;
    if (c === ".") {
      const word = /([\p{L}.]+)$/u.exec(text.slice(0, i))?.[1]?.toLowerCase() ?? "";
      if (ABBREVIATIONS.has(word) || text.slice(i - 2, i + 1) === "...") continue;
    }
    const lead = text.slice(0, i + 1);
    const rest = text.slice(i + 2).trim();
    if (!rest || lead.length > 0.8 * text.length) return uncut(text);
    return [lead, rest];
  }
  return uncut(text);
}

const HEADLINE = 100;

/** The dialog's one-line headline of a change note and whether a tap unfolds more. A note with a lead shows the lead
 *  and unfolds the rest; a long note without a place to cut shows its start (cut at a word, "…") and unfolds the whole
 *  text; a short note is all headline. ``body`` is what the unfolded part shows. */
export function headline(text: string): { head: string; body: string } {
  const [lead, rest] = splitLead(text);
  if (lead) return { head: lead, body: rest };
  if (text.length <= HEADLINE) return { head: text, body: "" };
  const cut = text.lastIndexOf(" ", HEADLINE);
  return { head: text.slice(0, cut > 40 ? cut : HEADLINE).replace(/[\s,;:(–-]+$/, "") + "…", body: text };
}
