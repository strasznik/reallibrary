import { useQuery } from "@tanstack/react-query";
import { BookOpen, CircleCheck, ListChecks, LoaderCircle } from "lucide-react";
import { useState } from "react";
import { Link, useParams } from "react-router";
import { api, ApiError, type ArcDetail, type ArcMissing, type ArcSummary } from "../api";
import { ComicCard, Cover, Empty, Grid, LoadFailed } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import { cx, dateTime, seriesLabel } from "../util";
import { t, tn } from "../i18n";
import { useCapability } from "../components/useCapability";

/** Reading lists = story arcs collected from ComicVine matches. */
export default function ArcsPage() {
  const { data, isLoading, error, refetch, isFetching } = useQuery({ queryKey: ["arcs"], queryFn: () => api.get<ArcSummary[]>("/arcs") });

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>{t("Reading lists")}</h1>
          <div className="muted">{t("Story arcs across your series, in reading order.")}</div>
        </div>
      </div>
      {isLoading ? (
        <div className="page-loading" />
      ) : error && !data ? (
        <LoadError error={error} onRetry={refetch} busy={isFetching} />
      ) : !data?.length ? (
        <Empty>{t("Story arcs come from ComicVine matching. Match some comics first.")}</Empty>
      ) : (
        <Grid>
          {data.map((arc) => (
            <ArcCard key={arc.id} arc={arc} />
          ))}
        </Grid>
      )}
    </div>
  );
}

