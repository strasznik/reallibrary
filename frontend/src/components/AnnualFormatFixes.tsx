// 1.7 (an annual is a format of its own): comics the start fix turned from issue or one-shot
// into annual because their file name says "Annual" (GET /admin/annual-formats), each with an Undo that puts
// the old format back and keeps it (POST /admin/annual-formats/{id}/undo). Shown only when there is a fix.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import { t } from "../i18n";
import { useRun, useToast } from "./Toast";
import FoldedList from "./FoldedList";

type Fix = {
  id: number;
  file_name: string | null;
  series: string | null;
  series_id: number | null;
  number: string | null;
  from: string | null;
  at: string | null;
  format: string | null;
  undone: boolean;
  gone: boolean;
};

export default function AnnualFormatFixes() {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const { data } = useQuery({
    queryKey: ["annual-formats"],
    queryFn: () => api.get<{ items: Fix[] }>("/admin/annual-formats"),
  });
  const items = data?.items ?? [];
  if (items.length === 0) return null;

  const undo = async (f: Fix) => {
    await api.post(`/admin/annual-formats/${f.id}/undo`, {});
    toast(t("The format is back to what it was and stays so"), "success");
    qc.invalidateQueries();
  };

  return (
    <section className="panel" id="annual-formats">
      <div className="panel-title">{t("Annual formats set")}</div>
      <p className="muted small">
        {t("These comics were stored as issues or one-shots although their file name says “Annual”. Annual is a format of its own now: annuals have their own section and numbering and do not fill the gaps of the regular issues. Undo puts the old format back and keeps it; files stay where they are.")}
      </p>
      <FoldedList id="annual-formats" count={items.length}>
        <div className="table-wrap">
          <table className="table small">
            <thead>
              <tr>
                <th>{t("File")}</th>
                <th>{t("Series")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {items.map((f) => (
                <tr key={f.id}>
                  <td className="break">
                    <a href={`/comic/${f.id}`} target="_blank" rel="noreferrer">
                      {f.file_name}
                    </a>
                  </td>
                  <td className="break">
                    {f.series_id ? (
                      <a href={`/series/${f.series_id}`} target="_blank" rel="noreferrer">
                        {f.series}
                        {f.number ? ` #${f.number}` : ""}
                      </a>
                    ) : (
                      f.series
                    )}
                  </td>
                  <td>
                    {f.undone ? (
                      <span className="muted">{t("Undone")}</span>
                    ) : f.gone || f.format !== "annual" ? (
                      <span className="muted">{t("Changed since")}</span>
                    ) : (
                      <button className="btn btn-small" onClick={() => run(() => undo(f))}>
                        {t("Undo")}
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </FoldedList>
    </section>
  );
}
