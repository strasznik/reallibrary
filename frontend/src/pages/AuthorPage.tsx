import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, CircleCheck, PenLine, Sparkles, Undo2 } from "lucide-react";
import { useState } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { api, type AuthorEntity, type AuthorWorkGroup, type AuthorWorks } from "../api";
import { useUser } from "../App";
import { useRun, useToast } from "../components/Toast";
import { Cover, Empty, Grid, LoadFailed } from "../components/Cards";
import LibraryIcon from "../components/LibraryIcon";
import { t } from "../i18n";
import { CREATOR_LABELS, cx, numberLabel } from "../util";

function roleLabels(roles: string[]): string {
  return roles.map((r) => t(CREATOR_LABELS[r] ?? r)).join(", ");
}

/** One series (or one item) of the person: cover, name, years, how many of the series are theirs, their role. */
function WorkCard({ group }: { group: AuthorWorkGroup }) {
  const one = group.comic;
  const to = one ? `/comic/${one.id}` : `/series/${group.series_id}`;
  const done = group.read_count > 0 && group.read_count === group.count;
  const years = group.years ? (group.years[0] === group.years[1] ? `${group.years[0]}` : `${group.years[0]}–${group.years[1]}`) : "";
  const num = one ? numberLabel(one) : "";
  // a single item of a longer series: "#3 · 1 of 12"; a series: "4 of 12" (or "4 items" when all are theirs)
  const share =
    group.series_id && group.series_count > group.count
      ? t("{n} of {total}", { n: group.count, total: group.series_count })
      : group.count > 1
        ? t("{n} items", { n: group.count })
        : "";
  const sub = [num, share, years].filter(Boolean).join(" · ");
  return (
    <Link to={to} className={cx("card", done && "is-read")}>
      <div className={cx("card-cover", !one && "stack")}>
        <Cover src={group.cover_url} alt={group.name} />
        {!one && <span className="count-pill">{group.count}</span>}
        {done && (
          <span className="read-check" title={t("Read")}>
            <CircleCheck size={20} />
          </span>
        )}
      </div>
      <div className="card-text">
        <div className="card-title" title={group.name}>
          {group.name}
        </div>
        <div className="card-sub" title={sub}>
          {sub || " "}
        </div>
        <div className="card-sub card-writer" title={roleLabels(group.roles)}>
          {roleLabels(group.roles)}
        </div>
      </div>
    </Link>
  );
}

/** 0.56: a book author as one person: the name (rename, or one of the spellings), the spellings, the note (the
 *  user's own, or the AI's on a click / in the background), merges with Undo, "Separate this spelling". */
function AuthorEntityPanel({ entity }: { entity: AuthorEntity }) {
  const user = useUser();
  const run = useRun();
  const toast = useToast();
  const qc = useQueryClient();
  const [name, setName] = useState<string | null>(null);
  const [bio, setBio] = useState<string | null>(null);
  const admin = user.is_admin;
  const refresh = () => qc.invalidateQueries({ queryKey: ["author"] });
  /** true once it is saved and shown; what was typed stays in its field until then */
  const patch = async (body: { name?: string; bio?: string }) => {
    if (!(await run(() => api.patch(`/books/authors/${entity.id}`, body), t("Saved")))) return false;
    await refresh();
    return true;
  };
  const separate = async (key: string) => {
    let res: { id: number; name: string } | null = null;
    const ok = await run(async () => {
      res = await api.post<{ id: number; name: string }>(`/books/authors/${entity.id}/separate`, { key });
    });
    if (ok && res) {
      toast(t("“{name}” is now an author of its own", { name: (res as { name: string }).name }), "success");
      refresh();
    }
  };
  const undo = async (mergeId: number) => {
    if (await run(() => api.post(`/books/author-merges/${mergeId}/undo`), t("Merge undone"))) refresh();
  };
  const writeBio = async () => {
    if (await run(() => api.post(`/books/authors/${entity.id}/bio`))) toast(t("The AI writes the note; it shows here when it is ready."), "info");
  };
  return (
    <section className="panel author-entity mb">
      {admin && (
        <div className="row gap-s wrap center-v">
          <label className="field wide">
            <span>{t("Name shown")}</span>
            <input
              value={name ?? entity.name}
              onChange={(e) => setName(e.target.value)}
              onBlur={async () => {
                const changed = name !== null && name.trim() && name.trim() !== entity.name;
                if (!changed || (await patch({ name: name.trim() }))) setName(null);
              }}
              onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLElement).blur()}
            />
          </label>
        </div>
      )}
      <div className="small mt-s">
        <span className="muted">{t("Spellings:")}</span>{" "}
        {entity.aliases.map((a) => (
          <span key={a.key} className="chip author-alias">
            {a.spelling}
            {admin && a.spelling !== entity.name && (
              <button type="button" className="btn btn-ghost btn-small" title={t("Use this spelling as the name")} onClick={() => patch({ name: a.spelling })}>
                {t("Use")}
              </button>
            )}
            {admin && entity.aliases.length > 1 && (
              <button type="button" className="btn btn-ghost btn-small" title={t("This spelling is another person: separate it with its books")} onClick={() => separate(a.key)}>
                {t("Separate")}
              </button>
            )}
          </span>
        ))}
      </div>
      {entity.merges.length > 0 && admin && (
        <div className="small mt-s">
          {entity.merges.map((m) => (
            <span key={m.id} className="chip">
              {t("Merged: {name}", { name: m.name ?? "?" })}
              <button type="button" className="btn btn-ghost btn-small" onClick={() => undo(m.id)}>
                <Undo2 size={12} /> {t("Undo")}
              </button>
            </span>
          ))}
        </div>
      )}
      <div className="mt">
        {admin && bio !== null ? (
          <div>
            <textarea className="wide" rows={4} value={bio} onChange={(e) => setBio(e.target.value)} />
            <div className="row gap-s mt-s">
              <button className="btn btn-primary btn-small" onClick={async () => { if (await patch({ bio })) setBio(null); }}>
                {t("Save")}
              </button>
              <button className="btn btn-small" onClick={() => setBio(null)}>
                {t("Cancel")}
              </button>
            </div>
          </div>
        ) : entity.bio ? (
          <p className="author-bio">
            {entity.bio}
            {entity.bio_by_ai && <span className="ai-hint" title={t("Written by the AI")}>{t("AI")}</span>}
          </p>
        ) : (
          <p className="muted small">{t("No note about this author yet.")}</p>
        )}
        {admin && bio === null && (
          <div className="row gap-s wrap">
            <button className="btn btn-small" onClick={() => setBio(entity.bio ?? "")}>
              <PenLine size={12} /> {entity.bio ? t("Edit note") : t("Write a note")}
            </button>
            <button className="btn btn-small" onClick={writeBio}>
              <Sparkles size={12} /> {t("Write with AI")}
            </button>
          </div>
        )}
      </div>
    </section>
  );
}

