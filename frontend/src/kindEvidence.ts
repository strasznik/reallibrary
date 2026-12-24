// 1.4: what each source says a Dump file is (backend services/kind_evidence.py): the votes of ComicVine, the ISBN's
// catalogue record, the AI and the file itself, the decision they make and its certainty, or a conflict the user
// settles with a click. Pure helpers, checked by scripts/test-kind-evidence.mjs; the chips: components/DumpExtras.tsx.

export type KindVote = {
  source: string; kind: string | null; strength: "strong" | "weak"; reason: string;
  /** "release_tag": the tag at the end of the file's name and the user's own files that have it */
  detail?: { tag: string; manga: number; files: number };
};
export type KindDecision = {
  kind: string | null; certainty: number; of: number; conflict: boolean; kinds: string[];
  /** the proposal goes where the votes say (false: a sibling's lead or an older proposal sends it elsewhere) */
  followed?: boolean;
};
export type KindEvidence = { votes: KindVote[]; decision: KindDecision; ask_ai?: boolean };

export const STRONG_SOURCES = ["comicvine", "isbn", "ai"];
// what the file itself says that the card does not show anyway (its type is in its name): the text layer of a PDF,
// a book shop's or archive's name on one without text, white pages (a scanned book), grey ones (perhaps a manga), and
// a release tag the user's own library knows from manga
const FILE_REASONS = ["file_text", "file_scanned", "file_store", "file_paper", "file_grey", "release_tag"];
// of these, the ones worth a line of their own: they explain a proposal, or offer one
const TELLING_FILE_REASONS = ["file_store", "file_paper", "file_grey"];
// a periodical seen without asking anyone: its title in the name, an ISSN, a download site or publisher of magazines
export const MAGAZINE_REASONS = ["magazine_title", "issn", "magazine_site", "magazine_publisher"];

/** The votes worth a chip, strong sources first (in their order), then the file's text layer. */
export function visibleVotes(e: KindEvidence | null | undefined): KindVote[] {
  if (!e) return [];
  const rank = (v: KindVote) => (STRONG_SOURCES.includes(v.source) ? STRONG_SOURCES.indexOf(v.source) : MAGAZINE_REASONS.includes(v.reason) ? 5 : 9);
  return e.votes
    .filter((v) => STRONG_SOURCES.includes(v.source) || FILE_REASONS.includes(v.reason) || MAGAZINE_REASONS.includes(v.reason))
    .sort((a, b) => rank(a) - rank(b));
}

/** The card shows the evidence when a source beyond the file type said something, or it offers "Ask the AI". */
export function showsEvidence(e: KindEvidence | null | undefined): boolean {
  if (!e) return false;
  return visibleVotes(e).some((v) => STRONG_SOURCES.includes(v.source) || MAGAZINE_REASONS.includes(v.reason)
    || TELLING_FILE_REASONS.includes(v.reason)) || !!e.ask_ai;
}

/** "conflict", "certain" (strong votes agree) or null (only weak votes: the older rules decided). */
export function certainty(d: KindDecision | null | undefined): "conflict" | "certain" | null {
  if (!d) return null;
  if (d.conflict) return "conflict";
  return d.kind && d.certainty > 0 && d.followed !== false ? "certain" : null;
}

/** The library each kind of a conflict goes to: the first library of that kind (a manga without a Manga library:
 * Comics). Kinds without a library are left out. */
export function conflictTargets(d: KindDecision | null | undefined, libraries: { id: number; kind: string }[]):
  { kind: string; libraryId: number }[] {
  if (!d?.conflict) return [];
  const out: { kind: string; libraryId: number }[] = [];
  for (const kind of d.kinds) {
    const lib = libraries.find((l) => l.kind === kind) ?? (kind === "manga" ? libraries.find((l) => l.kind === "comic") : undefined);
    if (lib && !out.some((o) => o.libraryId === lib.id)) out.push({ kind, libraryId: lib.id });
  }
  return out;
}

/** Grey pages and a manga volume's length say "perhaps a manga", never more (a black and white comic looks the same):
 * the first Manga library, offered as a button while nothing decided and the file does not go to one already. */
export function mangaSuggestion(e: KindEvidence | null | undefined, libraries: { id: number; kind: string }[],
  libraryId: number | null | undefined): number | null {
  if (!e || e.decision.kind || e.decision.conflict) return null;
  if (!e.votes.some((v) => v.reason === "file_grey" && v.strength === "weak")) return null;
  if (libraries.some((l) => l.id === libraryId && l.kind === "manga")) return null;
  return libraries.find((l) => l.kind === "manga")?.id ?? null;
}

/** A weak vote of a strong source (the AI unsure, a ComicVine volume of the name only) and grey pages read as a
 * question; a release tag is a fact about the user's files, whatever it is worth. */
export function tentative(v: KindVote): boolean {
  if (v.reason === "file_grey") return v.strength === "weak";
  return STRONG_SOURCES.includes(v.source) && v.strength === "weak" && !!v.kind;
}
