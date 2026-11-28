// magazine proposals on the Dump page (backend services/magazines.py): a chip on the card and,
// for a proposal made from the file's name only, a note with "Not a magazine" (back to Books).
import { Newspaper } from "lucide-react";
import type { DumpItem } from "../api";
import { coverDate } from "../magazine";
import { t } from "../i18n";

/** The chip next to the file name: "Magazine" ("Magazine?" for a name hint), "Special" for a bookazine. */
export function MagazineChip({ item }: { item: Pick<DumpItem, "magazine"> }) {
  const m = item.magazine;
  if (!m) return null;
  return (
    <span
      className={m.hint ? "chip chip-small chip-warn" : "chip chip-small"}
      title={m.hint ? t("Proposed as a magazine issue because of its name: accept it, or send it back to Books") : t("A magazine issue")}
    >
      <Newspaper size={12} aria-hidden /> {m.hint ? t("Magazine?") : t("Magazine")}
      {m.special ? ` · ${t("Special")}` : ""}
    </span>
  );
}

/** Under the card's fields: why it goes to Magazines, the cover date, and the way back to Books. */
export function MagazineNote({ item, onNotMagazine }: { item: Pick<DumpItem, "magazine" | "year">; onNotMagazine?: () => void }) {
  const m = item.magazine;
  if (!m) return null;
  const date = coverDate(item.year, m.month);
  return (
    <div className="small muted dump-extras">
      <div className="row gap-s center-v wrap">
        <Newspaper size={14} aria-hidden />
        <span>
          {m.hint
            ? t("Looks like a magazine issue (by its name): it goes to Magazines when you accept it.")
            : m.special
              ? t("A magazine special: filed in the magazine's Specials folder, outside the issue numbers.")
              : t("A magazine issue: filed by title, year and issue number.")}
          {date && ` ${t("Cover date: {date}", { date })}`}
        </span>
        {m.hint && onNotMagazine && (
          // 0.77: the label wraps inside the button on a phone instead of running out of the card
          <button type="button" className="btn btn-small btn-wrap" onClick={onNotMagazine}>
            {t("Not a magazine: back to Books")}
          </button>
        )}
      </div>
    </div>
  );
}
