// A long list in an admin, tool or review panel, folded until opened: a <details> with the count in its summary.
// Lists of up to FOLD_AT rows are shown open (no fold). The rows are rendered only while the fold is open, so a
// list of thousands costs nothing until asked for. Action buttons (select all, apply all) belong OUTSIDE the fold,
// so they work without opening it. Logic in ../foldedList.ts (scripts/test-folded-list.mjs).
import { useRef, useState, type ReactNode } from "react";
import { t } from "../i18n";
import { FOLD_AT, keepsFold, rememberedOpen, rememberOpen, startsOpen, type FoldStore } from "../foldedList";
import { cx } from "../util";

function session(): FoldStore | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

export default function FoldedList({
  count,
  summary,
  id,
  defaultOpen,
  at = FOLD_AT,
  className,
  children,
}: {
  /** rows of the list (the true total when only part of it is loaded or shown) */
  count: number;
  /** the summary line, already translated; default "Show the list ({n})" */
  summary?: ReactNode;
  /** remembers open / closed in this tab under this name (unique per panel) */
  id?: string;
  /** starts open: the list appears only after the user's click ("Show", "Show proposals"), which was the opening;
   *  still foldable after. Lists that are there without a click start closed. */
  defaultOpen?: boolean;
  /** shown open up to this many rows */
  at?: number;
  className?: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(() => startsOpen(defaultOpen, rememberedOpen(session(), id)));
  // a fold once shown stays a fold (see keepsFold), so the rows never remount under the user's finger
  const folded = useRef(false);
  folded.current = keepsFold(folded.current, count, at);
  if (!folded.current) return <>{children}</>;
  return (
    <details
      className={cx("folded-list", className)}
      open={open}
      onToggle={(e) => {
        const now = e.currentTarget.open;
        if (now === open) return;
        setOpen(now);
        rememberOpen(session(), id, now);
      }}
    >
      <summary>{summary ?? t("Show the list ({n})", { n: count })}</summary>
      {open && <div className="folded-list-body">{children}</div>}
    </details>
  );
}
