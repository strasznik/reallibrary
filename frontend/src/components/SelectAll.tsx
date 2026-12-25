// "Select all" and "Select none" of a list with ticks, the same words and places everywhere. ``count``: how many rows
// "all" means (shown when given). Children stand between the two buttons.
import type { ReactNode } from "react";
import { t } from "../i18n";

export default function SelectAll({ count, disabled, onAll, onNone, children }: {
  count?: number;
  disabled?: boolean;
  onAll: () => void;
  onNone: () => void;
  children?: ReactNode;
}) {
  return (
    <>
      <button type="button" className="btn btn-small" disabled={disabled} onClick={onAll} data-testid="select-all">
        {count === undefined ? t("Select all") : t("Select all ({n})", { n: count })}
      </button>
      {children}
      <button type="button" className="btn btn-small" disabled={disabled} onClick={onNone} data-testid="select-none">
        {t("Select none")}
      </button>
    </>
  );
}
