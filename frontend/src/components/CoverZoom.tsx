import { X, ZoomIn, ZoomOut } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { t } from "../i18n";
import { cx } from "../util";

export interface ZoomSide {
  /** large image shown fitted to the screen */
  src: string;
  /** full-resolution image for the "actual size" view (defaults to src) */
  full?: string | null;
  /** shown instead when the large image cannot be loaded (e.g. the stored thumbnail) */
  fallback?: string | null;
  label: string;
}

/**
 * Full-screen cover viewer used while matching: the candidate cover large enough to read the small
 * print, optionally next to the cover of the file being matched. Click an image (or Z) to switch
 * between "fit to screen" and actual size; Escape closes only this viewer, not the dialog below.
 */
export default function CoverZoom({ sides, onClose, actions }: { sides: ZoomSide[]; onClose: () => void; actions?: ReactNode }) {
  const [actual, setActual] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
      else if (e.key.toLowerCase() === "z") setActual((v) => !v);
      else return;
      e.preventDefault();
      e.stopPropagation(); // the matching dialog underneath listens for Escape too
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  return (
    <div className="zoom-backdrop" role="dialog" aria-modal="true" aria-label={t("Cover preview")} onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="zoom-bar">
        <button className="btn btn-small" onClick={() => setActual((v) => !v)}>
          {actual ? <ZoomOut size={14} /> : <ZoomIn size={14} />} {actual ? t("Fit to screen") : t("Actual size")}
        </button>
        <span className="muted small grow zoom-hint">{t("Click the image or press Z to zoom")}</span>
        {actions}
        <button className="icon-btn zoom-close" onClick={onClose} aria-label={t("Close")}>
          <X size={22} />
        </button>
      </div>
      <div className={cx("zoom-stage", actual && "actual", sides.length > 1 && "pair")} onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
        {sides.map((s) => (
          <ZoomImage key={s.label} side={s} actual={actual} onToggle={() => setActual((v) => !v)} />
        ))}
      </div>
    </div>
  );
}

/** One side of the viewer; a large image that fails to load falls back to the thumbnail, never an empty box. */
function ZoomImage({ side, actual, onToggle }: { side: ZoomSide; actual: boolean; onToggle: () => void }) {
  const [failed, setFailed] = useState(false);
  const wanted = actual ? side.full || side.src : side.src;
  const src = failed && side.fallback ? side.fallback : wanted;
  return (
    <figure className="zoom-side">
      <figcaption className="small">{side.label}</figcaption>
      <img src={src} alt={side.label} onClick={onToggle} onError={() => setFailed(true)} />
    </figure>
  );
}
