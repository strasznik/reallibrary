import { ChevronLeft, ChevronRight } from "lucide-react";
import { useState } from "react";
import { t } from "../i18n";
import CoverZoom from "./CoverZoom";

export interface PagePreview {
  /** 0-based page of the comic */
  page: number;
  url: string;
  /** series: which comic the page comes from ("#3") */
  label?: string;
  comic_id?: number;
}

/**
 * "Allow spoilers": a few inside pages as small thumbnails, to see the art style. Click one to see it large
 * (the stored ~900 px preview — never the reader's page endpoint, which may extract the whole comic).
 * Renders nothing while there are no previews (setting off, or not built yet).
 */
export default function PageGallery({ previews, title }: { previews: PagePreview[]; title: string }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!previews.length) return null;
  const caption = (p: PagePreview) => (p.label ? `${p.label} · ` : "") + t("Page {n}", { n: p.page + 1 });
  const shown = open !== null ? previews[open] : null;
  const step = (d: number) => setOpen((i) => (i === null ? null : (i + d + previews.length) % previews.length));

  return (
    <section className="panel page-gallery">
      <div className="panel-title">
        {title} <span className="fmt">{t("spoilers")}</span>
      </div>
      <div className="page-gallery-row">
        {previews.map((p, i) => (
          <button key={p.url} type="button" className="page-gallery-thumb" onClick={() => setOpen(i)} title={caption(p)}>
            <img src={p.url} alt={caption(p)} loading="lazy" />
            {p.label && <span className="page-gallery-label">{p.label}</span>}
          </button>
        ))}
      </div>
      {shown && (
        <CoverZoom
          sides={[{ src: shown.url, label: caption(shown) }]}
          onClose={() => setOpen(null)}
          actions={
            previews.length > 1 && (
              <>
                <button className="icon-btn" onClick={() => step(-1)} aria-label={t("Previous")}>
                  <ChevronLeft size={22} />
                </button>
                <button className="icon-btn" onClick={() => step(1)} aria-label={t("Next")}>
                  <ChevronRight size={22} />
                </button>
              </>
            )
          }
        />
      )}
    </section>
  );
}
