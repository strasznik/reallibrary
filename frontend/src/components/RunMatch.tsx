// The run matcher's answer on a Dump card (backend services/run_match.py). A series is a run: the card shows the
// run the file was decided for with the reasons, or "uncertain" with the candidates in the matcher's order (the
// user picks one, or types a start year for a run the library has no series of), and what speaks against the run
// it is about to be filed into.
import { AlertTriangle, GitBranch, HelpCircle } from "lucide-react";
import { serverText, type DumpItem } from "../api";
import { t } from "../i18n";
import { cx } from "../util";

export type RunMatch = NonNullable<DumpItem["match"]>;

/** "Example Hero (2011) · 36" */
export function runLabel(c: { name: string; year: number | null; count?: number }): string {
  const name = c.year ? `${c.name} (${c.year})` : c.name;
  return c.count ? `${name} · ${c.count}` : name;
}

/** The files of an accept that wait for the user's pick, and those that cannot belong to their target run. */
export function runGate(items: DumpItem[]): { waiting: DumpItem[]; impossible: DumpItem[] } {
  return {
    waiting: items.filter((i) => i.match?.uncertain),
    impossible: items.filter((i) => !i.match?.uncertain && i.match?.check?.level === "impossible"),
  };
}

export default function RunMatchLine({ item, onChoose }: { item: DumpItem; onChoose: (choice: string) => void }) {
  const m = item.match;
  if (!m) return null;
  const reasons = m.reasons.map((r) => serverText(r)).join("; ");
  const check = m.check;
  return (
    <div className="run-match small" data-testid="run-match" data-state={m.uncertain ? "uncertain" : m.target ? "decided" : "plain"}>
      {m.uncertain ? (
        <div className="run-uncertain">
          <div className="strong">
            <HelpCircle size={14} /> {t("Uncertain which run this belongs to: choose")}
          </div>
          <div className="muted">{reasons}</div>
          <div className="row gap-s wrap run-candidates">
            {m.candidates.map((c) => (
              <button key={c.choice} type="button" className="btn btn-small" onClick={() => onChoose(c.choice)} data-testid="run-candidate">
                {c.series_id ? runLabel(c) : t("new: {name}", { name: runLabel(c) })}
              </button>
            ))}
          </div>
          <div className="muted">{t("Another run: type its start year in \"Start year\" above.")}</div>
        </div>
      ) : m.target ? (
        <div className="run-decided">
          <GitBranch size={14} /> {m.target.new ? t("New series (a run the library has none of):") : t("Run:")}{" "}
          <span className="strong">{runLabel(m.target)}</span>
          {m.choice ? <span className="muted"> · {t("your choice")}</span> : reasons ? <span className="muted"> · {reasons}</span> : null}
          {m.line && <div className="muted">{t("Kept as its line name: {name}", { name: m.line })}</div>}
          {m.choice && (
            <button type="button" className="btn btn-small btn-ghost" onClick={() => onChoose("")}>
              {t("Choose again")}
            </button>
          )}
        </div>
      ) : null}
      {check && !m.uncertain && (
        <div className={cx("run-check", check.level === "impossible" && "run-check-impossible")} data-testid="run-check">
          <AlertTriangle size={14} />{" "}
          {check.level === "impossible"
            ? t("It cannot belong to {series}:", { series: check.series ? runLabel({ name: check.series, year: check.year }) : t("that run") })
            : t("Check the run ({series}):", { series: check.series ? runLabel({ name: check.series, year: check.year }) : t("that run") })}{" "}
          {check.reasons.map((r) => serverText(r)).join("; ")}
        </div>
      )}
    </div>
  );
}
