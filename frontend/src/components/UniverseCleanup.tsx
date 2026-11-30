// 1.3: "Tidy tags" (admins, Tags page): tags are universes. The preview comes from the server (nothing written);
// "Apply" is one job that logs every change, each run can be undone. Logic in backend/app/services/universe_cleanup.py.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RotateCcw, Sparkles } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { dateTime } from "../util";
import { Confirm } from "./Modal";
import { useRun, useToast } from "./Toast";

interface Row {
  name: string;
  targets?: string[];
  comics: number;
  kept_on?: number;
}
interface Group {
  tags: number;
  comics: number;
  rows: Row[];
}
interface Counts {
  tags: number;
  links: number;
  comics: number;
}
interface Run {
  id: number;
  by: string | null;
  summary: Record<string, number>;
  created_at: string | null;
  undone_at: string | null;
}
export interface UniversePreview {
  options: Options;
  before: Counts;
  after: Counts;
  merge: Group;
  remove: Group;
  junk: Group;
  owner: Group;
  user: Group;
  books: Group & { to_genre: boolean };
  add: { links: number; comics: number; rows: { name: string; comics: number }[] };
  kept_on_comics: number;
  suggestions: number;
  comics_losing: number;
  comics_losing_all: number;
  comics_changed: number;
  runs: Run[];
}
interface Options {
  books_to_genre: boolean;
  owner_too: boolean;
  dismiss_suggestions: boolean;
}

function Rows({ title, hint, group, arrow }: { title: string; hint?: string; group: Group; arrow?: boolean }) {
  if (!group.tags) return null;
  return (
    <section className="cleanup-group">
      <div className="cleanup-group-head">
        <b>{title}</b> <span className="muted small">{t("{a} tags on {b} comics", { a: group.tags, b: group.comics })}</span>
      </div>
      {hint && <p className="muted small">{hint}</p>}
      <ul className="cleanup-rows">
        {group.rows.map((r) => (
          <li key={r.name}>
            <span className="mono">{r.name}</span>
            {arrow && !!r.targets?.length && <> → <b>{r.targets.join(", ")}</b></>}
            <span className="muted small"> · {r.comics}</span>
            {!!r.kept_on && <span className="muted small"> · {t("stays on {n} comics you edited", { n: r.kept_on })}</span>}
          </li>
        ))}
        {group.tags > group.rows.length && <li className="muted small">{t("… and {n} more", { n: group.tags - group.rows.length })}</li>}
      </ul>
    </section>
  );
}

