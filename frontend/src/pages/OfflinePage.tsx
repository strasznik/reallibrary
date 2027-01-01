import { BookOpen, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router";
import { AuthorLinks } from "../components/AuthorLinks";
import { OfflineAudiobooks } from "../components/Audiobooks";
import { Empty } from "../components/Cards";
import { t } from "../i18n";
import * as audio from "../audioOffline";
import * as offline from "../offline";
import type { ComicDetail } from "../api";
import { bytes, comicTitle, pagesLabel, seriesLabel } from "../util";

/** Title and the line under it: a book by its title and author, a comic by its series and number. */
function describe(d: ComicDetail, size: number): { title: string; authors: string[]; meta: string } {
  if (d.library_kind === "book" || (d.format === "book" && d.library_kind !== "artbook")) {
    const series = comicTitle(d);
    return {
      title: d.title || series,
      // 0.35: the author's names open the author page (needs the server)
      authors: (d.creators?.author ?? d.creators?.writer ?? []).slice(0, 2),
      meta: [
        d.title && series !== d.title ? series : "",
        pagesLabel(d),
        bytes(size),
      ]
        .filter(Boolean)
        .join(" · "),
    };
  }
  return { title: comicTitle(d), authors: [], meta: [seriesLabel(d), t("{n} pages", { n: d.page_count }), bytes(size)].join(" · ") };
}

/** Comics, manga and books stored in this browser ("Download to browser"). Works without a connection. */
export default function OfflinePage() {
  const [items, setItems] = useState<offline.OfflineComic[] | null>(null);
  const [space, setSpace] = useState<{ usage: number; quota: number } | null>(null);
  const [others, setOthers] = useState<number[]>([]);
  const [covers, setCovers] = useState<Record<number, string>>({});

  const load = async () => {
    const list = await offline.list();
    setItems(list.sort((a, b) => b.savedAt.localeCompare(a.savedAt)));
    setOthers((await Promise.all([offline.ofOthers(), audio.ofOthers()])).flat());
    setSpace(await offline.quota());
  };
  useEffect(() => {
    load();
  }, []);
  useEffect(() => {
    const urls: Record<number, string> = {};
    for (const c of items ?? []) if (c.cover) urls[c.id] = URL.createObjectURL(c.cover);
    setCovers(urls);
    return () => Object.values(urls).forEach((u) => URL.revokeObjectURL(u));
  }, [items]);

  const total = (items ?? []).reduce((n, c) => n + c.size, 0);
  return (
    <div className="page">
      <h1>{t("Downloaded")}</h1>
      <p className="muted small">
        {t("Comics, manga and books saved in this browser open from here, also without a connection. Reading progress made offline is sent to the server when it is back.")}{" "}
        {space && t("This browser uses {used} of about {quota} it allows.", { used: bytes(space.usage), quota: bytes(space.quota) })}
        {offline.pendingProgress() > 0 && <> {t("{n} item(s) have reading progress waiting to be sent.", { n: offline.pendingProgress() })}</>}
      </p>
      {items === null ? (
        <div className="page-loading" />
      ) : !items.length ? (
        <Empty>{t("Nothing downloaded yet. Use “Download to browser” on a comic or a book.")}</Empty>
      ) : (
        <>
          <div className="muted small mb">{t("{n} items · {size}", { n: items.length, size: bytes(total) })}</div>
          <div className="offline-list">
            {items.map((c) => {
              const { title, authors, meta } = describe(c.detail, c.size);
              return (
              <div key={c.id} className="offline-item">
                {covers[c.id] ? <img src={covers[c.id]} alt="" /> : <div className="cv-noimg" />}
                <div className="grow">
                  <div className="strong break">{title}</div>
                  <div className="muted small">
                    <AuthorLinks names={authors} />
                    {authors.length > 0 && meta ? " · " : ""}
                    {meta}
                  </div>
                </div>
                <Link className="btn btn-small btn-primary" to={`/read/${c.id}?version=1`}>
                  <BookOpen size={14} /> {t("Read now")}
                </Link>
                <button
                  className="btn btn-small btn-danger-ghost"
                  title={t("Remove from browser")}
                  aria-label={t("Remove from browser")}
                  onClick={async () => {
                    await offline.remove(c.id);
                    load();
                  }}
                >
                  <Trash2 size={14} />
                </button>
              </div>
              );
            })}
          </div>
        </>
      )}
      <OfflineAudiobooks />
      {others.length > 0 && (
        <p className="muted small">
          {t("Other users of this browser have downloads here too ({n}, {size}). Only they can open or remove them.", { n: others.length, size: bytes(others.reduce((a, b) => a + b, 0)) })}
        </p>
      )}
    </div>
  );
}
