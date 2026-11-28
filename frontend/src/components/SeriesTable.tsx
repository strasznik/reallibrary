import { useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, Circle, CircleCheck, Image, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, type SeriesDetail } from "../api";
import { t } from "../i18n";
import { fileFacts, nextSort, sortRows, tableRows, type Sort, type SortKey, type TableFile, type TableRow } from "../seriesTable";
import { offerOnItem } from "../seriesCover";
import { singleTrashToast, type TrashResult } from "../trashToast";
import { bytes, cx, numberLabel, pagesHint, pagesLabel } from "../util";
import { Confirm, TrashNote } from "./Modal";
import { useToast } from "./Toast";

type Item = SeriesDetail["comics"][number] | NonNullable<SeriesDetail["specials"]>[number];

/** 0.71: the series page as a table: title, file type, size, pages; a book with several formats is one row
 *  that lists every format (and its attachments). A click on a header sorts (asc, desc, back to the series order).
 *  Admins: "Move to trash" per row = the comic page's button (POST /comics/{id}/trash, with its other formats and
 *  attachments when ticked), after a confirmation. */
export default function SeriesTable({
  items,
  specialIds,
  libraryId,
  isAdmin,
  select,
  coverComicId = null,
  onSetCover,
}: {
  items: Item[];
  specialIds: Set<number>;
  libraryId: number;
  isAdmin: boolean;
  select?: { ids: Set<number>; toggle: (id: number) => void };
  /** 0.76: the item chosen as the series cover (null: automatic) and "Set as series cover" of a row (admins) */
  coverComicId?: number | null;
  onSetCover?: (comicId: number) => void;
}) {
  const [sort, setSort] = useState<Sort | null>(null);
  const [trashing, setTrashing] = useState<TableRow<Item> | null>(null);
  const [withFiles, setWithFiles] = useState(true);
  const qc = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const rows = sortRows(
    tableRows(items, (c) => [numberLabel(c), c.title].filter(Boolean).join(" – ")),
    sort,
  );

  const header = (key: SortKey, label: string, className?: string) => {
    const active = sort?.key === key ? sort.dir : null;
    return (
      <th className={className} aria-sort={active === "asc" ? "ascending" : active === "desc" ? "descending" : "none"}>
        <button type="button" className={cx("th-sort", active && "active")} onClick={() => setSort(nextSort(sort, key))}>
          {label}
          {active === "asc" && <ArrowUp size={12} aria-hidden />}
          {active === "desc" && <ArrowDown size={12} aria-hidden />}
        </button>
      </th>
    );
  };

  // real pages as a number; an e-book: "~312 pages" (estimated from its text), else an EPUB's chapters, else "—"
  const pages = (f: TableFile) => {
    const facts = fileFacts(f);
    return <span title={pagesHint(facts)}>{(f.pages || f.est_pages ? pagesLabel(facts, true) : "") || "—"}</span>;
  };

  // called from Confirm, which reports a failure and keeps the dialog open
  const trash = async (row: TableRow<Item>) => {
    const res = await api.post<TrashResult>(`/comics/${row.item.id}/trash?with_files=${row.otherFiles > 0 && withFiles}`);
    const shown = singleTrashToast(res, t);
    toast(shown.text, shown.kind);
    // the last item of the series: the series is gone, so its library (never a page that answers 404)
    if (res.series_gone) navigate(`/library/${libraryId}`, { replace: true });
    setTimeout(() => qc.invalidateQueries(), 0);
  };

  return (
    <>
      <div className="table-wrap series-table-wrap">
        <table className="table series-table">
          <thead>
            <tr>
              {select && <th className="col-pick" aria-label={t("Select")} />}
              {header("title", t("Title"), "col-title")}
              {header("type", t("File type"))}
              {header("size", t("Size"), "num")}
              {header("pages", t("Pages"), "num")}
              {isAdmin && !select && <th className="col-actions" aria-label={t("Actions")} />}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const c = row.item;
              const picked = select?.ids.has(c.id);
              return (
                <tr key={c.id} className={cx(picked && "picked")}>
                  {select && (
                    <td className="col-pick">
                      <button
                        type="button"
                        className="icon-btn"
                        aria-pressed={!!picked}
                        aria-label={t("Select")}
                        onClick={() => select.toggle(c.id)}
                      >
                        {picked ? <CircleCheck size={18} /> : <Circle size={18} />}
                      </button>
                    </td>
                  )}
                  <td className="col-title">
                    <Link to={`/comic/${c.id}`}>{row.label}</Link>
                    {specialIds.has(c.id) && <span className="fmt">{t("Special")}</span>}
                    {c.lower_quality && <span className="fmt fmt-lower">{t("Lower quality")}</span>}
                    {c.id === coverComicId && <span className="fmt">{t("Series cover")}</span>}
                    {row.label !== c.file_name && <div className="small muted series-table-file">{c.file_name}</div>}
                  </td>
                  <td>
                    {row.files.map((f) => (
                      <div key={f.comicId}>{f.type}</div>
                    ))}
                    {row.attachments > 0 && <div className="small muted">{t("{n} attachments", { n: row.attachments })}</div>}
                  </td>
                  <td className="num">
                    {row.files.map((f) => (
                      <div key={f.comicId}>{f.size ? bytes(f.size) : "—"}</div>
                    ))}
                  </td>
                  <td className="num">
                    {row.files.map((f) => (
                      <div key={f.comicId}>{pages(f)}</div>
                    ))}
                  </td>
                  {isAdmin && !select && (
                    <td className="col-actions">
                      {onSetCover && offerOnItem(c.id, coverComicId, isAdmin, items.filter((x) => !specialIds?.has(x.id)).length) && (
                        <button
                          type="button"
                          className="btn btn-small btn-ghost"
                          title={t("Set as series cover")}
                          aria-label={t("Set as series cover")}
                          data-testid="row-set-series-cover"
                          onClick={() => onSetCover(c.id)}
                        >
                          <Image size={14} />
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn btn-small btn-danger-ghost"
                        title={t("Move to trash")}
                        aria-label={t("Move to trash")}
                        onClick={() => {
                          setWithFiles(true);
                          setTrashing(row);
                        }}
                      >
                        <Trash2 size={14} />
                      </button>
                    </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {trashing && (
        <Confirm
          title={t("Move to trash?")}
          text={
            <>
              <TrashNote />
              <br />
              <strong>{trashing.label}</strong>
              <br />
              <code>{trashing.item.file_name}</code>
              {trashing.otherFiles > 0 && (
                <>
                  <div className="small muted mt">
                    {t("Other files of this book: {list}", {
                      list: [
                        ...trashing.files.slice(1).map((f) => f.type),
                        ...(trashing.attachments ? [t("{n} attachments", { n: trashing.attachments })] : []),
                      ].join(", "),
                    })}
                  </div>
                  <label className="row gap-s mt">
                    <input type="checkbox" checked={withFiles} onChange={(e) => setWithFiles(e.target.checked)} />
                    {t("Also move its other formats and attachments ({n}) to the trash", { n: trashing.otherFiles })}
                  </label>
                </>
              )}
            </>
          }
          confirmLabel="Move to trash"
          danger
          onConfirm={() => trash(trashing)}
          onClose={() => setTrashing(null)}
        />
      )}
    </>
  );
}
