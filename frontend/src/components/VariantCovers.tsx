import { useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api, type VariantCover } from "../api";
import { t } from "../i18n";
import { bytes } from "../util";
import CoverZoom from "./CoverZoom";
import { useRun } from "./Toast";

/** 0.29: the variant covers of a series (or of one issue) as a gallery; a click opens the full-screen viewer. Admins
 *  link a cover to an issue there, or move it to the trash (restorable). */
export default function VariantCovers({
  variants,
  issues,
  isAdmin,
  title,
}: {
  variants: VariantCover[];
  /** the series' issues an admin may link a cover to (empty: no choice, e.g. on an issue's own page) */
  issues: { id: number; label: string }[];
  isAdmin: boolean;
  title: string;
}) {
  const qc = useQueryClient();
  const run = useRun();
  const [open, setOpen] = useState<number | null>(null);
  if (!variants.length) return null;
  const current = variants.find((v) => v.id === open) ?? null;
  const caption = (v: VariantCover) => v.label || v.comic_label || v.file_name;

  const relink = async (v: VariantCover, comicId: number) => {
    if (await run(() => api.patch(`/variants/${v.id}`, { comic_id: comicId || null }), t("Variant cover saved"))) qc.invalidateQueries();
  };
  const toTrash = async (v: VariantCover) => {
    if (await run(() => api.post(`/variants/${v.id}/trash`), t("Moved to the trash"))) {
      setOpen(null);
      qc.invalidateQueries();
    }
  };

  return (
    <section className="group" aria-label={title}>
      <h2 className="group-title">
        {title} <span className="muted">{variants.length}</span>
      </h2>
      <div className="variant-grid">
        {variants.map((v) => (
          <figure key={v.id} className="variant-card">
            <button type="button" className="variant-thumb" onClick={() => setOpen(v.id)} aria-label={t("Show {name}", { name: caption(v) })}>
              <img src={v.thumb_url} alt={caption(v)} loading="lazy" />
            </button>
            <figcaption className="variant-caption small">
              {v.label && <div>{v.label}</div>}
              <div className="muted">{v.comic_label ?? t("Series")}</div>
            </figcaption>
          </figure>
        ))}
      </div>
      {current && (
        <CoverZoom
          sides={[{ src: current.image_url, full: current.image_url, fallback: current.thumb_url, label: `${caption(current)} · ${current.width ?? "?"}×${current.height ?? "?"} · ${bytes(current.file_size)}` }]}
          onClose={() => setOpen(null)}
          actions={
            isAdmin ? (
              <span className="row gap-s wrap center-v">
                {issues.length > 0 && (
                  <select className="variant-issue-select" aria-label={t("Variant cover of")} value={current.comic_id ?? 0} onChange={(e) => relink(current, Number(e.target.value))}>
                    <option value={0}>{t("The whole series")}</option>
                    {issues.map((i) => (
                      <option key={i.id} value={i.id}>
                        {i.label}
                      </option>
                    ))}
                  </select>
                )}
                <button className="btn btn-small" onClick={() => toTrash(current)} title={t("Move to the trash")}>
                  <Trash2 size={14} /> {t("Move to the trash")}
                </button>
              </span>
            ) : undefined
          }
        />
      )}
    </section>
  );
}
