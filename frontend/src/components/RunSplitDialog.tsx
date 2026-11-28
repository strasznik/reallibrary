import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, ApiError, serverText } from "../api";
import { t } from "../i18n";
import Modal from "./Modal";
import SeriesRef, { Authors, type SeriesBrief } from "./SeriesRef";

/** 0.44 (services/run_split.py): the runs the series' collected editions would split into; "Split" applies it. */
interface RunSplitPlan {
  mixed: boolean;
  pinned: boolean;
  groups: {
    /** "volumes": TPBs/omnibuses (volume number repeated with another year), "issues": single issues (3b) */
    kind: "volumes" | "issues";
    numbers: string | null;
    count: number;
    cv_volume_id: number | null;
    specials?: { id: number; number: string | null; year: number | null }[];
    years?: [number, number];
    year: number;
    language: string | null;
    stays: boolean;
    name: string;
    comic_ids: number[];
    books: { id: number; number: string | null; year: number | null; title: string | null; format: string }[];
    /** 0.45: the series it stays in or goes to (null: a new one) and the run's main authors */
    target?: SeriesBrief | null;
    authors?: string[];
  }[];
}

export default function RunSplitDialog({ seriesId, onClose, onDone }: { seriesId: number; onClose: () => void; onDone: (n: number) => void }) {
  const { data, isError, error: loadError, refetch } = useQuery({ queryKey: ["run-split", seriesId], queryFn: () => api.get<RunSplitPlan>(`/series/${seriesId}/run-split`) });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const apply = async () => {
    if (!data) return;
    setBusy(true);
    try {
      // 0.46: the groups shown here; the server splits only when its plan is still this one (else 409 + a new plan)
      const groups = data.groups.filter((g) => !g.stays).map((g) => g.comic_ids);
      const res = await api.post<{ series: { id: number }[] }>(`/series/${seriesId}/run-split`, { groups });
      onDone(res.series.length);
    } catch (err) {
      setError(err instanceof ApiError ? serverText(err.message) : t("Error"));
      if (err instanceof ApiError && err.status === 409) refetch();
    }
    setBusy(false);
  };
  return (
    <Modal
      title={t("Split by runs")}
      onClose={onClose}
      wide
      footer={
        <>
          <button className="btn" onClick={onClose}>
            {t("Cancel")}
          </button>
          <button className="btn btn-primary" disabled={busy || !data?.mixed} onClick={apply}>
            {t("Split")}
          </button>
        </>
      }
    >
      {isError && !data ? (
        <div className="row gap-s center-v">
          <p className="warn-text small grow">{loadError instanceof ApiError ? serverText(loadError.message) : t("The runs could not be loaded.")}</p>
          <button className="btn btn-small" onClick={() => refetch()}>
            {t("Try again")}
          </button>
        </div>
      ) : !data ? (
        <p className="muted">{t("Loading…")}</p>
      ) : !data.mixed ? (
        <p className="muted">{data.pinned ? t("This series is pinned (you renamed it or set its start year): it is not split") : t("Nothing to split: the collected editions of this series are one run")}</p>
      ) : (
        <>
          <p className="small">
            {t("Runs found by their start year: a #1 again, numbers repeated from other years, another ComicVine volume, or collected editions repeating a volume number with another title. Each run that moves becomes a series of its own; reading progress and tags stay with the comics. “Merge into…” brings them back.")}
          </p>
          <ul className="frame-ai-files run-list">
            {data.groups.map((g, i) => (
              <li key={i} className="small">
                {g.target ? <SeriesRef s={g.target} /> : <span className="strong">{`${g.name} (${g.year})`}</span>}{" "}
                <span className="muted">
                  — {g.stays ? t("stays in this series") : g.target ? t("goes to this series") : t("becomes its own series")}
                </span>
                {g.authors?.length ? (
                  <span className="muted">
                    {" · "}
                    <Authors main={g.authors} />
                  </span>
                ) : null}
                <div>
                  {g.kind === "issues"
                    ? t("{n} single issues, #{numbers}", { n: g.count, numbers: g.numbers ?? "—" })
                    : t("{n} collected editions, vol. {numbers}", { n: g.count, numbers: g.numbers ?? "—" })}
                  {g.years && g.years[0] !== g.years[1] ? ` · ${g.years[0]}–${g.years[1]}` : ""}
                  {g.cv_volume_id ? ` · ${t("ComicVine volume {id}", { id: g.cv_volume_id })}` : ""}
                  {g.specials?.length ? ` · ${t("+ {n} specials", { n: g.specials.length })}` : ""}
                </div>
                {g.kind === "volumes" && (
                  <div className="muted">
                    {g.books.map((b) => [b.number ? `v${b.number}` : null, b.title, b.year ? `(${b.year})` : null].filter(Boolean).join(" ")).join("; ")}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      {error && <p className="warn-text small">{error}</p>}
    </Modal>
  );
}
