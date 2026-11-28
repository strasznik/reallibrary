import { useQueryClient } from "@tanstack/react-query";
import { Check, Globe, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { useRun } from "./Toast";

/** 0.79: the book AI's universe proposal for a series without a universe (admins): "Accept" sets it as the user's
 *  (POST /books/universes/set), "No" drops the proposal. Nothing changes until he clicks. */
export function UniverseProposal({ seriesId, name }: { seriesId: number; name: string }) {
  const qc = useQueryClient();
  const run = useRun();
  const [busy, setBusy] = useState(false);
  const act = async (accept: boolean) => {
    setBusy(true);
    const ok = await run(() =>
      accept
        ? api.post("/books/universes/set", { universe: name, series_ids: [seriesId] })
        : api.post("/books/universes/proposals/dismiss", { series_ids: [seriesId] }),
    );
    setBusy(false);
    if (ok) qc.invalidateQueries();
  };
  return (
    <div className="universe-proposal small">
      <Sparkles size={13} /> {t("The AI proposes the universe")}{" "}
      <span className="chip chip-universe">
        <Globe size={13} /> {name}
      </span>
      <button className="btn btn-small" disabled={busy} onClick={() => act(true)}>
        <Check size={14} /> {t("Accept")}
      </button>
      <button className="btn btn-small btn-ghost" disabled={busy} onClick={() => act(false)} aria-label={t("Dismiss the proposal")}>
        <X size={14} /> {t("No")}
      </button>
    </div>
  );
}
