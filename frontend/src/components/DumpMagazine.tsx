// magazine proposals on the Dump page (backend services/magazines.py): a chip on the card and,
// for a proposal made from the file's name only, a note with "Not a magazine" (back to Books). A name that only looks
// like an issue's gets the chip "Magazine?" and the question "It is a magazine" (MagazineAsk).
import { Newspaper, Star } from "lucide-react";
import type { DumpItem } from "../api";
import { issueFacts, magazineMaybe } from "../magazine";
import { t } from "../i18n";
import { cx } from "../util";

/** The chip next to the file name: "Issue 187 · 2018", "Special: <topic>"; "Magazine?" in front for a name hint. */
export function MagazineChip({ item }: { item: Pick<DumpItem, "magazine" | "number" | "year" | "title" | "edited"> }) {
  const f = issueFacts(item);
  const m = item.magazine;
  if (magazineMaybe(item)) {
    return (
      <span className="chip chip-small magazine-chip chip-warn" title={t("Its name looks like a magazine issue's. It stays where the card says until you decide.")}>
        <Newspaper size={12} aria-hidden /> {t("Magazine?")}
      </span>
    );
  }
  if (!f || !m) return null;
  const Icon = f.special ? Star : Newspaper;
  const what = f.special
    ? [f.topic ? t("Special: {topic}", { topic: f.topic }) : t("Special"), f.date]
    : [f.number ? t("Issue {n}", { n: f.number }) : t("Magazine"), f.date];
  return (
    <span
      className={cx("chip chip-small magazine-chip", m.hint && "chip-warn", f.special && "is-special")}
      title={m.hint ? t("Proposed as a magazine issue because of its name: accept it, or send it back to Books") : t("A magazine issue")}
    >
      <Icon size={12} aria-hidden /> {m.hint ? `${t("Magazine?")} · ` : ""}
      {what.filter(Boolean).join(" · ")}
    </span>
  );
}

/** "Numbered issue / special": on a card and on each file of a group. */
export function SpecialSwitch({ item, onSpecial }: { item: Pick<DumpItem, "magazine">; onSpecial: (special: boolean) => void }) {
  const m = item.magazine;
  if (!m) return null;
  return (
    <div className="segmented small" role="radiogroup" aria-label={t("What it is")}>
      {([[false, t("Numbered issue")], [true, t("Special")]] as const).map(([value, label]) => (
        <button key={label} type="button" role="radio" aria-checked={m.special === value} className={cx(m.special === value && "active")}
          onClick={() => m.special !== value && onSpecial(value)}>
          {label}
        </button>
      ))}
    </div>
  );
}

/** A name that looks like an issue's, of a title the app does not know: one click sends the file to Magazines. */
export function MagazineAsk({ item, onMagazine }: { item: Pick<DumpItem, "magazine" | "edited">; onMagazine?: () => void }) {
  if (!onMagazine || !magazineMaybe(item)) return null;
  return (
    <div className="small muted row gap-s center-v wrap">
      <span>{t("The name looks like a magazine issue's.")}</span>
      <button type="button" className="btn btn-small btn-wrap" onClick={onMagazine}>{t("It is a magazine")}</button>
    </div>
  );
}

/** Under the card's fields: why it goes to Magazines, "numbered issue / special", and the way back to Books. */
export function MagazineNote({ item, onNotMagazine, onSpecial }: {
  item: Pick<DumpItem, "magazine">;
  onNotMagazine?: () => void;
  onSpecial?: (special: boolean) => void;
}) {
  const m = item.magazine;
  if (!m) return null;
  return (
    <div className="small muted dump-extras">
      <div className="row gap-s center-v wrap">
        <Newspaper size={14} aria-hidden />
        <span>
          {m.hint && `${t("Looks like a magazine issue (by its name): it goes to Magazines when you accept it.")} `}
          {m.special
            ? t("A magazine special: filed in the magazine's Specials folder, outside the issue numbers.")
            : t("A magazine issue: filed by title, year and issue number.")}
          {m.edition && ` ${t("Edition: {edition}", { edition: m.edition })}`}
          {m.parent && ` ${t("The title reads like a special of “{name}”: choose “Special” to file it there.", { name: m.parent })}`}
        </span>
        {onSpecial && <SpecialSwitch item={item} onSpecial={onSpecial} />}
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
