// Admin -> Search links (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use).
import { Save } from "lucide-react";
import { useEffect, useState } from "react";
import type { SearchLink } from "../../api";
import { useToast } from "../../components/Toast";
import { t } from "../../i18n";
import { useSettings } from "../../components/SettingControls";

// --- search links ------------------------------------------------------------------------

const LINK_EXAMPLE = `ComicVine | https://comicvine.gamespot.com/search/?q={query} | comic
# My comics site | https://example.com/?s={query} | comic
# My manga site | https://example.org/search?q={query} | manga`;

export default function SearchLinksEditor() {
  const { settings: s, save } = useSettings();
  const [text, setText] = useState<string | null>(null);
  const [main, setMain] = useState<string | null>(null);
  const toast = useToast();
  useEffect(() => {
    if (s && text === null) setText(s.search_links.map((l) => `${l.name} | ${l.url} | ${l.kind}`).join("\n"));
    if (s && main === null) setMain(s.main_search_link ?? "");
  }, [s, text, main]);
  if (!s || text === null || main === null) return <div className="page-loading" />;
  // names in the text as it is now: the main engine is picked among them
  const names = text
    .split("\n")
    .map((l) => l.trim())
    .filter((l) => l && !l.startsWith("#"))
    .map((l) => l.split("|")[0].trim())
    .filter(Boolean);

  const submit = () => {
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
    save({ search_links: links, main_search_link: links.some((l) => l.name === main) ? main : "" });
  };

  return (
    <div className="settings">
      <section className="panel">
        <div className="panel-title">{t("Search links")}</div>
        <p className="muted small">
          {t(
            "Plain links that open a site's search results in a new tab — on the home page (search box) and in the comic view (search for the next part). One link per line: name | address with {query} | comic, manga or all. Lines starting with # are ignored.",
          )}
        </p>
        <textarea id="set-search_links" rows={8} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} className="mono" aria-label={t("Search links")} />
        <div className="muted small mt">{t("Example")}:</div>
        <pre className="example">{LINK_EXAMPLE}</pre>
        <label className="field mt" id="set-main_search_link">
          <span>{t("Main search engine")}</span>
          <select value={names.includes(main) ? main : ""} onChange={(e) => setMain(e.target.value)}>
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
        <button className="btn btn-primary mt" onClick={submit}>
          <Save size={16} /> {t("Save links")}
        </button>
      </section>
    </div>
  );
}
