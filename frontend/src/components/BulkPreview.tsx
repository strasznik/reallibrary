import { useQuery } from "@tanstack/react-query";
import type { ComponentProps } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { bytes } from "../util";
import { Confirm } from "./Modal";

interface FileRow { id: number; path: string; size: number; effect: string }
interface Preview { files: FileRow[]; unavailable: number }

export default function BulkPreview({ ids, action, changes, text, ...props }: ComponentProps<typeof Confirm> & {
  ids: number[]; action: "edit" | "trash" | "dump"; changes?: Record<string, unknown>;
}) {
  const body = { comic_ids: ids, action, format: changes?.format, book_type: changes?.book_type };
  const { data, isError, isFetching, refetch } = useQuery({
    queryKey: ["bulk-preview", body], queryFn: () => api.post<Preview>("/comics/bulk-preview", body),
    staleTime: 0, gcTime: 0, retry: false,
  });
  const labels: Record<string, string> = {
    hide: t("Hide"), trash: t("Move to trash"), edit: t("Edit metadata"), database: t("Database only"),
    dump: t("Back to the Dump"), books: t("Move to Books"), skip: t("Skipped"), missing: t("Missing file"),
  };
  return <Confirm {...props} disabled={isError || isFetching || !data?.files.length} text={<>
    {text}
    {isError ? <button className="btn" onClick={() => refetch()}>{t("Retry preview")}</button> :
      isFetching ? <p role="status">{t("Preparing preview…")}</p> : data && <>
        <p className="strong">{t("Files in selection: {n}", { n: data.files.length })}</p>
        {!!data.unavailable && <p className="alert alert-warn">{t("Unavailable items: {n}", { n: data.unavailable })}</p>}
        <ol className="bulk-preview">{data.files.map((file) => <li className="break" key={file.id}>
          <div>{file.path}</div><span className="muted small">{labels[file.effect]} · {bytes(file.size)}</span>
        </li>)}</ol>
        <p className="small muted">{t("Catalog snapshot. Availability is checked again when the action runs.")}</p>
      </>}
  </>} />;
}
