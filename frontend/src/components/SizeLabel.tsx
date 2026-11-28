import { qualityName, tone } from "../bookVersions";
import { t } from "../i18n";
import { bytes, cx } from "../util";

/**
 * Copies of one book in one format as size options ("High, Medium, Low"): the chip of a copy's
 * size label with its file size. The label is relative: the largest copy of the format is "high", the smallest
 * "low" (backend: book_versions.size_labels); nothing for a single copy or equal sizes.
 */
export default function SizeLabel({ label, size }: { label?: string | null; size?: number | null }) {
  if (!label) return null;
  return (
    <span className={cx("quality-badge", `quality-${tone(label)}`)} title={t("By file size among the copies of this format")}>
      {qualityName(label, t)}
      {size ? ` · ${bytes(size)}` : ""}
    </span>
  );
}
