import { Link } from "react-router";
import type { SeriesBrief } from "../api";
import { t } from "../i18n";
import { cx } from "../util";

export type { SeriesBrief };

export const seriesName = (s: { name: string; year: number | null }) => (s.year ? `${s.name} (${s.year})` : s.name);

/** "Matt Fraction, +2" (the full list in the tooltip) */
export function Authors({ main, all, className }: { main?: string[]; all?: string[]; className?: string }) {
  if (!main?.length) return null;
  const rest = Math.max(0, (all?.length ?? main.length) - main.length);
  return (
    <span className={cx("sr-authors", className)} title={(all?.length ? all : main).join(", ")}>
      {main.join(", ")}
      {rest > 0 ? `, ${t("+{n}", { n: rest })}` : ""}
    </span>
  );
}

/** " · #id · N comics · authors · CV · pinned · year locked": the part after the name. On a phone the ComicVine
 *  volume and the marks are left out and the authors are cut short (styles.css .series-meta). */
export function SeriesMeta({ s, marks = true }: { s: SeriesBrief; marks?: boolean }) {
  const count = s.comics ?? s.count;
  return (
    <span className="series-meta muted small">
      {" · "}
      <span className="sr-id">#{s.id}</span>
      {count != null && <> · {count === 1 ? t("1 item") : t("{n} items", { n: count })}</>}
      {s.authors?.length ? (
        <>
          {" · "}
          <Authors main={s.authors} all={s.authors_all} />
        </>
      ) : null}
      {marks && s.cv_volume_id ? (
        <span className="sr-cv" title={t("ComicVine volume {id}", { id: s.cv_volume_id })}>
          {" · "}CV {s.cv_volume_id}
        </span>
      ) : null}
      {marks && s.name_locked ? <span className="sr-mark">{t("pinned")}</span> : null}
      {marks && s.year_locked ? (
        <span className="sr-mark" title={s.year_locked_by === "rule" ? t("Start year set by the run rule") : t("Start year set by you")}>
          {s.year_locked_by === "rule" ? t("year locked by the rule") : t("year locked")}
        </span>
      ) : null}
    </span>
  );
}

/** "Name (start year) · #id · N comics · authors …", the name a link to the series unless ``link`` is false. */
export default function SeriesRef({ s, link = true, marks = true, className }: { s: SeriesBrief; link?: boolean; marks?: boolean; className?: string }) {
  return (
    <span className={cx("series-ref", className)}>
      {link ? (
        <Link to={`/series/${s.id}`} className="strong">
          {seriesName(s)}
        </Link>
      ) : (
        <span className="strong">{seriesName(s)}</span>
      )}
      <SeriesMeta s={s} marks={marks} />
    </span>
  );
}
