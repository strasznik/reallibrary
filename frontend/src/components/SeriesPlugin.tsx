import { ExternalLink, LoaderCircle, Search } from "lucide-react";
import { useState } from "react";
import { api, ApiError, type Format, type SeriesDetail } from "../api";
import { t } from "../i18n";
import { formatLabel } from "../util";

interface Result {
  partial: boolean;
  matches: { title: string; url: string; format: Format; first: number; last: number; next: boolean; year: number | null }[];
}

export function SeriesPlugin({ seriesId, plugin, kind }: {
  kind: SeriesDetail["library_kind"];
  seriesId: number;
  plugin: NonNullable<SeriesDetail["series_plugins"]>[number];
}) {
  const [result, setResult] = useState<Result>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function check() {
    setBusy(true);
    setError("");
    setResult(undefined);
    try {
      setResult(await api.post<Result>(`/series/${seriesId}/plugins/${plugin.id}`));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t("Series lookup failed"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel" aria-label={plugin.name}>
      <div className="row gap wrap center-v">
        <div className="grow">
          <strong>{t("Missing and upcoming numbers")}</strong>
          <div className="muted small">{plugin.site}</div>
        </div>
        <button className="btn btn-small" onClick={check} disabled={busy}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />}
          {t("Check {site}", { site: plugin.name })}
        </button>
      </div>
      <div role="status" className="small">
        {busy && t("Checking the catalogue…")}
        {error && <div className="warn-text mt">{error}</div>}
        {result && (
          <>
            <div className="mt">{result.matches.length
              ? t("Possible matches ({n}). Open a listing to verify the edition.", { n: result.matches.length })
              : t("No matching listings found.")}</div>
            {result.partial && <div className="muted">{t("Only part of the catalogue was checked.")}</div>}
          </>
        )}
      </div>
      {result && result.matches.length > 0 && (
        <ul className="release-list" style={{ overflowWrap: "anywhere" }}>
          {result.matches.map((m, i) => (
            <li key={i}>
              <b>{m.next ? t("Next in sequence") : t("Missing from collection")}</b>
              {" · "}{formatLabel(m.format, kind)} {m.first}{m.last !== m.first && `–${m.last}`}
              {m.year && ` (${m.year})`}{" · "}
              <a href={m.url} target="_blank" rel="noopener noreferrer">{m.title} <ExternalLink size={12} /></a>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
