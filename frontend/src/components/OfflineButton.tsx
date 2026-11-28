import { HardDriveDownload, LoaderCircle, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { ComicDetail } from "../api";
import { t } from "../i18n";
import * as offline from "../offline";
import { bytes } from "../util";
import { useToast } from "./Toast";

/** "Download to browser" on a comic, manga or book: store it here for reading without the server (or without a network). */
export default function OfflineButton({ comic }: { comic: ComicDetail }) {
  const toast = useToast();
  const [stored, setStored] = useState<offline.OfflineComic | null | undefined>(undefined);
  const [progress, setProgress] = useState<offline.DownloadProgress | null>(null);
  const abort = useRef<AbortController | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    offline.get(comic.id).then((r) => setStored(r ?? null), () => setStored(null));
  }, [comic.id]);

  useEffect(() => {
    mounted.current = true;
    // leaving the comic (another comic, another page) stops its download; the catch below removes the part
    return () => {
      mounted.current = false;
      abort.current?.abort();
    };
  }, [comic.id]);

  if (!offline.supported || stored === undefined) return null;

  const start = async () => {
    const controller = new AbortController();
    abort.current = controller;
    const live = () => mounted.current && !controller.signal.aborted;
    setProgress({ phase: "preparing", done: 0, total: comic.page_count });
    try {
      await offline.download(comic, (p) => live() && setProgress(p), controller.signal);
      // the EPUB reader is a separate chunk: load it now, while the server answers, so the book opens offline
      if (offline.isEpubBook(comic)) void import("../pages/BookReader").catch(() => undefined);
      void import("../pages/ReadRoute").catch(() => undefined); // 0.36: the reader is a chunk of its own too
      const saved = (await offline.get(comic.id)) ?? null;
      if (mounted.current) setStored(saved);
      toast(t("Saved in this browser — it opens from here, also without a connection"), "success");
    } catch (err) {
      await offline.remove(comic.id).catch(() => undefined);  // needs no state: also after unmount
      if (!(err instanceof DOMException && err.name === "AbortError") && !controller.signal.aborted) {
        const quotaHit = err instanceof DOMException && err.name === "QuotaExceededError";
        toast(quotaHit ? t("Not enough space left in this browser") : err instanceof Error ? t(err.message) : t("Error"), "error");
      }
    } finally {
      if (abort.current === controller) abort.current = null;
      if (mounted.current) setProgress(null);
    }
  };
  const drop = async () => {
    await offline.remove(comic.id);
    setStored(null);
    toast(t("Removed from this browser"), "success");
  };

  if (progress) {
    const pct = progress.total ? Math.round((progress.done / progress.total) * 100) : 0;
    return (
      <button className="btn btn-small" onClick={() => abort.current?.abort()} title={t("Cancel")}>
        <LoaderCircle size={14} className="spin" />{" "}
        {progress.phase === "preparing" ? t("Preparing… {p}%", { p: pct }) : t("Downloading… {p}%", { p: pct })} <X size={12} />
      </button>
    );
  }
  if (stored) {
    return (
      <button className="btn btn-small" onClick={drop} title={t("Saved in this browser ({size}) — click to remove it", { size: bytes(stored.size) })}>
        <Trash2 size={14} /> {t("Remove from browser")}
      </button>
    );
  }
  return (
    <button className="btn btn-small" onClick={start} title={t("Store it in this browser to read it without the server or a connection ({size})", { size: bytes(comic.file_size) })}>
      <HardDriveDownload size={14} /> {t("Download to browser")}
    </button>
  );
}
