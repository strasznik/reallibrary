// Admin -> Look and reading: the search links and the main search engine.
import { Save } from "lucide-react";
import { useState } from "react";
import type { SearchLink } from "../../api";
import { useToast } from "../../components/Toast";
import { t } from "../../i18n";
import { useSettings } from "../../components/SettingControls";

const LINK_EXAMPLE = `ComicVine | https://comicvine.gamespot.com/search/?q={query} | comic
# My comics site | https://example.com/?s={query} | comic
# My manga site | https://example.org/search?q={query} | manga`;

/** what is typed and not saved yet, with the stamps of the settings it was typed over */
interface Draft {
  text: string;
  main: string;
  stamps?: Record<string, string>;
}

export default function SearchLinksEditor() {
  const { settings: s, save } = useSettings();
  const [draft, setDraft] = useState<Draft | null>(null);
  const toast = useToast();
  if (!s) return <div className="page-loading" />;
  const stored: Draft = { text: s.search_links.map((l) => `${l.name} | ${l.url} | ${l.kind}`).join("\n"), main: s.main_search_link ?? "", stamps: s.stamps };
  const { text, main, stamps } = draft ?? stored;
  const changedElsewhere = stamps?.search_links !== s.stamps?.search_links;
  const change = (part: Partial<Draft>) => setDraft({ ...(draft ?? stored), ...part });
  // names in the text as it is now: the main engine is picked among them
  const names = text
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith("#"))
    .map((l) => l.split("|")[0].trim())
    .filter(Boolean);

  const submit = async () => {
    const links: SearchLink[] = [];
    for (const raw of text.split("\n")) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue; // "#" lines are comments
      const [name, url, kind = "all"] = line.split("|").map((x) => x.trim());
      if (!name || !url?.includes("{query}")) {
        toast(t("Invalid line: {line}", { line }), "error");
        return;
      }
      links.push({ name, url, kind: (["comic", "manga", "all"].includes(kind) ? kind : "all") as SearchLink["kind"] });
    }
    if (await save({ search_links: links, main_search_link: links.some((l) => l.name === main) ? main : "", stamps })) setDraft(null);
  };

  return (
    <section className="panel" id="search">
      <div className="panel-title">{t("Search links")}</div>
      <p className="muted small">
        {t(
          "Plain links that open a site's search results in a new tab — on the home page (search box) and in the comic view (search for the next part). One link per line: name | address with {query} | comic, manga or all. Lines starting with # are ignored.",
        )}
      </p>
      <textarea id="set-search_links" rows={8} value={text} onChange={(e) => change({ text: e.target.value })} spellCheck={false} className="mono" aria-label={t("Search links")} />
      <div className="muted small mt">{t("Example")}:</div>
      <pre className="example">{LINK_EXAMPLE}</pre>
      <label className="field mt" id="set-main_search_link">
        <span>{t("Main search engine")}</span>
        <select value={names.includes(main) ? main : ""} onChange={(e) => change({ main: e.target.value })}>
          <option value="">{t("The first one that fits (comics / manga)")}</option>
          {names.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
        <span className="muted small">
          {t("A click on a missing volume (the grey placeholders on a series page) searches for it here.")}
        </span>
      </label>
      {changedElsewhere && (
        <div className="alert alert-warn small row gap-s wrap center-v mt">
          <span className="grow">{t("The links were changed in another window while you were writing. Copy what you need from your text, then show the current links.")}</span>
          <button className="btn btn-small" onClick={() => setDraft(null)}>
            {t("Show the current links")}
          </button>
        </div>
      )}
      <button className="btn btn-primary mt" onClick={submit} disabled={changedElsewhere}>
        <Save size={16} /> {t("Save links")}
      </button>
    </section>
  );
}
