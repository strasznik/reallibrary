// a Dump series folder's "Covers" (alternate covers) and "Attachments" (extras) for comics and
// manga (backend services/dump_extras.py). The covers become the series' variant covers on accept, linked to their
// volume when the file name says it; an attachment joins the series as a special, outside the numbering.
import { useQuery } from "@tanstack/react-query";
import { BadgeCheck, FolderSearch, Images, Paperclip, Sparkles, TriangleAlert } from "lucide-react";
import { Link } from "react-router";
import { api, type DumpItem } from "../api";
import { t, tn } from "../i18n";
import { certainty, conflictTargets, mangaSuggestion, showsEvidence, tentative, visibleVotes, type KindVote } from "../kindEvidence";
import { cx } from "../util";

/** The alternate covers waiting in the folder's "Covers" (the most any member saw: they share the folder). */
export function coversOf(items: Pick<DumpItem, "covers">[]): number {
  return items.reduce((most, i) => Math.max(most, i.covers ?? 0), 0);
}

/** One small line per kind of extra a card or frame brings along; nothing when there is none. */
export function DumpExtrasNote({ items }: { items: Pick<DumpItem, "covers" | "attachment">[] }) {
  const covers = coversOf(items);
  const extras = items.filter((i) => i.attachment).length;
  if (!covers && !extras) return null;
  return (
    <div className="small muted dump-extras">
      {covers > 0 && (
        <div className="row gap-s center-v">
          <Images size={14} aria-hidden />
          <span>{tn(covers, "1 alternate cover from the Covers folder joins the series on accept", "{n} alternate covers from the Covers folder join the series on accept")}</span>
        </div>
      )}
      {extras > 0 && (
        <div className="row gap-s center-v">
          <Paperclip size={14} aria-hidden />
          <span>{tn(extras, "1 extra from the Attachments folder: a special of the series, not a volume", "{n} extras from the Attachments folder: specials of the series, not volumes")}</span>
        </div>
      )}
    </div>
  );
}

/** The chip on an extra's own row or card. */
export function AttachmentChip({ item }: { item: Pick<DumpItem, "attachment"> }) {
  if (!item.attachment) return null;
  return (
    <span className="chip chip-small" title={t("From the Attachments folder: filed as a special of the series, outside the volume numbering")}>
      <Paperclip size={12} aria-hidden /> {t("Extra")}
    </span>
  );
}

/** a ZIP/RAR/7Z in Dump/Books named like a Dump book of its folder is that book's attachment
 * (backend services/dump_attachments.py): it moves along when the book is accepted. */
export function BookAttachmentChip({ item }: { item: Pick<DumpItem, "book_attachment"> }) {
  if (!item.book_attachment) return null;
  return (
    <span className="chip chip-small" title={item.book_attachment.in_library
      ? t("Goes with a book of the library: the accept files it next to that book")
      : t("Goes with the book of the same name in this folder: accepted with it, filed next to it")}>
      <Paperclip size={12} aria-hidden /> {t("Attachment")}
    </span>
  );
}

const KIND_WORDS: Record<string, () => string> = {
  book: () => t("book"),
  comic: () => t("comic"),
  manga: () => t("manga"),
  artbook: () => t("artbook"),
  magazine: () => t("magazine"),
};

function sourceLabel(source: string): string {
  if (source === "comicvine") return "ComicVine";
  if (source === "isbn") return t("ISBN");
  if (source === "ai") return t("AI");
  if (source === "name") return t("Name");
  if (source === "issn") return "ISSN";
  if (source === "site") return t("Source");
  if (source === "publisher") return t("Publisher");
  if (source === "tag") return t("Release tag");
  return t("File");
}

function verdict(v: KindVote): string {
  if (v.reason === "file_text") return t("text on its pages");
  if (v.reason === "file_scanned") return t("pictures only");
  if (v.reason === "file_store") return t("named like a book");
  if (v.reason === "file_paper") return t("white pages, a book");
  if (v.reason === "file_grey") return tentative(v) ? t("grey pages, manga?") : t("grey pages, manga");
  if (v.reason === "isbn_no_subjects") return t("no category");
  if (v.reason === "cv_none") return t("not found");
  if (!v.kind) return t("cannot tell");
  const word = KIND_WORDS[v.kind]?.() ?? v.kind;
  return tentative(v) ? `${word}?` : word;
}

function voteHint(v: KindVote): string {
  if (v.reason === "cv_issue" || v.reason === "cv_volume") return t("Linked to a ComicVine issue or series: a comic");
  if (v.reason === "cv_found") return t("ComicVine has a series of this name that its publisher or an issue of its number and year confirms");
  if (v.reason === "cv_name") return t("ComicVine has a series of this name, but nothing else confirms it (novels and their comic adaptations share titles)");
  if (v.reason === "cv_none") return t("ComicVine has no series of this name");
  if (v.reason === "isbn_no_subjects") return t("The book catalogue knows the ISBN but files it under no category");
  if (v.source === "isbn") return t("The book catalogue's category of its ISBN (comics carry ISBNs too, so the category decides)");
  if (v.source === "ai") return v.strength === "strong" ? t("The AI's answer, given with high confidence") : t("The AI's answer, not sure enough to decide");
  if (v.reason === "magazine_title") return t("The name holds the title of a known magazine");
  if (v.reason === "issn") return t("The file has an ISSN (the number of a periodical) and no ISBN");
  if (v.reason === "magazine_site") return t("The name holds the tag of a download site that has magazines only");
  if (v.reason === "magazine_publisher") return t("Its publisher publishes periodicals");
  if (v.reason === "file_text") return t("Its pages hold text, like a book (a scanned comic has none)");
  if (v.reason === "file_scanned") return t("Its pages are pictures only, like a scanned comic");
  if (v.reason === "file_store") return t("It has no text to read, but its name is written the way book shops and book archives write theirs");
  if (v.reason === "file_paper") return t("It has no text to read, but its pages are white and without colour, like a scanned book");
  if (v.reason === "file_grey") return t("Its inside pages have no colour and it is as long as a manga volume. Black and white comics look the same, so this alone decides nothing");
  if (v.reason === "release_tag" && v.detail) return t("Your library has {n} files of other series with “{tag}” at the end of their name, and {m} of them are manga", { n: v.detail.files, tag: v.detail.tag, m: v.detail.manga });
  return "";
}

