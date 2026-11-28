import type { CoverCompare } from "../api";
import { t } from "../i18n";
import type { PageFacts } from "../bookPages";
import { bytes, cx, pagesLabel } from "../util";

interface Side extends PageFacts {
  cover_url?: string;
  file_size: number;
  page_count: number;
}

/** "12 MB · 24 pages"; an e-book: its estimated pages or chapters, or the size alone */
const facts = (side: Side) => [bytes(side.file_size), pagesLabel(side)].filter(Boolean).join(" · ");

const LABELS: Record<CoverCompare["verdict"], string> = {
  identical: "identical file",
  similar: "covers similar",
  different: "covers different",
  unknown: "no comparison",
};

/**
 * 0.64: a Dump file next to a library issue of its name and number: both small covers (lazy), the library
 * copy's size and pages next to this file's, and whether the covers look alike by their stored perceptual hashes
 * ("no comparison" when a hash is missing; the tooltip gives the distance in bits).
 */
export default function TwinCompare({ mine, twin, covers, sizes = true }: { mine: Side; twin: Side; covers?: CoverCompare; sizes?: boolean }) {
  const verdict = covers?.verdict ?? "unknown";
  const title =
    covers?.distance != null ? t("Cover difference: {n} of 64 bits (up to 10: similar)", { n: covers.distance }) : undefined;
  return (
    <span className="twin-compare">
      <span className="twin-covers">
        {mine.cover_url && <img src={mine.cover_url} alt={t("This file")} title={t("This file")} loading="lazy" decoding="async" />}
        {twin.cover_url && <img src={twin.cover_url} alt={t("In library")} title={t("In library")} loading="lazy" decoding="async" />}
      </span>
      <span className="twin-text">
        {sizes && (
          <span>
            {t("in library")}: {facts(twin)} | {t("this file")}: {facts(mine)}
          </span>
        )}
        <span className={cx("badge", verdict === "identical" || verdict === "similar" ? "badge-ok" : verdict === "different" ? "badge-warn" : "")} title={title}>
          {t(LABELS[verdict])}
        </span>
      </span>
    </span>
  );
}
