import { useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { lazy, Suspense } from "react";
import { Link, Navigate, useNavigate, useParams, useSearchParams } from "react-router";
import { api, ApiError, type ComicDetail } from "../api";
import { chunk } from "../chunkReload";
import ChunkErrorBoundary from "../components/ChunkErrorBoundary";
import { ProgressBar } from "../components/Progress";
import { t } from "../i18n";
import { comicTitle } from "../util";
import * as offline from "../offline";
import { readerFor } from "../readerChoice";
import Reader from "./Reader";

// epub.js is a third of the bundle: loaded only when a book is opened
const BookReader = lazy(() => chunk(import("./BookReader")));


/** /read/:id — the page reader for comics (and PDF books), the EPUB reader for books. */
export default function ReadRoute() {
  const { id } = useParams();
  const comicId = Number(id);
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const { data: comic, error } = useQuery({
    queryKey: ["comic", String(comicId)],
    queryFn: async () => {
      try {
        return await api.get<ComicDetail>(`/comics/${comicId}`);
      } catch (err) {
        const rec = await offline.get(comicId).catch(() => undefined);
        if (rec) return offline.withQueuedProgress(rec.detail); // offline: the details stored with the download
        throw err;
      }
    },
    networkMode: "always",
    retry: (count, err) => !(err instanceof TypeError) && count < 2,
  });

  const loading = (
    <div className="reader reader-loading">
      <div className="prepare-card">
        <div className="strong">{t("Loading…")}</div>
        <ProgressBar value={null} />
        <button className="btn btn-small" onClick={() => navigate(comic ? `/comic/${comic.id}` : "/")}>
          {t("Back")}
        </button>
      </div>
    </div>
  );
  if (!comic) {
    const loadError = error ? (error instanceof ApiError ? error.message : t("Error")) : null;
    if (!loadError) return loading;
    return (
      <div className="reader reader-loading">
        <div className="prepare-card">
          <div className="strong">{t("Cannot open the comic")}</div>
          <div className="warn-text small">{loadError}</div>
          <button className="btn btn-small" onClick={() => navigate("/")}>
            {t("Back")}
          </button>
        </div>
      </div>
    );
  }
  // 0.59: a book with quality versions opens this user's chosen version, else the default; "Read this version"
  // (?version=1) and every link to a version's own id open that file as it is
  const readId = comic.book_files?.role === "book" ? comic.book_files.read_id : undefined;
  if (readId && readId !== comic.id && !search.get("version")) {
    const rest = new URLSearchParams(search);
    rest.set("version", "1");
    return <Navigate replace to={`/read/${readId}?${rest.toString()}`} />;
  }
  // an EPUB magazine issue reads like a book; an e-book waiting in the Dump too
  const reader = readerFor(comic);
  if (reader === "book") {
    return (
      <ChunkErrorBoundary resetKey={String(comicId)}>
        <Suspense fallback={loading}>
          <BookReader />
        </Suspense>
      </ChunkErrorBoundary>
    );
  }
  // book formats the browser cannot show, and a book's attachments: offered for download instead
  if (reader === "download") {
    return (
      <div className="reader reader-loading">
        <div className="prepare-card">
          <div className="strong">{comicTitle(comic)}</div>
          <div className="small muted">
            {comic.format === "attachment"
              ? t("This file goes with a book. Download it and open it in a suitable app.")
              : t("This format cannot be read in the browser. Download the file and open it in a reading app.")}
          </div>
          <a className="btn btn-primary" href={`/api/comics/${comic.id}/file`} download={comic.file_name}>
            <Download size={16} /> {t("Download")}
          </a>
          <Link className="btn btn-small" to={`/comic/${comic.id}`}>
            {t("Back")}
          </Link>
        </div>
      </div>
    );
  }
  return <Reader />;
}
