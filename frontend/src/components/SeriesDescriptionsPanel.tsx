// 0.53: Admin -> Jobs -> Series descriptions (#series-descriptions). The bulk job series_describe: ComicVine's
// cached text for linked series, else the AI; never over a text; at most N AI questions a day (setting
// series_descriptions_daily); a background job ("Pause background work" holds it). Progress also in the jobs dock.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Play, Square } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { useRun } from "./Toast";

interface Status {
  waiting: number;
  series: number;
  used_today: number;
  daily: number;
  on: boolean;
  job: string | null;
  due: number | null;
  ai: boolean;
  written: Record<string, number>;
}

export default function SeriesDescriptionsPanel() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({
    queryKey: ["series-descriptions"],
    queryFn: () => api.get<Status>("/admin/series-descriptions"),
    refetchInterval: (q) => (q.state.data?.job ? 15_000 : false),
  });
  const [daily, setDaily] = useState("");
  useEffect(() => {
    if (data) setDaily(String(data.daily));
  }, [data?.daily]); // eslint-disable-line react-hooks/exhaustive-deps
  const act = (path: string, msg: string) =>
    run(async () => {
      qc.setQueryData(["series-descriptions"], await api.post<Status>(`/admin/series-descriptions/${path}`));
      qc.invalidateQueries({ queryKey: ["jobs"] });
    }, msg);
  const saveDaily = () =>
    run(async () => {
      await api.put("/admin/settings", { series_descriptions_daily: Number(daily) || 0 });
      qc.invalidateQueries({ queryKey: ["series-descriptions"] });
      qc.invalidateQueries({ queryKey: ["settings"] }); // 0.74: also shown in Settings -> Advanced -> AI - details
    }, t("Saved"));
  const ai = Object.entries(data?.written ?? {}).filter(([k]) => k.startsWith("ai:")).reduce((n, [, v]) => n + v, 0);
  return (
    <div className="settings">
      <section className="panel" id="series-descriptions">
        <div className="panel-title">{t("Series descriptions")}</div>
        <p className="muted small">
          {t("Writes a description into every series that has none: ComicVine's text when the series is linked (from the cache, no new requests), otherwise the AI in the language of the AI descriptions. A text you wrote is never replaced. Runs in the background, a limited number of AI questions a day, until every series has one.")}
        </p>
        {data && (
          <p>
            {t("Without a description: {n} of {total} series", { n: data.waiting, total: data.series })}
            {" · "}
            {t("written: {cv} from ComicVine, {ai} by the AI", { cv: data.written.comicvine ?? 0, ai })}
            {" · "}
            {t("AI questions today: {n} of {max}", { n: data.used_today, max: data.daily })}
            {data.job && <> · <b>{data.job === "running" ? t("running") : t("queued")}</b></>}
            {!data.job && data.on && data.due && <> · {t("continues tomorrow")}</>}
          </p>
        )}
        <div className="row gap-s wrap center-v">
          {data?.on ? (
            <button className="btn" onClick={() => act("stop", t("Stopped"))}>
              <Square size={16} /> {t("Stop")}
            </button>
          ) : (
            <button className="btn btn-primary" disabled={!data?.waiting} onClick={() => act("start", t("Started — progress in the jobs panel"))}>
              <Play size={16} /> {t("Start")}
            </button>
          )}
          <label className="row gap-s center-v small" id="set-series_descriptions_daily-tools">
            {t("AI descriptions a day")}
            <input inputMode="numeric" style={{ width: "5em" }} value={daily} onChange={(e) => setDaily(e.target.value)} onBlur={saveDaily} />
          </label>
        </div>
        {data && !data.ai && <p className="muted small">{t("No AI provider is switched on: only ComicVine texts are written.")}</p>}
      </section>
    </div>
  );
}
