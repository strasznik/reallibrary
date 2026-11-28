import { Sparkles, TriangleAlert } from "lucide-react";
import type { RunCheckNeed } from "../api";
import { t, tn } from "../i18n";
import { cx } from "../util";
import WebSources from "./WebSources";

/** 0.50 item A: why a frame needs the AI's run check (services/run_check.need_reason) */
const REASONS: Record<string, string> = {
  order: "a lower volume dated much later",
  spread: "books of years far apart",
  unnumbered: "unnumbered books",
  titles: "titles that suggest different runs",
  ai_years: "years only the AI gave, none in the file names",
};

/** 0.64: reasons only the user settles (services/run_check.OWNER_REASONS): no background AI check asks about them */
export const OWNER_REASONS = ["ai_years"];
export const ownerOnly = (reasons: string[] | undefined): boolean =>
  !!reasons?.length && reasons.every((r) => OWNER_REASONS.includes(r));

/**
 * 0.50 item A (confirm such a frame with the AI before it is filed as a series): the AI + web answer whether a Dump
 * frame is one series run. "AI: one run" / "AI: N runs" with the pages it found; a split shows as the AI split
 * proposal below it (one click). A frame that needs the check and has none says so: accepting it asks first.
 */
export default function RunCheckBadge({ info, available }: { info?: RunCheckNeed; available: boolean }) {
  if (!info) return null;
  const c = info.check;
  if (!c || c.status === "failed") {
    const owner = ownerOnly(info.reasons ?? (info.needed ? [info.needed] : []));
    if (!info.needed || (!available && !owner)) return null;
    if (owner) {
      // 0.64: the AI's years cannot place this frame in a run: the user picks its start year
      return (
        <div className="run-check run-check-none small">
          <span className="badge badge-warn">
            <TriangleAlert size={12} /> {t("run unclear")}
          </span>{" "}
          {t("Which run is this? Set the Start year, or ask AI Assist.")} <span className="muted">({t(REASONS.ai_years)})</span>
        </div>
      );
    }
    const why = (info.reasons ?? [info.needed]).map((r) =>
      r === "writers" && info.writers?.length ? t("different writers: {groups}", { groups: info.writers.join(" / ") }) : t(REASONS[r] ?? r),
    );
    return (
      <div className="run-check run-check-none small">
        <span className="badge badge-warn">
          <TriangleAlert size={12} /> {t("to be checked by the AI")}
        </span>{" "}
        {t("Is this one series run?")} <span className="muted">({why.join("; ")})</span>
      </div>
    );
  }
  if (c.status === "pending") {
    return (
      <div className="run-check small muted">
        <Sparkles size={14} /> {t("The AI is checking whether this is one series run…")}
      </div>
    );
  }
  const label =
    c.verdict === "several"
      ? tn(c.runs, "AI: 1 run", "AI: {n} runs")
      : c.verdict === "one"
        ? t("AI: one run")
        : t("AI: not sure whether this is one run");
  return (
    <div className={cx("run-check small", c.verdict === "several" && "run-check-split")}>
      <span className={cx("badge", c.verdict === "several" ? "badge-warn" : "badge-ok")} title={c.notes ?? undefined}>
        <Sparkles size={12} /> {label}
      </span>
      {c.sources.length > 0 && <WebSources sources={c.sources} />}
      {c.verdict === "several" && <span className="muted"> {t("The split is proposed below; nothing changes until you split.")}</span>}
      {c.notes && c.verdict !== "several" && <span className="muted"> {c.notes}</span>}
    </div>
  );
}