/** 1.4: what each source says the file is (backend services/kind_evidence.py) and how sure the proposal is; a conflict
 * of strong sources offers its kinds as buttons (an ordinary library choice), "Ask the AI" a short AI question. Shown
 * only until the user chooses the library or the format. */
export function KindEvidenceRow({ item, libraries, onPick, onAskAi }: {
  item: Pick<DumpItem, "kind_evidence" | "library_id">;
  libraries: { id: number; kind: string }[];
  onPick: (libraryId: number) => void;
  onAskAi?: () => void;
}) {
  const e = item.kind_evidence;
  if (!showsEvidence(e) || !e) return null;
  const level = certainty(e.decision);
  const targets = conflictTargets(e.decision, libraries);
  const manga = mangaSuggestion(e, libraries, item.library_id);
  return (
    <div className="row gap-s center-v wrap small kind-evidence">
      {visibleVotes(e).map((v) => (
        <span key={`${v.source}-${v.reason}`} className={cx("chip chip-small", v.strength === "strong" && "chip-strong")} title={voteHint(v)}>
          {sourceLabel(v.source)}: {verdict(v)}
        </span>
      ))}
      {level === "certain" && (
        <span className="chip chip-small chip-ok" title={t("How many sources (ComicVine, ISBN, AI, the file's name and pages) agree on what this file is; three are certain")}>
          <BadgeCheck size={12} aria-hidden /> {t("certain {n}/{of}", { n: e.decision.certainty, of: e.decision.of })}
        </span>
      )}
      {level === "conflict" && (
        <>
          <span className="chip chip-small chip-warn" title={t("The sources disagree: the proposal stays where it was until you choose")}>
            <TriangleAlert size={12} aria-hidden /> {t("conflict")}
          </span>
          {targets.map((target) => (
            <button key={target.libraryId} type="button" className="btn btn-small" onClick={() => onPick(target.libraryId)}>
              {t("It is a {kind}", { kind: KIND_WORDS[target.kind]?.() ?? target.kind })}
            </button>
          ))}
        </>
      )}
      {manga != null && (
        <button type="button" className="btn btn-small" onClick={() => onPick(manga)}>
          {t("It is a {kind}", { kind: t("manga") })}
        </button>
      )}
      {e.ask_ai && onAskAi && (
        <button type="button" className="btn btn-small" onClick={onAskAi} title={t("One short question to the AI about what this file is; its answer is one more vote")}>
          <Sparkles size={12} aria-hidden /> {t("Ask the AI")}
        </button>
      )}
    </div>
  );
}

/** The card's line: which book it goes with (and the library book it will be linked to). */
export function BookAttachmentNote({ item }: { item: Pick<DumpItem, "book_attachment"> }) {
  const a = item.book_attachment;
  if (!a) return null;
  if (a.in_library && a.library_book) {
    // the book was accepted before its attachment: it goes into that book's folder
    return (
      <div className="small muted dump-extras">
        <div className="row gap-s center-v wrap">
          <Paperclip size={14} aria-hidden />
          <span className="break">
            {t("Attachment of the library book:")} <Link to={`/comic/${a.library_book.id}`} className="strong break">{a.library_book.title}</Link>{" "}
            {t("(the accept files it next to the book, under its name)")}
          </span>
        </div>
      </div>
    );
  }
  return (
    <div className="small muted dump-extras">
      <div className="row gap-s center-v wrap">
        <Paperclip size={14} aria-hidden />
        <span className="break">
          {t("Attachment of the book:")} <span className="strong">{a.file_name}</span>{" "}
          {t("(it moves along when the book is accepted)")}
          {a.library_book && (
            <>
              {" · "}
              {t("linked to")} <Link to={`/comic/${a.library_book.id}`} className="break">{a.library_book.title}</Link>
            </>
          )}
        </span>
      </div>
    </div>
  );
}

/** One line about audio and video files outside the folders for them (backend services/dump_strays.py): they get no
 * card there. Counted by the last scan of the Dump; nothing when there are none. */
export function DumpStrays() {
  const { data } = useQuery({
    queryKey: ["dump-strays"],
    queryFn: () => api.get<{ audio: number; video: number; folders: string[] }>("/dump/strays"),
  });
  if (!data || !(data.audio || data.video)) return null;
  const files = [
    data.audio > 0 && tn(data.audio, "{n} audio file", "{n} audio files"),
    data.video > 0 && tn(data.video, "{n} video file", "{n} video files"),
  ].filter(Boolean).join(", ");
  return (
    <div className="alert alert-info notice-bar small" data-testid="dump-strays">
      <FolderSearch size={16} aria-hidden />
      <span>
        {t("Outside their folders at the last scan: {files}.", { files })}{" "}
        {data.folders.length > 2
          ? t("Audiobooks belong in Dump/Audiobooks, video courses in Dump/Videos, podcasts in Dump/Podcasts; only there do they get a card. The app moves nothing.")
          : t("Audiobooks belong in Dump/Audiobooks, video courses in Dump/Videos; only there do they get a card. The app moves nothing.")}
      </span>
    </div>
  );
}
