// Admin -> Libraries -> Tidy up folders ->
// "Renamed files". Book files Tidy up folders named after their book, one entry per book and tidy-up, each with "Undo":
// the old names come back and are locked (tidy never renames them again). Backend: services/book_file_names.py.
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api";
import { t, tn } from "../i18n";
import { refreshLikeJob } from "../jobRefresh";
import { useRun, useToast } from "./Toast";
import FoldedList from "./FoldedList";

interface RenamedFile {
  comic_id: number;
  old_name: string;
  new_name: string;
}

interface RenameGroup {
  id: number;
  book_id: number;
  comic_id: number;
  files: RenamedFile[];
  at: string | null;
  by: string | null;
}

export default function BookFileRenames() {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const [groups, setGroups] = useState<RenameGroup[] | null>(null);

  const load = () =>
    run(async () => {
      setGroups((await api.get<{ renames: RenameGroup[] }>("/admin/reorganize/renames")).renames);
    });

  const undo = async (id: number) => {
    let skipped = 0;
    const ok = await run(async () => {
      skipped = (await api.post<{ undone: number; skipped: number }>(`/admin/reorganize/renames/${id}/undo`)).skipped;
    }, t("Rename undone"));
    if (ok && skipped) toast(tn(skipped, "1 file kept its name (renamed, moved or taken since)", "{n} files kept their names (renamed, moved or taken since)"), "info");
    if (ok) {
      refreshLikeJob(qc, "reorganize_folders"); // 0.90: the book pages show the old names again, not only this list
      await load();
    }
  };

  return (
    <div className="mt">
      <div className="row gap-s wrap center-v">
        <button className="btn" onClick={load}>
          {t("Show renamed files")}
        </button>
      </div>
      {groups && (
        <div className="mt">
          {groups.length === 0 ? (
            <div className="muted">{t("No renamed files to undo.")}</div>
          ) : (
            <FoldedList id="file-renames" defaultOpen count={groups.length}>
              <div className="author-merge-list">
                {groups.map((g) => (
                  <div key={g.id} className="author-merge-row">
                    <div>
                      {g.files.map((f) => (
                        <div key={f.comic_id} className="small">
                          <Link to={`/comic/${f.comic_id}`} target="_blank" className="break">
                            {f.new_name}
                          </Link>
                          <div className="muted small break">{t("Was: {name}", { name: f.old_name })}</div>
                        </div>
                      ))}
                    </div>
                    <div className="row gap-s wrap">
                      <button className="btn btn-small" onClick={() => undo(g.id)}>
                        {t("Undo")}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </FoldedList>
          )}
        </div>
      )}
    </div>
  );
}
