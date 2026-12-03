// Admin -> Tools -> "Publisher names". Book publishers written in many ways ("HELION SA", "Helion S.A.",
// "Helion") are made one name by the app on its own; "Wydawnictwo X" / "X Publishing" and names that differ by a letter
// wait here for one click each; a locked name is only listed; every change can be undone. Backend:
// services/publisher_names.py. places of publication and a second publisher go on their own
// (services/publisher_places.py); an unclear name (a place only, a series name with cut places) waits here with a
// proposal to apply or a name to type.
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api, type PublisherNameGroup, type PublisherNamesPlan } from "../api";
import { t } from "../i18n";
import { refreshLikeJob } from "../jobRefresh";
import { useRun, useToast } from "./Toast";
import FoldedList from "./FoldedList";

const RULES: Record<string, string> = {
  same: "the same name",
  prefix: "“Wydawnictwo” / “Dom Wydawniczy” in front",
  suffix: "“Publishing” / “Books” / “Media” / “Press” at the end",
  similar: "similar spelling — check before merging",
  list: "the shared publisher list",
  place: "place of publication, applied by you",
};

const REASONS: Record<string, string> = {
  place: "only a place of publication",
  places: "places of publication or a series name in it",
};

function shown(name: string | null): string {
  return name ?? t("(empty: only contact data)");
}

function Variants({ group }: { group: PublisherNameGroup }) {
  return (
    <div className="muted small break">
      {group.variants.map((v, i) => (
        <span key={v.name}>
          {i > 0 && "; "}
          {v.name} ({v.count})
        </span>
      ))}
    </div>
  );
}

