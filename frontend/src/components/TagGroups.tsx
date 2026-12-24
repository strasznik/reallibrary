import { useQuery } from "@tanstack/react-query";
import { Globe, PenLine, Plus, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api, type AuthStatus, type FrontLine as FrontLineData } from "../api";
import { Confirm } from "./Modal";
import { t } from "../i18n";
import { createSerial } from "../serial";
import { CREATOR_LABELS, TAG_KIND_LABELS } from "../util";
import { AuthorLinks, authorPath } from "./AuthorLinks";
import { universePath } from "../bookUniverses";

const KIND_ORDER = Object.keys(TAG_KIND_LABELS);

/** Your own tags (kind "tag"): add and remove them in place, one after the other. Each answers false when it was not
 *  saved. */
export interface OwnTagsEditor {
  add: (name: string) => Promise<unknown>;
  remove: (name: string) => Promise<unknown>;
  /** placeholder of the add field, e.g. "Add a tag to every comic in the series" */
  placeholder?: string;
}

function AddTag({ onAdd, placeholder }: { onAdd: (name: string) => Promise<unknown>; placeholder?: string }) {
  const [value, setValue] = useState("");
  // the field stays free for the next tag while this one is saved; a tag that was not saved comes back into it
  const submit = async () => {
    const name = value.trim();
    if (!name) return;
    setValue("");
    if ((await onAdd(name)) === false) setValue((typed) => typed || name);
  };
  return (
    <form
      className="add-tag"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <input value={value} onChange={(e) => setValue(e.target.value)} placeholder={placeholder ?? t("Add a tag")} />
      <button className="icon-btn" disabled={!value.trim()} aria-label={t("Add a tag")} title={t("Add a tag")}>
        <Plus size={16} />
      </button>
    </form>
  );
}

/** 0.35: whether deleting a tag asks first (Admin -> Settings "Ask before deleting a tag", off by default). */
export function useConfirmTagDelete(): boolean {
  const { data } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  return !!data?.confirm_tag_delete;
}

/** Universe, main characters and main writer: what the series is about at a glance. */
export function FrontLine({ front }: { front?: FrontLineData }) {
  if (!front || (!front.universe && !front.heroes.length && !front.creators.length)) return null;
  return (
    <div className="front-line">
      {front.universe && front.universe_books ? (
        // 0.79: a book series' universe: its books across cycles and authors
        <Link className="chip chip-universe" to={universePath(front.universe)} title={t("Books of this universe")}>
          <Globe size={13} /> {front.universe}
        </Link>
      ) : front.universe && (
        <span className="chip chip-universe" title={t("Universe")}>
          <Globe size={13} /> {front.universe}
        </span>
      )}
      {front.heroes.map((name) => (
        <Link key={name} className="chip chip-hero" to={`/tags/${encodeURIComponent(name)}?details=1`} title={t("Main character")}>
          {name}
        </Link>
      ))}
      {front.creators.map((name) => (
        <Link key={name} className="chip chip-creator" to={authorPath(name)} title={t("Other works by {name}", { name })}>
          <PenLine size={13} /> {name}
        </Link>
      ))}
    </div>
  );
}

/** Tags grouped by kind (characters, teams, arcs, ...), each a link to the comics with that tag.
 *  With `own`, your tags can be added and removed right here. With `fold`, only your own tags show until
 *  "Show all tags" (ComicVine lists every character who appears). */
export function TagGroups({ tags, own, fold }: { tags: Record<string, string[]>; own?: OwnTagsEditor; fold?: boolean }) {
  const [open, setOpen] = useState(false);
  const ask = useConfirmTagDelete();
  const [removing, setRemoving] = useState<string | null>(null);
  // two edits in a row wait for each other (the server writes them one by one)
  const [inTurn] = useState(createSerial);
  const editor = own && { ...own, add: (tag: string) => inTurn(() => own.add(tag)), remove: (tag: string) => inTurn(() => own.remove(tag)) };
  const removeTag = (tag: string) => (ask ? setRemoving(tag) : editor?.remove(tag));
  const all = Object.keys(tags)
    .filter((k) => tags[k]?.length || (own && k === "tag"))
    .sort((a, b) => KIND_ORDER.indexOf(a) - KIND_ORDER.indexOf(b));
  if (own && !all.includes("tag")) all.unshift("tag");
  const hidden = fold && !open ? all.filter((k) => k !== "tag") : [];
  const kinds = all.filter((k) => !hidden.includes(k));
  const hiddenCount = hidden.reduce((n, k) => n + (tags[k]?.length ?? 0), 0);
  if (!all.length) return null;
  return (
    <div className="tag-groups">
      {kinds.map((kind) => (
        <div key={kind} className="tag-group">
          <span className="tag-kind">{t(TAG_KIND_LABELS[kind] ?? kind)}</span>
          <div className="chips">
            {(tags[kind] ?? []).map((tag) =>
              own && kind === "tag" ? (
                <span key={tag} className="chip chip-own">
                  <Link to={`/tags/${encodeURIComponent(tag)}`}>{tag}</Link>
                  <button className="chip-x" onClick={() => removeTag(tag)} aria-label={t("Remove tag {tag}", { tag })} title={t("Remove tag {tag}", { tag })}>
                    <X size={12} />
                  </button>
                </span>
              ) : (
                <Link key={tag} className="chip" to={`/tags/${encodeURIComponent(tag)}${kind === "tag" ? "" : "?details=1"}`}>
                  {tag}
                </Link>
              ),
            )}
            {editor && kind === "tag" && <AddTag onAdd={editor.add} placeholder={editor.placeholder} />}
          </div>
        </div>
      ))}
      {fold && (hiddenCount > 0 || open) && (
        <button type="button" className="btn btn-small btn-ghost tag-fold" onClick={() => setOpen(!open)}>
          {open ? t("Hide other tags") : t("Show all tags ({n})", { n: hiddenCount })}
        </button>
      )}
      {removing && editor && (
        <Confirm
          title={t("Remove tag {tag}", { tag: removing })}
          text={t("Remove the tag “{tag}” here? You can add it again in the field next to the tags.", { tag: removing })}
          confirmLabel="Remove"
          danger
          onConfirm={async () => {
            await editor.remove(removing);
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </div>
  );
}

/** Writer, artist, ... with their names; a name opens the author page. */
export function CreatorFacts({ creators }: { creators: Record<string, string[]> }) {
  const roles = Object.entries(creators).filter(([, names]) => names.length);
  if (!roles.length) return null;
  return (
    <dl className="facts">
      {roles.map(([role, names]) => (
        <div key={role}>
          <dt>{t(CREATOR_LABELS[role] ?? role)}</dt>
          <dd>
            <AuthorLinks names={names} />
          </dd>
        </div>
      ))}
    </dl>
  );
}
