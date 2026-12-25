import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, Combine, Sparkles, Undo2, X } from "lucide-react";
import { useState } from "react";
import { api, ApiError } from "../api";
import { getLang, t } from "../i18n";
import { TAG_KIND_LABELS } from "../util";
import { useCapability } from "./useCapability";
import { useAiProvider } from "./AiProviderChooser";
import FoldedList from "./FoldedList";
import SelectAll from "./SelectAll";
import { Confirm } from "./Modal";
import { useToast } from "./Toast";
import { useLog } from "./useLog";

interface MergeProposal {
  id: number;
  kind: string;
  target: string;
  target_comics: number;
  members: { name: string; comics: number }[];
  notes: string | null;
  source: string | null;
}

interface MergeLog {
  id: number;
  target: string;
  members: string[];
  comics: number;
  by: string | null;
  created_at: string | null;
  undone_at: string | null;
}

/**
 * 0.37 (Admin → Updates): the AI groups near-duplicate tags ("Spider-Man", "Spiderman"), one kind of tags (universes,
 * characters, teams, …) at a time; each group waits here.
 * "Merge" (with the name to keep, editable, and the members ticked) moves the comics to one tag; every merge is
 * listed below with "Undo", which gives the old tags back to exactly the comics that had them.
 */
export default function TagCleanupPanel() {
  const qc = useQueryClient();
  const toast = useToast();
  const pickAi = useAiProvider();
  const aiCap = useCapability("ai");
  const { data: proposals } = useQuery({ queryKey: ["tag-merge-proposals"], queryFn: () => api.get<MergeProposal[]>("/tags/merge-proposals") });
  const merges = useLog<MergeLog>({ queryKey: ["tag-merges"], url: "/tags/merges" });
  const [targets, setTargets] = useState<Record<number, string>>({});
  const [dropped, setDropped] = useState<Record<number, Set<string>>>({});
  const [busy, setBusy] = useState<number | null>(null);
  const [undoing, setUndoing] = useState<MergeLog | null>(null);
  const [dropping, setDropping] = useState<MergeProposal | null>(null);
  const refresh = () => {
    for (const k of ["tag-merge-proposals", "tag-merges", "tags"]) qc.invalidateQueries({ queryKey: [k] });
  };
  const fail = (err: unknown) => toast(err instanceof ApiError ? err.message : t("Error"), "error");

  const start = async () => {
    const provider = await pickAi();
    if (!provider) return;
    try {
      const res = await api.post<{ tags: number; calls: number }>("/tags/cleanup", { provider, lang: getLang() });
      toast(t("The AI looks through {n} tags in {calls} calls — progress in the jobs panel", { n: res.tags, calls: res.calls }), "success");
    } catch (err) {
      fail(err);
    }
  };

  const merge = async (p: MergeProposal) => {
    const target = (targets[p.id] ?? p.target).trim();
    const members = [p.target, ...p.members.map((m) => m.name)].filter((n) => !dropped[p.id]?.has(n) && n !== target);
    if (!target || !members.length) return toast(t("Tick at least one tag to merge into the name to keep"), "error");
    setBusy(p.id);
    try {
      const res = await api.post<{ comics: number; target: string }>("/tags/merge", { target, members, proposal_id: p.id });
      toast(t("Merged into {name}: {n} comics", { name: res.target, n: res.comics }), "success");
    } catch (err) {
      fail(err);
    }
    setBusy(null);
    refresh();
  };

  const reject = async (p: MergeProposal) => {
    setBusy(p.id);
    try {
      await api.post("/tags/merge-proposals/reject", { ids: [p.id] });
    } catch (err) {
      fail(err);
    }
    setBusy(null);
    refresh();
  };

  // 0.62: the whole proposed set deleted from every comic and remembered as ignored (no source adds them
  // again), as one cleanup job; the proposal is closed. Unticked tags of the set stay.
  const setNames = (p: MergeProposal) =>
    [{ name: p.target, comics: p.target_comics }, ...p.members].filter((m) => !dropped[p.id]?.has(m.name));
  const dropAll = async (p: MergeProposal) => {
    const names = setNames(p).map((m) => m.name);
    if (!names.length) return toast(t("Tick at least one tag"), "error");
    const res = await api.post<{ items: number }>("/tags/delete-many", { names });
    await api.post("/tags/merge-proposals/reject", { ids: [p.id] });
    toast(t("Deleting {n} tags and ignoring them — progress in the jobs panel", { n: res.items }), "success");
    refresh();
  };

  const toggle = (id: number, name: string, on: boolean) =>
    setDropped((prev) => {
      const next = new Set(prev[id] ?? []);
      if (on) next.delete(name);
      else next.add(name);
      return { ...prev, [id]: next };
    });

  return (
    <section className="panel">
      <div className="panel-title">{t("Duplicate tags")}</div>
      <p className="muted small">
        {t("The AI groups tags that mean the same (spelling, a real name with the hero name, Polish and English names). Nothing changes until you merge a group; every merge can be undone.")}
      </p>
      {aiCap.show && (
        <button className="btn btn-small" onClick={start} disabled={aiCap.disabled}
                title={aiCap.hint || t("About 250 tags per AI call (Admin → Metadata and AI); you review the groups here.")}>
          <Sparkles size={14} /> {t("Find duplicate tags with AI")}
        </button>
      )}
      {!!proposals?.length && (
        <FoldedList id="tag-merge-proposals" count={proposals.length}>
          <ul className="tag-merge-list">
            {proposals.map((p) => (
              <li key={p.id} className="tag-merge">
                <label className="field">
                  <span>{t("Name to keep")}</span>
                  <input value={targets[p.id] ?? p.target} onChange={(e) => setTargets({ ...targets, [p.id]: e.target.value })} />
                </label>
                <div className="row gap-s wrap small">
                  {[{ name: p.target, comics: p.target_comics }, ...p.members].filter((m) => m.comics > 0).map((m) => (
                    <label key={m.name} className="check">
                      <input type="checkbox" checked={!dropped[p.id]?.has(m.name)} onChange={(e) => toggle(p.id, m.name, e.target.checked)} />
                      {m.name} <span className="muted">({t("{n} comics", { n: m.comics })})</span>
                    </label>
                  ))}
                  {p.members.filter((m) => m.comics > 0).length > 1 && (
                    <SelectAll
                      onAll={() => setDropped((prev) => ({ ...prev, [p.id]: new Set() }))}
                      onNone={() => setDropped((prev) => ({ ...prev, [p.id]: new Set([p.target, ...p.members.map((m) => m.name)]) }))}
                    />
                  )}
                </div>
                {(p.kind !== "tag" || p.notes) && (
                  <p className="muted small">
                    {[
                      p.kind !== "tag" && t(TAG_KIND_LABELS[p.kind] ?? p.kind),
                      p.source === "genre-names" ? t("one genre under several names") : p.notes,
                    ].filter(Boolean).join(" · ")}
                  </p>
                )}
                <div className="row gap-s wrap">
                  <button className="btn btn-small btn-primary" disabled={busy === p.id} onClick={() => merge(p)}>
                    <Combine size={14} /> {t("Merge")}
                  </button>
                  <button className="btn btn-small btn-ghost" disabled={busy === p.id} onClick={() => reject(p)}>
                    <X size={14} /> {t("Reject")}
                  </button>
                  {p.kind === "tag" && (
                    <button
                      className="btn btn-small btn-danger-ghost"
                      disabled={busy === p.id}
                      onClick={() => setDropping(p)}
                      title={t("Delete every ticked tag of this set from all comics and ignore them from now on")}
                    >
                      <Ban size={14} /> {t("Delete the whole set and ignore")}
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </FoldedList>
      )}
      {proposals && !proposals.length && <p className="muted small">{t("No duplicate tags waiting for review.")}</p>}
      {merges.total > 0 && (
        <>
          <div className="strong small mt">{t("Recent merges")}</div>
          <FoldedList id="tag-merges" count={merges.total}>
            <ul className="tag-merge-log small">
              {merges.rows.map((m) => (
                <li key={m.id} className={m.undone_at ? "muted" : undefined}>
                  <span className="grow">
                    {m.members.join(", ")} → <span className="strong">{m.target}</span> · {t("{n} comics", { n: m.comics })}
                    {m.undone_at && <> · {t("undone")}</>}
                  </span>
                  {!m.undone_at && (
                    <button className="btn btn-small btn-ghost" onClick={() => setUndoing(m)}>
                      <Undo2 size={14} /> {t("Undo")}
                    </button>
                  )}
                </li>
              ))}
            </ul>
            {merges.foot}
          </FoldedList>
        </>
      )}
      {dropping && (
        <Confirm
          title={t("Delete these tags and ignore them?")}
          text={t("{tags} disappear from {n} comics and are not added again by scans, ComicVine or the AI. A deleted tag comes back only if you remove it from the ignored list (Tags page).", {
            tags: setNames(dropping).map((m) => m.name).join(", "),
            n: setNames(dropping).reduce((sum, m) => sum + m.comics, 0),
          })}
          confirmLabel={t("Delete and ignore")}
          danger
          onClose={() => setDropping(null)}
          onConfirm={() => dropAll(dropping)}
        />
      )}
      {undoing && (
        <Confirm
          title={t("Undo this merge?")}
          text={t("{members} come back on exactly the comics that had them; {target} leaves the comics that did not have it before.", {
            members: undoing.members.join(", "),
            target: undoing.target,
          })}
          confirmLabel={t("Undo")}
          onClose={() => setUndoing(null)}
          onConfirm={async () => {
            try {
              const res = await api.post<{ comics: number }>(`/tags/merges/${undoing.id}/undo`);
              toast(t("Merge undone: {n} comics", { n: res.comics }), "success");
            } catch (err) {
              fail(err);
            }
            refresh();
          }}
        />
      )}
    </section>
  );
}
