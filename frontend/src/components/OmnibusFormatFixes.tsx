// 0.70 (the omnibus is another format, not a better version of the TPB): comics the start fix turned from
// TPB into omnibus because their file name says "Omnibus" (GET /admin/omnibus-formats), each with an Undo that puts
// the old format back and keeps it (POST /admin/omnibus-formats/{id}/undo). Shown only when there is a fix.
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

export default function OmnibusFormatFixes() {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const { data } = useQuery({
    queryKey: ["omnibus-formats"],
    queryFn: () => api.get<{ items: Fix[] }>("/admin/omnibus-formats"),
  });
  const items = data?.items ?? [];
  if (items.length === 0) return null;

  const undo = async (f: Fix) => {
    await api.post(`/admin/omnibus-formats/${f.id}/undo`, {});
    toast(t("The format is back to TPB and stays so"), "success");
    qc.invalidateQueries();
  };

  return (
    <section className="panel" id="omnibus-formats">
      <div className="panel-title">{t("Omnibus formats fixed")}</div>
      <p className="muted small">
        {t("These comics were filed as TPBs although their file name says “Omnibus” (they took the format of the series' TPBs). They are omnibuses now, so they are no longer offered as a better version of a TPB. Undo puts TPB back and keeps it; files stay where they are.")}
      </p>
      <FoldedList id="omnibus-formats" count={items.length}>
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
                    ) : f.gone || f.format !== "omnibus" ? (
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
