// EXPERIMENTAL Watch later: its settings in Admin -> Libraries -> Articles and YouTube: the switch, the quality, yt-dlp's
// version with the update hint, the optional cookies file. The size cap, the list style and the summary's prompt are
// technical settings.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Cookie, Trash2, Upload } from "lucide-react";
import { useRef } from "react";
import { Link } from "react-router";
import { watchApi, type Settings } from "../api";
import { t } from "../i18n";
import { fileDate } from "../util";
import { qualityLabel } from "../watchLater";
import { Hint, reg, SelectSetting, Toggle, type SaveSettings } from "./SettingControls";
import { useRun } from "./Toast";

const QUALITIES = [360, 480, 720, 1080, 1440, 2160];

export default function WatchLaterSettings({ s, save }: { s: Settings; save: SaveSettings }) {
  const qc = useQueryClient();
  const run = useRun();
  const file = useRef<HTMLInputElement>(null);
  const { data: status, refetch } = useQuery({ queryKey: ["watch-later-admin"], queryFn: () => watchApi.admin() });
  const upload = async (f: File) => {
    const text = await f.text();
    await run(async () => {
      await watchApi.putCookies(text);
      void refetch();
    }, t("Cookies saved"));
  };
  const saved = (patch: Partial<Settings>) => save(patch).then((ok) => {
    void qc.invalidateQueries({ queryKey: ["watch-later"] });
    void refetch();
    return ok;
  });
  return (
    <>
      <div className="alert small" data-testid="watch-later-settings-warning">
        <AlertTriangle size={14} /> {t("Experimental. Downloading videos from YouTube with yt-dlp may be against YouTube's terms of service and, depending on the video and where you live, the law. You are responsible for using it.")}
      </div>
      {status && !status.library && (
        <p className="small muted">
          {t("There is no YouTube library yet: add one in")} <Link to="/admin/libraries#add-library">{t("Admin → Libraries")}</Link>.
        </p>
      )}
      <Toggle {...reg("watch_later_download")} checked={s.watch_later_download === true}
              onChange={(v) => void saved({ watch_later_download: v })} />
      <SelectSetting {...reg("watch_later_quality")} value={String(s.watch_later_quality ?? 1080)} options={QUALITIES.map((q) => ({ id: String(q), label: qualityLabel(q) }))}
                     onChange={(v) => void saved({ watch_later_quality: Number(v) })} />
      <div className="toggle-row" id="watch-later-tools">
        <div>
          <div className="strong">{t("yt-dlp")}</div>
          <div className="muted small">
            {status?.ytdlp ? t("Version {v}", { v: status.ytdlp }) : t("Not installed")}
            {status && !status.deno && <> · <span className="warn-text">{t("no JavaScript runtime (deno): YouTube offers fewer formats")}</span></>}
            {status && !status.ffmpeg && <> · <span className="warn-text">{t("ffmpeg is missing: video and audio cannot be merged")}</span></>}
          </div>
          <div className="muted small">{t("YouTube changes often and an old yt-dlp stops working: update the app (every release updates yt-dlp) when downloads start failing.")}</div>
        </div>
      </div>
      <div className="list-setting" id="watch-later-cookies">
        <div>
          <div className="strong"><Cookie size={14} /> {t("YouTube cookies (optional)")}</div>
          <Hint
            text={t("Some videos need a signed-in YouTube session. Upload a cookies.txt (Netscape format) exported from your browser: only its YouTube and Google lines are kept, on the server only, never shown again. It is your account at risk: YouTube may limit or block an account used this way. Delete it when you no longer need it.")}
          />
          {status?.cookies.present && (
            <div className="small ok-text">
              {t("A cookies file is in use ({n} cookies, uploaded {date})", { n: status.cookies.lines ?? 0, date: fileDate(status.cookies.uploaded_at) })}
            </div>
          )}
        </div>
        <div className="row gap-s wrap mt">
          <input ref={file} type="file" accept=".txt,text/plain" hidden
                 onChange={(e) => { const f = e.target.files?.[0]; if (f) void upload(f); e.target.value = ""; }} />
          <button className="btn btn-small" onClick={() => file.current?.click()}><Upload size={14} /> {t("Upload cookies.txt")}</button>
          {status?.cookies.present && (
            <button className="btn btn-small" onClick={() => void run(async () => { await watchApi.deleteCookies(); void refetch(); }, t("Cookies deleted"))}>
              <Trash2 size={14} /> {t("Delete the cookies")}
            </button>
          )}
        </div>
      </div>
    </>
  );
}