export default function UniverseCleanup() {
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<Options>({ books_to_genre: false, owner_too: false, dismiss_suggestions: true });
  const [confirm, setConfirm] = useState(false);
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const query = new URLSearchParams(Object.entries(options).map(([k, v]) => [k, String(v)])).toString();
  const { data, isFetching } = useQuery({
    queryKey: ["universe-cleanup", options],
    queryFn: () => api.get<UniversePreview>(`/tags/universe-cleanup?${query}`),
    enabled: open,
  });
  const option = (key: keyof Options, label: string) => (
    <label className="check">
      <input type="checkbox" checked={options[key]} onChange={() => setOptions({ ...options, [key]: !options[key] })} />
      {label}
    </label>
  );
  const nothing = data && !data.merge.tags && !data.remove.tags && !data.junk.tags && !data.add.links && !data.suggestions
    && !(data.books.to_genre && data.books.tags);
  const apply = async () => {
    await api.post("/tags/universe-cleanup/apply", options);
    toast(t("Tidying the tags — progress in the jobs panel"), "success");
    qc.invalidateQueries({ queryKey: ["jobs"] });
  };
  const undo = (id: number) =>
    run(async () => {
      await api.post(`/tags/universe-cleanup/runs/${id}/undo`);
      qc.invalidateQueries({ queryKey: ["jobs"] });
    }, t("Taking the tag tidy-up back — progress in the jobs panel"));

  return (
    <details className="panel tag-cleanup" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary className="panel-title">
        <Sparkles size={16} /> {t("Tidy tags: universes only")}
      </summary>
      <p className="muted small">
        {t("A tag names the universe, the franchise or the main character an item belongs to (Spider-Man, Hulk, Power Rangers, Star Wars), the same for comics, manga and books. Characters, teams, places, story arcs and genres from ComicVine and ComicInfo.xml stay as details of each comic. Nothing changes until you apply; every run can be undone here, merges also under Recent merges.")}
      </p>
      <div className="row gap-s wrap center-v">
        {option("dismiss_suggestions", t("Dismiss waiting suggestions of names that are no tags"))}
        {option("owner_too", t("Also re-spell tags you wrote yourself when they name a universe"))}
        {option("books_to_genre", t("Move book subjects (Fantasy, Poradnik, …) to the genres"))}
      </div>
      {!data ? (
        open && <div className="page-loading" />
      ) : (
        <>
          <p>
            {t("Tags: {a} now, {b} after; on {c} comics now, {d} after.", { a: data.before.tags, b: data.after.tags, c: data.before.comics, d: data.after.comics })}{" "}
            <span className="muted small">
              {t("{a} comics change, {b} lose a tag, {c} keep no tag at all.", { a: data.comics_changed, b: data.comics_losing, c: data.comics_losing_all })}
            </span>
          </p>
          <div className="row gap-s wrap center-v sticky-actions">
            <button className="btn btn-primary" disabled={!!nothing || isFetching} onClick={() => setConfirm(true)}>
              {t("Tidy tags")}
            </button>
            {isFetching && <span className="muted small">{t("Loading…")}</span>}
            {nothing && <span className="muted">{t("Nothing to tidy.")}</span>}
          </div>
          <Rows title={t("Merged into their universe")} group={data.merge} arrow />
          {!!data.add.links && (
            <Rows
              title={t("Added from series names")}
              group={{ tags: data.add.rows.length, comics: data.add.comics, rows: data.add.rows }}
            />
          )}
          <Rows title={t("Removed: no universe")} group={data.remove} />
          <Rows title={t("Removed: markers, issue and scan names, editions")} group={data.junk} />
          <Rows
            title={data.books.to_genre ? t("Moved to the genres: book subjects") : t("Kept: book subjects")}
            group={data.books}
          />
          <Rows
            title={t("Kept: written by you")}
            hint={t("Merge targets you chose and names written with capitals. With the option above, those naming a universe are re-spelled.")}
            group={data.owner}
            arrow
          />
          <Rows title={t("Kept: on comics whose tags you edited")} group={data.user} />
          {!!data.suggestions && <p className="muted small">{t("Waiting suggestions dismissed: {n}", { n: data.suggestions })}</p>}
          {!!data.runs.length && (
            <section className="cleanup-group">
              <div className="cleanup-group-head">
                <b>{t("Earlier tidy-ups")}</b>
              </div>
              <ul className="cleanup-rows">
                {data.runs.map((r) => (
                  <li key={r.id} className="row gap-s center-v">
                    <span>{dateTime(r.created_at)}</span>
                    <span className="muted small">{t("{n} comics", { n: r.summary.comics ?? 0 })}</span>
                    {r.undone_at ? (
                      <span className="muted small">{t("undone")}</span>
                    ) : (
                      <button className="btn btn-small btn-ghost" onClick={() => undo(r.id)}>
                        <RotateCcw size={14} /> {t("Undo")}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
      {confirm && data && (
        <Confirm
          title={t("Tidy the tags?")}
          text={
            <p>
              {t("{a} tags merged into universes, {b} removed, {c} universe tags added, on {d} comics. Sidecars are rewritten; files inside the archives are not. You can undo it here.", { a: data.merge.tags, b: data.remove.tags + data.junk.tags, c: data.add.links, d: data.comics_changed })}
            </p>
          }
          confirmLabel="Tidy tags"
          onConfirm={apply}
          onClose={() => setConfirm(false)}
        />
      )}
    </details>
  );
}
