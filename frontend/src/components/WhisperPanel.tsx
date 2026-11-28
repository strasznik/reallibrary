// Admin -> Libraries -> Subtitles (Whisper) (#whisper): the LOCAL Whisper server that makes SRT
// subtitles for video lessons. The server refuses an address outside your own network (the audio never goes to a cloud
// service). The API key is never sent back (``api_key_set`` + its last 4 characters): an empty field keeps it.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Captions, PlugZap } from "lucide-react";
import { useEffect, useState } from "react";
import { api, type WhisperSettings } from "../api";
import { t } from "../i18n";
import { LANGUAGES } from "../util";
import { useRun } from "./Toast";

type Draft = Pick<WhisperSettings, "url" | "model" | "language">;

export default function WhisperPanel() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({ queryKey: ["whisper"], queryFn: () => api.get<WhisperSettings>("/admin/whisper") });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [key, setKey] = useState("");
  const [clear, setClear] = useState(false);
  const [testing, setTesting] = useState(false);
  const [health, setHealth] = useState<{ ok: boolean; model: string; loaded: boolean } | null>(null);
  useEffect(() => {
    if (data && !draft) setDraft({ url: data.url, model: data.model, language: data.language });
  }, [data, draft]);
  if (!data || !draft) return null;
  const set = <K extends keyof Draft>(k: K, value: Draft[K]) => setDraft({ ...draft, [k]: value });
  const save = () =>
    run(async () => {
      const res = await api.put<WhisperSettings>("/admin/whisper", { ...draft, api_key: key, clear_api_key: clear });
      qc.setQueryData(["whisper"], res);
      qc.invalidateQueries({ queryKey: ["video"] });
      setDraft({ url: res.url, model: res.model, language: res.language });
      setKey("");
      setClear(false);
    }, t("Saved"));
  const test = async () => {
    setTesting(true);
    setHealth(null);
    await run(async () => {
      setHealth(await api.post<{ ok: boolean; model: string; loaded: boolean }>("/admin/whisper/test", {
        url: draft.url, api_key: key || null,
      }));
    });
    setTesting(false);
  };
  return (
    <section className="panel admin-section" id="whisper" data-testid="whisper-panel">
      <div className="panel-title">
        <Captions size={16} /> {t("Subtitles (Whisper)")}
      </div>
      <p className="small muted">
        {t("Video lessons get SRT subtitles from a Whisper server in your own network. Only a private, loopback or link-local address (or a .local or single-label name that resolves to one) is accepted: the audio never goes to a cloud service.")}
      </p>
      {!data.ffmpeg && <div className="alert alert-warn small">{t("ffmpeg is not installed: subtitles cannot be made")}</div>}
      {!data.configured && <div className="alert alert-warn small">{t("Not set up: no subtitles can be made until the server address is saved.")}</div>}
      <div className="form-grid">
        <label className="field">
          <span>{t("Whisper server")}</span>
          <input value={draft.url} onChange={(e) => set("url", e.target.value)} placeholder="http://192.168.1.20:8000" autoComplete="off"
                 data-testid="whisper-url" />
        </label>
        <label className="field">
          <span>{t("Model")}</span>
          <input value={draft.model} onChange={(e) => set("model", e.target.value)} placeholder="small" autoComplete="off" data-testid="whisper-model" />
        </label>
        <label className="field">
          <span>{t("Default language")}</span>
          <select value={draft.language} onChange={(e) => set("language", e.target.value)} data-testid="whisper-language">
            <option value="">{t("Detect automatically")}</option>
            {LANGUAGES.map(([code, name]) => <option key={code} value={code}>{t(name)}</option>)}
          </select>
          <span className="small muted">{t("A course can have its own language (Edit on the course page).")}</span>
        </label>
        <label className="field">
          <span>{t("API key (optional)")}</span>
          <input type="password" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="new-password" data-testid="whisper-key"
                 placeholder={data.api_key_set ? t("stored ({hint}) — leave empty to keep it", { hint: data.api_key_hint || "…" }) : ""} />
        </label>
      </div>
      {data.api_key_set && (
        <label className="check small">
          <input type="checkbox" checked={clear} onChange={(e) => setClear(e.target.checked)} /> {t("Remove the stored API key")}
        </label>
      )}
      <div className="row gap-s wrap center-v mt">
        <button className="btn btn-primary" onClick={save} data-testid="whisper-save">{t("Save")}</button>
        <button className="btn" onClick={test} disabled={testing || !draft.url.trim()} data-testid="whisper-test">
          <PlugZap size={14} /> {testing ? t("Testing…") : t("Test connection")}
        </button>
        {health && (
          <span className={health.ok ? "small ok-text" : "small warn-text"} data-testid="whisper-health">
            {health.ok
              ? health.loaded
                ? t("Connected: model {name} is loaded", { name: health.model || "?" })
                : t("Connected: model {name} is not loaded yet (the first lesson loads it)", { name: health.model || "?" })
              : t("The server answered but says it is not ready")}
          </span>
        )}
      </div>
    </section>
  );
}
