// 0.66: the run info also says when the collected issues came out. A run of collected editions
// starts with its first edition (TPB Vol 1-8 of 2008-2010: 2008); when the issues it collects came out (the AI split's
// year, "1995"), the AI's name of the run and what it collects are information only (services/run_info.py).
import { t } from "../i18n";

export interface RunInfo {
  issues_from: number;
  name?: string | null;
  collects?: string | null;
  source?: string | null;
}

/** "Collects issues from 1995–… (Star Wardens (1995)) — #80-…" as one small line. */
export default function RunInfoLine({ info, className }: { info?: RunInfo | null; className?: string }) {
  if (!info?.issues_from) return null;
  return (
    <div className={className ?? "small muted run-info"}>
      {t("Collects issues from {year}–…", { year: info.issues_from })}
      {info.name && ` (${info.name})`}
      {info.collects && <span> — {info.collects}</span>}
    </div>
  );
}
