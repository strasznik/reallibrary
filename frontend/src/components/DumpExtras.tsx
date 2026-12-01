// a Dump series folder's "Covers" (alternate covers) and "Attachments" (extras) for comics and
// manga (backend services/dump_extras.py). The covers become the series' variant covers on accept, linked to their
// volume when the file name says it; an attachment joins the series as a special, outside the numbering.
import { BookOpen, Images, Paperclip } from "lucide-react";
import { Link } from "react-router";
import type { DumpItem } from "../api";
import { t, tn } from "../i18n";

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

/** 1.3: why a lone Dump PDF is proposed as a book or a comic (backend services/text_pdf.py): the catalogue record
 * of its ISBN, else the text on its pages (a scanned comic has none). Shown only while the proposal goes there on its
 * own (never over the user's library or format choice). */
export function BookReasonChip({ item }: { item: Pick<DumpItem, "book_reason"> }) {
  const reason = item.book_reason;
  if (!reason) return null;
  const isbn = reason === "isbn_book" || reason === "isbn_comic";
  const label = reason === "isbn_book" ? t("ISBN: the catalogue says book")
    : reason === "isbn_comic" ? t("ISBN: the catalogue says comic")
    : t("PDF with text on its pages - looks like a book");
  const title = isbn
    ? t("The book catalogue's record of its ISBN files it this way (comics carry ISBNs too, so the catalogue's category decides): accept it, or choose another library")
    : t("Proposed as a book because its pages hold text (a scanned comic has none): accept it, or choose another library");
  return (
    <span className="chip chip-small chip-warn" title={title}>
      <BookOpen size={12} aria-hidden /> {label}
    </span>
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
