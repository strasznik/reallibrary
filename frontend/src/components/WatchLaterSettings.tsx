// EXPERIMENTAL Watch later: its group in Admin -> Settings (Advanced): the switch, the quality, the size cap, the list
// style, the summary's default prompt, yt-dlp's version with the update hint, the optional cookies file.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Cookie, Trash2, Upload } from "lucide-react";
import { useRef, useState } from "react";
import { Link } from "react-router";
import { watchApi, type Settings } from "../api";
import { t } from "../i18n";
import { cx, fileDate } from "../util";
import { qualityLabel } from "../watchLater";
import { WATCH_STYLES } from "../watchStyles";
import { NumberSetting, reg, Toggle, type SaveSettings } from "./SettingControls";
import { useRun } from "./Toast";

const QUALITIES = [360, 480, 720, 1080, 1440, 2160];

export default function WatchLaterSettings({ s, save }: { s: Settings; save: SaveSettings }) {
  const qc = useQueryClient();
  const run = useRun();
  const file = useRef<HTMLInputElement>(null);
  const { data: status, refetch } = useQuery({ queryKey: ["watch-later-admin"], queryFn: () => watchApi.admin() });
  const quality = reg("watch_later_quality", "watch-later");
  const style = reg("watch_later_style", "watch-later");
  const prompt = reg("watch_later_prompt", "watch-later");
  const [draft, setDraft] = useState<string | null>(null);
  const shownPrompt = draft ?? s.watch_later_prompt ?? "";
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
          {t("There is no Watch later library yet: add one in")} <Link to="/admin/libraries#watch-later">{t("Admin → Libraries")}</Link>.
        </p>
      )}
      <Toggle {...reg("watch_later_download", "watch-later")} checked={s.watch_later_download === true}
              onChange={(v) => void saved({ watch_later_download: v })} />
      <div id={quality.id} className="toggle-row">
        <div>
          <div className="strong">{quality.label}</div>
          <div className="muted small">{quality.hint}</div>
        </div>
        <select className="watch-setting-select" value={s.watch_later_quality ?? 1080} onChange={(e) => void saved({ watch_later_quality: Number(e.target.value) })} aria-label={quality.label}>
          {QUALITIES.map((q) => <option key={q} value={q}>{qualityLabel(q)}</option>)}
        </select>
      </div>
      <NumberSetting {...reg("watch_later_max_mb", "watch-later")} value={s.watch_later_max_mb ?? 4096}
                     onSave={(v) => saved({ watch_later_max_mb: v })} suffix="MB" />
      <div id={style.id} className="toggle-row">
        <div>
          <div className="strong">{style.label}</div>
          <div className="muted small">{style.hint}</div>
        </div>
        <div className="segmented small" role="radiogroup" aria-label={style.label}>
          {WATCH_STYLES.map((x) => (
            <button key={x.id} type="button" role="radio" aria-checked={(s.watch_later_style ?? "study") === x.id}
                    className={cx((s.watch_later_style ?? "study") === x.id && "active")} title={t(x.hint)}
                    onClick={() => void saved({ watch_later_style: x.id })}>
              {t(x.label)}
            </button>
          ))}
        </div>
      </div>
      <div id={prompt.id} className="list-setting">
        <div className="strong">{prompt.label}</div>
        <div className="muted small">{prompt.hint}</div>
        <textarea rows={6} value={shownPrompt} maxLength={4000} onChange={(e) => setDraft(e.target.value)}
                  placeholder={t("The built-in prompt")} aria-label={prompt.label} />
        <div className="row gap-s wrap">
          <button className="btn btn-small" disabled={draft === null} onClick={() => void saved({ watch_later_prompt: shownPrompt }).then(() => setDraft(null))}>
            {t("Save")}
          </button>
          {(s.watch_later_prompt || draft) && (
            <button className="btn btn-small" onClick={() => void saved({ watch_later_prompt: "" }).then(() => setDraft(null))}>
              {t("Back to the built-in prompt")}
            </button>
          )}
        </div>
      </div>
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
          <div className="muted small">
            {t("Some videos need a signed-in YouTube session. Upload a cookies.txt (Netscape format) exported from your browser: only its YouTube and Google lines are kept, on the server only, never shown again. It is your account at risk: YouTube may limit or block an account used this way. Delete it when you no longer need it.")}
          </div>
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
