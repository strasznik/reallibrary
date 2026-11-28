// Admin -> Libraries -> Video course covers (#video-covers): the default cover of every video course
// ("Generate 1 frame" = a frame of the first lesson, default; "Cover from the name" = the placeholder drawn from the
// title) and "Regenerate covers" (every course's frame cover and lesson thumbnails again, in the background).
// A course's Edit dialog may choose otherwise; a picture in the course folder always wins.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Image, RefreshCw } from "lucide-react";
import { api, type VideoCoverSettings } from "../api";
import { t } from "../i18n";
import { useRun } from "./Toast";

export default function VideoCoversPanel() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({ queryKey: ["video-covers"], queryFn: () => api.get<VideoCoverSettings>("/admin/video-covers") });
  if (!data) return null;
  const save = (mode: VideoCoverSettings["mode"]) =>
    run(async () => {
      qc.setQueryData(["video-covers"], await api.put<VideoCoverSettings>("/admin/video-covers", { mode }));
      qc.invalidateQueries({ queryKey: ["video"] });
      qc.invalidateQueries({ queryKey: ["videos"] });
    }, t("Saved"));
  const regenerate = () =>
    run(async () => {
      await api.post("/admin/video-covers/regenerate");
      qc.invalidateQueries({ queryKey: ["jobs"] });
    }, t("Covers are being made again in the background"));
  return (
    <section className="panel admin-section" id="video-covers" data-testid="video-covers-panel">
      <div className="panel-title">
        <Image size={16} /> {t("Video course covers")}
      </div>
      <p className="small muted">
        {t("A course without a picture in its folder gets a frame of its first lesson (the first picture after a black start) or a cover drawn from its title. Frames are made in the background, never during the scan. A course can have its own choice (Edit on the course page); a picture in the course folder always wins.")}
      </p>
      {!data.ffmpeg && <div className="alert alert-warn small">{t("ffmpeg is not installed: frame covers cannot be made")}</div>}
      <div className="form-grid">
        <label className="field">
          <span>{t("Default for all courses")}</span>
          <select value={data.mode} onChange={(e) => void save(e.target.value as VideoCoverSettings["mode"])} data-testid="video-covers-mode">
            <option value="frame">{t("Generate 1 frame (default)")}</option>
            <option value="name">{t("Generate a cover from the name")}</option>
          </select>
        </label>
      </div>
      <div className="row gap-s wrap center-v mt">
        <button className="btn" onClick={regenerate} disabled={!data.ffmpeg || data.mode !== "frame"} data-testid="video-covers-regenerate"
                title={t("Every course's frame cover and lesson thumbnails are made again (courses set to a cover from the name are left alone).")}>
          <RefreshCw size={14} /> {t("Regenerate covers")}
        </button>
      </div>
    </section>
  );
}