export default function PublisherNames() {
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const [plan, setPlan] = useState<PublisherNamesPlan | null>(null);
  // 0.90: a change here shows on the book pages, lists and Dump proposals too, not only in this panel
  const changed = async () => {
    refreshLikeJob(qc, "publisher_names_pass");
    await load();
  };
  const [typed, setTyped] = useState<Record<string, string>>({});

  const load = () =>
    run(async () => {
      setPlan(await api.get<PublisherNamesPlan>("/admin/publisher-names"));
    });

  const apply = async (key: string) => {
    if (await run(() => api.post("/admin/publisher-names/apply", { key }), t("Publisher names merged"))) await changed();
  };

  const applyName = async (key: string, name: string) => {
    if (await run(() => api.post("/admin/publisher-names/apply", { key, name }), t("Name applied"))) await changed();
  };

  const dismiss = async (key: string) => {
    if (await run(() => api.post("/admin/publisher-names/dismiss", { key }), t("Hidden"))) await changed();
  };

  const undo = async (id: number) => {
    if (await run(() => api.post(`/admin/publisher-names/${id}/undo`), t("Change undone"))) await changed();
  };

  // a comic publisher of the shared list: the publisher merge (a job; it may move files into the new folder)
  const mergeListed = async (name: string, target: string) => {
    if (await run(() => api.post("/admin/publishers/merge", { target, sources: [name] }), t("Publisher merge queued — progress in the jobs panel.")))
      await load();
  };

  const runAgain = async () => {
    let already = false;
    const ok = await run(async () => {
      already = (await api.post<{ job_id: number; already: boolean }>("/admin/publisher-names/run")).already;
    });
    if (ok) toast(already ? t("The publisher names pass is already waiting or running.") : t("Publisher names pass queued — progress in the jobs panel."), already ? "info" : "success");
  };

  const groupRows = (groups: PublisherNameGroup[], id: string) =>
    groups.length === 0 ? (
      <div className="muted">{t("Nothing to review.")}</div>
    ) : (
      <FoldedList id={`publisher-names-${id}`} defaultOpen count={groups.length}>
        <div className="author-merge-list">
          {groups.map((g) => (
            <div key={g.key} className="author-merge-row">
              <div>
                <div className="break">
                  <strong>{shown(g.name)}</strong>
                </div>
                <Variants group={g} />
                <div className="muted small">{t(RULES[g.rule ?? "same"] ?? g.rule ?? "")}</div>
              </div>
              <div className="muted small">{t("{n} to change", { n: g.changes })}</div>
              <div className="row gap-s wrap">
                <button className="btn btn-small btn-primary" onClick={() => apply(g.key)}>
                  {t("Merge")}
                </button>
                <button className="btn btn-small" onClick={() => dismiss(g.key)}>
                  {t("Hide")}
                </button>
              </div>
            </div>
          ))}
        </div>
      </FoldedList>
    );

  return (
    <section className="panel" id="publisher-names">
      <div className="panel-title">{t("Publisher names")}</div>
      <p className="muted small">
        {t("Book publishers written in several ways (“HELION SA”, “Helion S.A., ul. …, tel. …”, “Helion”) become one name on their own: quotes, addresses, phone numbers, legal forms (S.A., sp. z o.o., Ltd, Inc.), places of publication (“Munich ; New York : Prestel”) and a second publisher or distributor after “;” go. “Wydawnictwo X” and “X”, “X Publishing” and “X”, names that differ by a letter and the spellings of the shared publisher list (“Marvel Comics” → “Marvel”) are only merged with your click. A locked name and an unclear one (a place only, a series name) are only listed. Every change can be undone. Comics keep their ComicVine names unless you merge them below.")}
      </p>
      <div className="row gap-s wrap center-v">
        <button className="btn" onClick={load}>
          {t("Show")}
        </button>
        <button className="btn" onClick={runAgain} title={t("Makes the same names one again, never over a name you locked or a change you undid")}>
          {t("Run again")}
        </button>
        {plan?.pending && <span className="muted small">{t("The publisher names pass has not finished yet")}</span>}
      </div>
      {plan && (
        <div className="mt">
          {plan.auto.length > 0 && (
            <>
              <p className="small"><strong>{t("Waiting for the pass")}</strong></p>
              <FoldedList id="publisher-names-auto" defaultOpen count={plan.auto.length}>
                <div className="author-merge-list">
                  {plan.auto.map((g) => (
                    <div key={g.key} className="author-merge-row">
                      <div>
                        <strong className="break">{shown(g.name)}</strong>
                        <Variants group={g} />
                      </div>
                      <div className="muted small">{t("{n} to change", { n: g.changes })}</div>
                    </div>
                  ))}
                </div>
              </FoldedList>
            </>
          )}
          <p className="small mt"><strong>{t("Merges to approve")}</strong></p>
          {groupRows(plan.merges, "merges")}
          <p className="small mt"><strong>{t("Comic publishers in the shared list")}</strong></p>
          <p className="muted small">
            {t("Publishers of comics, manga and the other libraries that the shared publisher list writes another way. Merging renames them everywhere and, with a folder template that starts with the publisher, moves their files into the new folder. An imprint stays a publisher of its own.")}
          </p>
          {(plan.listed_comics ?? []).length === 0 ? (
            <div className="muted">{t("Nothing to review.")}</div>
          ) : (
            <FoldedList id="publisher-names-listed" defaultOpen count={(plan.listed_comics ?? []).length}>
              <div className="author-merge-list">
                {(plan.listed_comics ?? []).map((c) => (
                  <div key={c.key} className="author-merge-row">
                    <div>
                      <strong className="break">{c.target}</strong>
                      <div className="muted small break">{t("Was: {name}", { name: c.name })}</div>
                      {c.parent && <div className="muted small break">{t("Imprint of {name}", { name: c.parent })}</div>}
                    </div>
                    <div className="muted small">{t("{n} to change", { n: c.comics })}</div>
                    <div className="row gap-s wrap">
                      <button className="btn btn-small btn-primary" onClick={() => mergeListed(c.name, c.target)}>
                        {t("Merge")}
                      </button>
                      <button className="btn btn-small" onClick={() => dismiss(c.key)}>
                        {t("Hide")}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </FoldedList>
          )}
          <p className="small mt"><strong>{t("Similar names")}</strong></p>
          {groupRows(plan.similar, "similar")}
          <p className="small mt"><strong>{t("Locked names to review")}</strong></p>
          {plan.locked.length === 0 ? (
            <div className="muted">{t("Nothing to review.")}</div>
          ) : (
            <FoldedList id="publisher-names-locked" defaultOpen count={plan.locked.length}>
              <div className="author-merge-list">
                {plan.locked.map((r) => (
                  <div key={r.key} className="author-merge-row">
                    <div>
                      <Link to={`/comic/${r.comic_id}`} target="_blank" className="break">
                        {r.label}
                      </Link>
                      <div className="muted small break">{r.value}</div>
                      {r.kind === "item" && <div className="muted small">{t("Dump proposal you edited")}</div>}
                    </div>
                    <div>
                      <div className="muted small">{t("Proposed")}</div>
                      <div className="break">{shown(r.proposed)}</div>
                    </div>
                    <div className="row gap-s wrap">
                      <button className="btn btn-small btn-primary" onClick={() => apply(r.key)}>
                        {t("Apply")}
                      </button>
                      <button className="btn btn-small" onClick={() => dismiss(r.key)}>
                        {t("Hide")}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </FoldedList>
          )}
          <p className="small mt"><strong>{t("Unclear names to review")}</strong></p>
          {(plan.unclear ?? []).length === 0 ? (
            <div className="muted">{t("Nothing to review.")}</div>
          ) : (
            <FoldedList id="publisher-names-unclear" defaultOpen count={plan.unclear.length}>
              <div className="author-merge-list">
                {plan.unclear.map((u) => {
                  const name = typed[u.key] ?? u.proposal ?? "";
                  return (
                    <div key={u.key} className="author-merge-row">
                      <div>
                        <strong className="break">{u.name}</strong>
                        <div className="muted small">{t(REASONS[u.reason] ?? u.reason)}</div>
                        <Link to={`/comic/${u.comic_id}`} target="_blank" className="small break">
                          {u.label}
                        </Link>
                        <div className="muted small">
                          {t("{n} books", { n: u.books })}
                          {u.locked > 0 && <> · {t("{n} locked", { n: u.locked })}</>}
                        </div>
                      </div>
                      <div>
                        <input
                          className="wide"
                          value={name}
                          placeholder={t("Publisher's name")}
                          aria-label={t("Publisher's name")}
                          onChange={(e) => setTyped((s) => ({ ...s, [u.key]: e.target.value }))}
                        />
                      </div>
                      <div className="row gap-s wrap">
                        <button className="btn btn-small btn-primary" disabled={!name.trim()} onClick={() => applyName(u.key, name)}>
                          {t("Apply")}
                        </button>
                        <button className="btn btn-small" onClick={() => dismiss(u.key)}>
                          {t("Hide")}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </FoldedList>
          )}
          <p className="small mt"><strong>{t("Changes made")}</strong></p>
          {plan.fixes.length === 0 ? (
            <div className="muted">{t("No changes to undo.")}</div>
          ) : (
            <FoldedList id="publisher-names-fixes" defaultOpen count={plan.fixes.length}>
              <div className="author-merge-list">
                {plan.fixes.map((f) => (
                  <div key={f.id} className="author-merge-row">
                    <div>
                      <strong className="break">{shown(f.name)}</strong>
                      <div className="muted small break">
                        {t("Was: {name}", { name: f.variants.map((v) => `${v.name} (${v.count})`).join("; ") })}
                      </div>
                      <div className="muted small">{t(RULES[f.kind] ?? (f.kind === "locked" ? "locked name, applied by you" : f.kind))}</div>
                    </div>
                    <div className="muted small">{t("{a} books, {b} Dump proposals", { a: f.comics, b: f.items })}</div>
                    <div className="row gap-s wrap">
                      {f.undone_at ? (
                        <span className="muted small">{t("Undone")}</span>
                      ) : (
                        <button className="btn btn-small" onClick={() => undo(f.id)}>
                          {t("Undo")}
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </FoldedList>
          )}
        </div>
      )}
    </section>
  );
}
