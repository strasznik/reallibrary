import { useQuery } from "@tanstack/react-query";
import { CalendarClock, ExternalLink, LoaderCircle, Search } from "lucide-react";
import { useState } from "react";
import { api, ApiError, type LibraryKind, type Releases, type SearchLink } from "../api";
import { t } from "../i18n";
import { useCapability } from "./useCapability";
import { dateTime } from "../util";

export function useSearchLinks() {
  return useQuery({ queryKey: ["search-links"], queryFn: () => api.get<SearchLink[]>("/search-links"), staleTime: 300_000 });
}

/** The engine for one-click searches (missing volumes): the main one when it fits this kind, else the first that fits. */
/** 0.29: ComicVine does not catalogue books, so no ComicVine link is ever offered for them. */
export const isComicVineLink = (l: SearchLink) => /comicvine/i.test(l.url) || /comicvine/i.test(l.name);

const fitsKind = (l: SearchLink, kind?: LibraryKind | null) =>
  (!kind || l.kind === "all" || l.kind === kind) && !(kind === "book" && isComicVineLink(l));

export function mainSearchLink(links: SearchLink[] | undefined, kind?: LibraryKind | null): SearchLink | null {
  const fits = (links ?? []).filter((l) => fitsKind(l, kind));
  return fits.find((l) => l.main) ?? fits[0] ?? null;
}

export function searchUrl(link: SearchLink, query: string): string {
  return link.url.replace("{query}", encodeURIComponent(query.trim()));
}

/** "Search on …" buttons — plain links opening the configured site in a new tab. */
export function SearchLinks({ query, kind, label }: { query: string; kind?: LibraryKind | null; label?: string }) {
  const { data: links } = useSearchLinks();
  const visible = (links ?? []).filter((l) => fitsKind(l, kind));
  if (!visible.length || !query.trim()) return null;
  return (
    <div className="row gap-s wrap center-v">
      <span className="muted small">{label ?? t("Search on")}:</span>
      {visible.map((l) => (
        <a key={l.name + l.url} className="btn btn-small" href={searchUrl(l, query)} target="_blank" rel="noreferrer noopener">
          {l.name} <ExternalLink size={12} />
        </a>
      ))}
    </div>
  );
}

/** Compares owned issues with ComicVine's list for the series' volume(s). */
export function ReleasesPanel({ seriesId, onNewest }: { seriesId: number; onNewest?: (number: string) => void }) {
  const cvCap = useCapability("comicvine");
  const [data, setData] = useState<Releases | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [showMissing, setShowMissing] = useState(false);
  const [checkedAt, setCheckedAt] = useState<string | null>(null);

  const check = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await api.get<Releases>(`/series/${seriesId}/releases`);
      setData(res);
      setCheckedAt(new Date().toISOString());
      const first = res.volumes.flatMap((v) => v.newer)[0];
      if (first?.number) onNewest?.(first.number);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("Error"));
    } finally {
      setBusy(false);
    }
  };

  if (!cvCap.show) return null; // the panel is the ComicVine check (capabilities.ts)
  return (
    <div className="panel">
      <div className="row gap wrap center-v">
        <div className="panel-title grow" style={{ margin: 0 }}>
          {t("New issues")}
        </div>
        <button className="btn btn-small" onClick={check} disabled={busy || cvCap.disabled} title={cvCap.hint || undefined}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <CalendarClock size={14} />} {t("Check ComicVine")}
        </button>
      </div>
      {error && <div className="warn-text small mt">{error}</div>}
      {data?.status === "unmatched" && (
        <div className="muted small mt">{t("This series is not matched with ComicVine yet — use “Match on ComicVine” first.")}</div>
      )}
      {data?.volumes.map((v) => (
        <div key={v.volume_id} className="mt">
          <div className="small">
            <b>{v.name}</b> {v.start_year && `(${v.start_year})`} —{" "}
            {t("ComicVine lists {total} issues, you have {owned}.", { total: v.count_of_issues, owned: v.owned_issues })}
            {v.last_issue?.number && <> {t("Latest: #{n}", { n: v.last_issue.number })} {v.last_issue.date && `(${v.last_issue.date})`}.</>}
            {v.url && (
              <>
                {" "}
                <a href={v.url} target="_blank" rel="noreferrer noopener">
                  ComicVine <ExternalLink size={11} />
                </a>
              </>
            )}
          </div>
          {v.collected_only && <div className="muted small">{t("You only have collected editions of this series — compare the list on ComicVine.")}</div>}
          {!v.collected_only && v.newer.length === 0 && <div className="ok-text small">{t("You are up to date.")}</div>}
          {v.newer.length > 0 && (
            <ul className="release-list">
              {v.newer.map((i) => (
                <li key={i.id}>
                  <a href={i.url ?? undefined} target="_blank" rel="noreferrer noopener">
                    #{i.number}
                  </a>{" "}
                  {i.name && <span>{i.name}</span>} <span className="muted">{i.date ?? ""}</span>{" "}
                  {i.upcoming && <span className="fmt">{t("upcoming")}</span>}
                </li>
              ))}
            </ul>
          )}
          {v.missing.length > 0 && (
            <button className="btn btn-ghost btn-small" onClick={() => setShowMissing(!showMissing)}>
              {t("Gaps in your collection: {n}", { n: v.missing.length })}
            </button>
          )}
          {showMissing && v.missing.length > 0 && (
            <div className="small muted">{v.missing.map((i) => `#${i.number}`).join(", ")}</div>
          )}
        </div>
      ))}
      {data && checkedAt && <div className="muted small mt">{t("Checked {when}", { when: dateTime(checkedAt) })}</div>}
    </div>
  );
}

/** Free-text box: searches the library, or opens a configured site in a new tab. */
export function QuickSearch({ onLibrarySearch }: { onLibrarySearch: (q: string) => void }) {
  const [q, setQ] = useState("");
  const { data: links } = useSearchLinks();
  return (
    <form
      className="quick-search"
      data-tour="search"
      onSubmit={(e) => {
        e.preventDefault();
        onLibrarySearch(q.trim());
      }}
    >
      <div className="search grow">
        <Search size={16} />
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("Search the library…")} />
      </div>
      <button className="btn btn-primary" disabled={!q.trim()}>
        {t("Search library")}
      </button>
      {(links ?? []).map((l) => (
        <a
          key={l.name + l.url}
          className={`btn${q.trim() ? "" : " disabled-link"}`}
          href={q.trim() ? searchUrl(l, q) : undefined}
          target="_blank"
          rel="noreferrer noopener"
          aria-disabled={!q.trim()}
        >
          {l.name} <ExternalLink size={12} />
        </a>
      ))}
    </form>
  );
}
