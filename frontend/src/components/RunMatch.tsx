// The run matcher's answer on a Dump card (backend services/run_match.py). A series is a run: the card shows the
// run the file was decided for with the reasons, or "uncertain" with the candidates in the matcher's order (the
// user picks one, or types a start year for a run the library has no series of), and what speaks against the run
// it is about to be filed into. A run only its collected list names (a book called after its story) is offered with one
// click when the list alone is not sure enough. Each candidate series opens to show its files (GET /dump/run-files/{id}), and a
// candidate holding volumes named like the file ("Omnibus v01–v04") says so on its chip.
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, ChevronDown, ChevronUp, GitBranch, HelpCircle } from "lucide-react";
import { api, serverText, type DumpItem } from "../api";
import { t } from "../i18n";
import { cx, formatLabel } from "../util";

type RunFiles = {
  series_id: number;
  name: string;
  year: number | null;
  total: number;
  files: { id: number; format: string; number: string | null; year: number | null; language: string | null; special: boolean; file_name: string }[];
};

/** The files of one candidate series, loaded when it is opened. */
function RunFilesList({ seriesId }: { seriesId: number }) {
  const { data, isLoading, isError } = useQuery({
    queryKey: ["dump-run-files", seriesId],
    queryFn: () => api.get<RunFiles>(`/dump/run-files/${seriesId}`),
    staleTime: 60_000,
  });
  if (isLoading) return <div className="muted">{t("Loading…")}</div>;
  if (isError || !data) return <div className="muted">{t("Could not load the files of this series")}</div>;
  return (
    <div className="run-files" data-testid="run-files">
      <a href={`/series/${data.series_id}`} target="_blank" rel="noreferrer" className="strong">
        {runLabel({ name: data.name, year: data.year, count: data.total })}
      </a>
      <ul>
        {data.files.map((f) => (
          <li key={f.id}>
            <span className={cx("badge", `fmt-${f.format}`)}>{f.special ? t("Special") : formatLabel(f.format as never)}</span>{" "}
            {f.number ? <span className="strong">#{f.number}</span> : null} {f.year ? <span className="muted">({f.year})</span> : null}{" "}
            <span className="break">{f.file_name}</span>
          </li>
        ))}
      </ul>
      {data.total > data.files.length && <div className="muted">{t("and {n} more", { n: data.total - data.files.length })}</div>}
    </div>
  );
}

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
  const [open, setOpen] = useState<number | null>(null);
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
              <span key={c.choice} className={cx("run-candidate", c.same_name && "run-candidate-named")}>
                <button type="button" className="btn btn-small" onClick={() => onChoose(c.choice)} data-testid="run-candidate">
                  {c.series_id ? runLabel(c) : t("new: {name}", { name: runLabel(c) })}
                  {c.same_name && (
                    <span className="run-same-name small">{t("holds {volumes} of this name", { volumes: c.same_name })}</span>
                  )}
                </button>
                {c.series_id != null && (
                  <button
                    type="button"
                    className="btn btn-small btn-ghost"
                    aria-expanded={open === c.series_id}
                    aria-label={open === c.series_id ? t("Hide its files") : t("Show its files")}
                    title={open === c.series_id ? t("Hide its files") : t("Show its files")}
                    onClick={() => setOpen(open === c.series_id ? null : c.series_id)}
                    data-testid="run-candidate-files"
                  >
                    {open === c.series_id ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                  </button>
                )}
              </span>
            ))}
          </div>
          {open != null && m.candidates.some((c) => c.series_id === open) && <RunFilesList seriesId={open} />}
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
      {m.contents && !m.choice && (
        <div className="run-contents" data-testid="run-contents">
          <BookOpen size={14} /> {t("By its collected list:")}{" "}
          <span className="strong">{m.contents.new ? t("new: {name}", { name: runLabel(m.contents) }) : runLabel(m.contents)}</span>
          <span className="muted"> · {m.contents.reasons.map((r) => serverText(r)).join("; ")}</span>{" "}
          <button type="button" className="btn btn-small" onClick={() => onChoose(m.contents!.choice)} data-testid="run-contents-pick">
            {t("File it there")}
          </button>
        </div>
      )}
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
