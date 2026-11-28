import { Globe } from "lucide-react";
import type { WebSourcesInfo } from "../api";
import { t } from "../i18n";

/** The fields of an AI answer, as the UI names them (0.43: what a web search filled in). */
const FIELD_LABELS: Record<string, string> = {
  publisher: "Publisher",
  publisher_name: "Publisher",
  year: "Year",
  title: "Title",
  summary: "Description",
  description: "Description",
  writer: "Writer",
  author: "Author",
  artist: "Artist",
  universe: "Universe",
  series: "Series name",
};

function host(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

/**
 * 0.43: a small "web" mark for values the AI found with a web search (the model did not know them). Hover shows the
 * fields and the pages it cited; a click opens the list of links (phones have no hover).
 */
export default function WebSources({ web, sources, fields }: { web?: WebSourcesInfo | null; sources?: WebSourcesInfo["sources"] | null; fields?: string[] }) {
  const list = sources ?? web?.sources ?? [];
  const names = (fields ?? web?.fields ?? []).map((f) => (FIELD_LABELS[f] ? t(FIELD_LABELS[f]) : null)).filter(Boolean);
  if (!web && !sources) return null;
  const title = [
    names.length ? t("Found with a web search: {fields}", { fields: [...new Set(names)].join(", ") }) : t("Found with a web search"),
    ...list.map((s) => `${s.title ? `${s.title} — ` : ""}${s.url}`),
  ].join("\n");
  return (
    <details className="web-sources" title={title}>
      <summary aria-label={title}>
        <Globe size={12} /> {t("web")}
      </summary>
      {list.length ? (
        <ul>
          {list.map((s) => (
            <li key={s.url}>
              <a href={s.url} target="_blank" rel="noreferrer noopener">
                {s.title || host(s.url)}
              </a>{" "}
              <span className="muted">{host(s.url)}</span>
            </li>
          ))}
        </ul>
      ) : (
        <div className="muted small">{t("The search named no pages.")}</div>
      )}
    </details>
  );
}