function ArcCard({ arc }: { arc: ArcSummary }) {
  const done = arc.count > 0 && arc.read_count === arc.count;
  return (
    <Link to={`/arcs/${arc.id}`} className={cx("card", done && "is-read")}>
      <div className="card-cover stack">
        <Cover src={arc.cover_url} alt={arc.name} />
        <span className="count-pill">{arc.count}</span>
        {done && (
          <span className="read-check" title={t("Whole list read")}>
            <CircleCheck size={20} />
          </span>
        )}
        {arc.read_count > 0 && !done && (
          <div className="progress-line">
            <div style={{ width: `${(arc.read_count / arc.count) * 100}%` }} />
          </div>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={arc.name}>
          {arc.name}
        </div>
        <div className="card-sub">
          {tn(arc.count, "{n} issue", "{n} issues")}
          {arc.read_count > 0 && ` · ${t("{n} read", { n: arc.read_count })}`}
        </div>
        {arc.series.length > 0 && (
          <div className="card-note" title={arc.series.join(", ")}>
            {arc.series.join(", ")}
          </div>
        )}
      </div>
    </Link>
  );
}

export function ArcPage() {
  const { id } = useParams();
  const { data: arc, isLoading, error } = useQuery({
    queryKey: ["arc", id],
    queryFn: () => api.get<ArcDetail>(`/arcs/${id}`),
  });

  if (!arc && !isLoading && error) return <div className="page"><LoadFailed error={error} /></div>; // e.g. 404: an old link
  if (isLoading || !arc) return <div className="page-loading" />;

  const next = arc.comics.find((c) => c.id === arc.next_comic_id);
  const started = !!next?.progress && next.progress.page > 0;
  const series = Array.from(new Set(arc.comics.map((c) => seriesLabel(c))));

  return (
    <div className="page">
      <div className="crumbs">
        <Link to="/arcs">{t("Reading lists")}</Link>
      </div>
      <div className="detail-head">
        <Cover src={arc.comics[0]?.cover_url ?? null} alt={arc.name} className="detail-cover" />
        <div className="detail-info">
          <div className="eyebrow">{t("Reading list")}</div>
          <h1>{arc.name}</h1>
          <div className="muted">
            {[tn(arc.count, "{n} issue", "{n} issues"), t("{n} read", { n: arc.read_count }), series.join(", ")].filter(Boolean).join(" · ")}
          </div>
          <div className="meter">
            <div style={{ width: `${(arc.read_count / Math.max(1, arc.count)) * 100}%` }} />
          </div>
          <div className="row gap wrap">
            {next ? (
              <Link to={`/read/${next.id}`} className="btn btn-primary">
                <BookOpen size={16} /> {started ? t("Continue") : arc.read_count ? t("Read next") : t("Start reading")}
              </Link>
            ) : (
              arc.count > 0 && (
                <span className="fmt fmt-read">
                  <CircleCheck size={12} /> {t("Whole list read")}
                </span>
              )
            )}
          </div>
          <MissingPanel arcId={arc.id} />
        </div>
      </div>

      {arc.comics.length === 0 ? (
        <Empty>{t("None of the issues in this arc are in your library.")}</Empty>
      ) : (
        <Grid>
          {arc.comics.map((c, i) => (
            <ComicCard
              key={c.id}
              comic={c}
              highlight={c.id === arc.next_comic_id ? t("Next") : undefined}
              note={t("Part {n} of {total}", { n: i + 1, total: arc.comics.length })}
            />
          ))}
        </Grid>
      )}
      <p className="muted small mt">{t("The order comes from ComicVine. “Next” is the first unread part after the last one you finished.")}</p>
    </div>
  );
}

/** Compares the arc with ComicVine's issue list — on demand, it costs API requests. */
function MissingPanel({ arcId }: { arcId: number }) {
  const cvCap = useCapability("comicvine");
  const [data, setData] = useState<ArcMissing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [checkedAt, setCheckedAt] = useState<string | null>(null);

  const check = async () => {
    setBusy(true);
    setError(null);
    try {
      setData(await api.get<ArcMissing>(`/arcs/${arcId}/missing`));
      setCheckedAt(new Date().toISOString());
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("Error"));
    } finally {
      setBusy(false);
    }
  };

  const issues = data?.issues ?? [];
  const missing = issues.filter((i) => !i.owned);
  if (!cvCap.show) return null; // the panel is the ComicVine check (capabilities.ts)
  return (
    <div className="panel">
      <div className="row gap wrap center-v">
        <div className="panel-title grow" style={{ margin: 0 }}>
          {t("Missing issues")}
        </div>
        <button className="btn btn-small" onClick={check} disabled={busy || cvCap.disabled} title={cvCap.hint || undefined}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <ListChecks size={14} />} {t("Check ComicVine")}
        </button>
      </div>
      {!data && !error && !busy && <div className="muted small mt">{t("Compares this list with ComicVine to find the issues you do not have yet.")}</div>}
      {error && <div className="warn-text small mt">{error}</div>}
      {data?.status === "unmatched" && <div className="muted small mt">{t("This arc is not linked to ComicVine")}</div>}
      {data?.status === "error" && <div className="warn-text small mt">{data.message ?? t("ComicVine error")}</div>}
      {data?.status === "ok" && (
        <div className="mt">
          <div className="small">
            {t("ComicVine lists {total} issues, you have {owned}.", { total: data.total ?? issues.length, owned: data.owned ?? issues.length - missing.length })}
          </div>
          {missing.length === 0 ? (
            <div className="ok-text small">{t("You have every issue in this arc.")}</div>
          ) : (
            <ul className="release-list arc-issues">
              {issues.map((i) => (
                <li key={i.id} className={cx(i.owned && "owned")}>
                  {i.owned ? <CircleCheck size={14} className="ok-text" aria-label={t("Owned")} /> : <span className="arc-gap" aria-hidden />}{" "}
                  {i.url ? (
                    <a href={i.url} target="_blank" rel="noreferrer noopener">
                      {i.series} #{i.number}
                    </a>
                  ) : (
                    <span>
                      {i.series} #{i.number}
                    </span>
                  )}
                  {i.name && <span> {i.name}</span>} <span className="muted">{i.date ?? ""}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {data && checkedAt && <div className="muted small mt">{t("Checked {when}", { when: dateTime(checkedAt) })}</div>}
    </div>
  );
}
