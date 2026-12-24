import { Download, Pencil, Sparkles } from "lucide-react";
import { useRef, useState } from "react";
import { api, ApiError, type WebSourcesInfo } from "../api";
import { getLang, t } from "../i18n";
import { useAiProvider } from "./AiProviderChooser";
import { useCapability } from "./useCapability";
import { useRun } from "./Toast";
import WebSources from "./WebSources";

type Source = "comicvine" | "ai" | "edit";
type Draft = { text: string; source: string; provider?: string; web?: WebSourcesInfo | null };
const SOURCE_LABEL: Record<string, string> = {
  comicvine: "Proposal from ComicVine",
  "comicvine-series": "Proposal from ComicVine (the series' text)",
  ai: "Proposal from the AI — check it before saving",
  edit: "Your text",
};

/**
 * A description with "fill from ComicVine / AI" buttons. A proposal is never saved by itself: it opens in an
 * editable box, and only "Save" stores it (as an ordinary edit, so scans and ComicVine keep it).
 */
export default function DescriptionPanel({
  title,
  text,
  note,
  describeUrl,
  onSave,
  canEdit,
  onNoText,
  noComicVine,
}: {
  title: string;
  text: string | null;
  /** small grey remark under the text, e.g. where a fallback text comes from */
  note?: string | null;
  /** POST endpoint returning {text, source} for ?source=comicvine|ai */
  describeUrl: string;
  /** `source` is where the saved text came from ("ai", "comicvine", "edit"); `provider` the AI provider used */
  onSave: (text: string, source: string, provider?: string) => Promise<unknown>;
  canEdit: boolean;
  /** called instead of the error toast when ComicVine has no text (404), e.g. to offer another source */
  onNoText?: () => void;
  /** books and artbooks: ComicVine does not catalogue them, so only the AI and hand edits remain */
  noComicVine?: boolean;
}) {
  const run = useRun();
  const [draft, setDraft] = useState<Draft | null>(null);
  // an answer that came while the user writes a text of their own: offered under it, never put over it
  const [offered, setOffered] = useState<Draft | null>(null);
  const writing = useRef(false);
  writing.current = draft !== null;
  const [busy, setBusy] = useState<Source | null>(null);
  const pickAi = useAiProvider();
  const aiCap = useCapability("ai");
  const cvCap = useCapability("comicvine");

  const propose = async (source: Exclude<Source, "edit">) => {
    let provider = "";
    let providerId: string | undefined;
    if (source === "ai") {
      const id = await pickAi(); // several providers: ask which one first
      if (!id) return;
      providerId = id;
      provider = `&provider=${encodeURIComponent(id)}`;
    }
    setBusy(source);
    await run(async () => {
      try {
        const r = await api.post<{ text: string; source: string; web?: WebSourcesInfo | null }>(`${describeUrl}?source=${source}&lang=${getLang()}${provider}`);
        (writing.current ? setOffered : setDraft)({ ...r, provider: providerId });
      } catch (err) {
        if (source !== "comicvine" || !onNoText || !(err instanceof ApiError) || err.status !== 404) throw err;
        onNoText();
      }
    });
    setBusy(null);
  };
  const save = async () => {
    if (!draft) return;
    if (await run(() => onSave(draft.text.trim(), draft.source, draft.provider), t("Description saved"))) {
      setDraft(null);
      setOffered(null);
    }
  };
  /** the offered text in the box; with none, the box closes ("Discard") */
  const showOffered = () => {
    setDraft(offered);
    setOffered(null);
  };

  const actions = canEdit && (
    <div className="description-actions">
      {aiCap.show && (
        <button
          type="button"
          className="btn btn-small btn-primary"
          disabled={busy !== null || aiCap.disabled}
          onClick={() => propose("ai")}
          title={aiCap.hint || t("The AI writes a proposal; you review it before saving")}
        >
          <Sparkles size={14} /> {busy === "ai" ? t("Writing…") : t("Description from AI")}
        </button>
      )}
      {!noComicVine && cvCap.show && (
        <button type="button" className="btn btn-small" disabled={busy !== null || cvCap.disabled} title={cvCap.hint || undefined}
                onClick={() => propose("comicvine")}>
          <Download size={14} /> {busy === "comicvine" ? t("Fetching…") : t("Description from ComicVine")}
        </button>
      )}
      <button type="button" className="btn btn-small" onClick={() => setDraft({ text: text ?? "", source: "edit" })}>
        <Pencil size={14} /> {t("Edit description")}
      </button>
    </div>
  );

  return (
    <section className="panel description-panel">
      <div className="panel-title">{title}</div>
      {draft ? (
        <div className="description-field editing">
          <div className="muted small">
            {t(SOURCE_LABEL[draft.source] ?? draft.source)} {draft.web && <WebSources web={draft.web} />}
          </div>
          <textarea rows={5} value={draft.text} onChange={(e) => setDraft({ ...draft, text: e.target.value })} autoFocus />
          {offered && (
            <div className="muted small row gap-s wrap center-v" role="status">
              <span>{t("Your text stays. Another one came meanwhile:")} {t(SOURCE_LABEL[offered.source] ?? offered.source)}</span>
              <button type="button" className="btn btn-small" onClick={showOffered}>{t("Show it instead of yours")}</button>
            </div>
          )}
          <div className="description-actions">
            <button className="btn btn-primary btn-small" onClick={save}>
              {t("Save description")}
            </button>
            <button className="btn btn-small" onClick={showOffered}>
              {t("Discard")}
            </button>
          </div>
        </div>
      ) : (
        <div className="description-field">
          {text ? (
            <p className="description">{text}</p>
          ) : (
            <p className="muted small description-empty">
              {!canEdit
                ? t("No description yet.")
                : noComicVine
                  ? t("No description yet. Let the AI propose one, or write your own.")
                  : t("No description yet. Fetch one from ComicVine, let the AI propose one, or write your own.")}
            </p>
          )}
          {text && note && <div className="muted small">{note}</div>}
          {actions}
        </div>
      )}
    </section>
  );
}