/** 0.35: everything one person made in the libraries (any role), grouped by library and series. Opened from an
 *  author's name anywhere in the app; Back returns to where the name was clicked. */
export default function AuthorPage() {
  const [params] = useSearchParams();
  const name = (params.get("name") ?? "").trim();
  const authorId = Number(params.get("id")) || null; // 0.56: a book author by id (merge list, filters)
  const navigate = useNavigate();
  const location = useLocation();
  const { data, isLoading, error } = useQuery({
    queryKey: ["author", name, authorId],
    queryFn: () =>
      api.get<AuthorWorks>(`/authors/works?name=${encodeURIComponent(name)}${authorId ? `&author_id=${authorId}` : ""}`),
    enabled: !!name || !!authorId,
  });
  // opened from inside the app: Back returns there; opened from a bookmark: Home
  const canGoBack = location.key !== "default";

  return (
    <div className="page author-page">
      <div className="crumbs">
        {canGoBack ? (
          <button type="button" className="btn btn-ghost btn-small author-back" onClick={() => navigate(-1)}>
            <ArrowLeft size={14} /> {t("Back")}
          </button>
        ) : (
          <Link to="/">{t("Home")}</Link>
        )}
      </div>
      <h1 className="author-name">
        <PenLine size={22} /> {data?.name ?? name}
      </h1>
      {error ? (
        <LoadFailed error={error} />
      ) : isLoading || !data ? (
        name || authorId ? <div className="page-loading" /> : <Empty>{t("Nothing found.")}</Empty>
      ) : !data.total ? (
        <>
          {data.entity && <AuthorEntityPanel key={data.entity.id} entity={data.entity} />}
          <Empty>{t("Nothing by {name} in your libraries.", { name: data.name })}</Empty>
        </>
      ) : (
        <>
          {data.entity && <AuthorEntityPanel key={data.entity.id} entity={data.entity} />}
          <div className="muted mb">
            {[
              t("{n} items in your libraries", { n: data.total }),
              data.roles.map((r) => `${t(CREATOR_LABELS[r.role] ?? r.role)} (${r.count})`).join(", "),
            ]
              .filter(Boolean)
              .join(" · ")}
          </div>
          {data.libraries.map((lib) => (
            <section key={lib.id} className="group">
              <h2 className="group-title author-library">
                <LibraryIcon kind={lib.kind} size={16} /> {lib.name} <span className="muted">{lib.count}</span>
              </h2>
              <Grid>
                {lib.groups.map((g) => (
                  <WorkCard key={g.series_id ?? `c${g.comic?.id}`} group={g} />
                ))}
              </Grid>
            </section>
          ))}
        </>
      )}
    </div>
  );
}
