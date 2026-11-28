import { Award } from "lucide-react";
import { t } from "../i18n";

/** 0.43: what the server says about versions of one book (services/quality.py; stored data only). */
export interface VersionMarks {
  best?: boolean;
  lower_quality?: boolean;
  /** why the best one wins: "Most pages", "2560×3900", "Digital", "Digital (F)", "Largest file", ... */
  quality_reason?: string[] | null;
}

function reasonText(parts: string[] | null | undefined): string {
  return (parts ?? [])
    .map((p) => (p.endsWith(" (F)") ? `${t(p.slice(0, -4))} (F)` : t(p)))
    .join(" · ");
}

/**
 * "Best" on the version to keep, "Lower quality" (dimmed) on one that is clearly worse (fewer pages, smaller pages
 * or a weaker source; not on a tie or a mere size difference). Nothing for a file that has no other version.
 */
export default function BestVersion({ marks }: { marks: VersionMarks }) {
  if (marks.best) {
    const why = reasonText(marks.quality_reason);
    return (
      <span className="fmt fmt-best" title={why ? t("Best version: {why}", { why }) : t("Best version")}>
        <Award size={12} /> {t("Best")}
      </span>
    );
  }
  if (marks.lower_quality) {
    return (
      <span className="fmt fmt-lower" title={t("Another file of this book is better: more pages, sharper pages or a better source")}>
        {t("Lower quality")}
      </span>
    );
  }
  return null;
}
