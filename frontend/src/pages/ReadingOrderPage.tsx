import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowDown,
  ArrowDownToLine,
  ArrowUp,
  BookOpen,
  CircleCheck,
  ListOrdered,
  LoaderCircle,
  Lock,
  LockOpen,
  MapPin,
  Pencil,
  RefreshCw,
  Save,
  Sparkles,
  Trash2,
  Undo2,
} from "lucide-react";
import { memo, useState, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { useUser } from "../App";
import { api, type Job, type ReadingOrder, type ReadingOrderItem } from "../api";
import { useAiProvider } from "../components/AiProviderChooser";
import { Cover, Empty } from "../components/Cards";
import { LoadError } from "../components/LoadError";
import Modal, { Confirm } from "../components/Modal";
import { useCapability } from "../components/useCapability";
import { useRun, useToast } from "../components/Toast";
import { getLang, t, tn } from "../i18n";
import { editionYear, inOrder, isEstimate, neighbours, orderLink, otherWriters, publishedText, step, yearsText, type Place } from "../readingOrder";
import { cx, formatLabel, languageLabel, numberLabel } from "../util";

const itemName = (i: ReadingOrderItem) => [i.edition_line || i.series_name, numberLabel(i)].filter(Boolean).join(" ");
const NOBODY: readonly string[] = [];
const rowId = (id: number) => `order-${id}`;

/** A character's or a team's comics by when their stories were first published, in blocks per writer (backend
 *  services/publication_order.py). Worked out when it is opened; an administrator's changes are kept as a reading plan. */
export default function ReadingOrderPage() {
  const [params] = useSearchParams();
  const name = params.get("name")?.trim() ?? "";
  const kind = params.get("kind") === "manga" ? "manga" : "comic";
  // the key: another name is another page, no dialog of the last one stays open
  return name ? <Order key={`${kind}:${name}`} name={name} kind={kind} /> : <Choose />;
}

function Crumbs({ children }: { children?: ReactNode }) {
  return (
    <div className="crumbs muted small">
      <Link to="/plans">{t("Reading plans")}</Link> /{children}
    </div>
  );
}

/** Without a name: whose comics? */
function Choose() {
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [kind, setKind] = useState("comic");
  return (
    <div className="page">
      <Crumbs />
      <h1>{t("By first publication")}</h1>
      <p className="muted">{t("All comics of a character or a team, in the order their stories were first published, writer by writer. Collected editions stand where the issues inside them belong.")}</p>
      <form
        className="panel row gap-s wrap"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim()) navigate(orderLink(name.trim(), kind));
        }}
      >
        <input className="grow plan-name-input" value={name} maxLength={120} autoFocus onChange={(e) => setName(e.target.value)}
               placeholder={t("Character or team")} aria-label={t("Character or team")} />
        <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label={t("Library")}>
          <option value="comic">{t("Comics")}</option>
          <option value="manga">{t("Manga")}</option>
        </select>
        <button className="btn btn-primary" type="submit" disabled={!name.trim()}>
          <ListOrdered size={16} /> {t("Show the order")}
        </button>
      </form>
    </div>
  );
}

function Order({ name, kind }: { name: string; kind: "comic" | "manga" }) {
  const user = useUser();
  const qc = useQueryClient();
  const run = useRun();
  const toast = useToast();
  const pickAi = useAiProvider();
  const aiCap = useCapability("ai");
  const [guests, setGuests] = useState(false);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);
  const [asking, setAsking] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [leaving, setLeaving] = useState<ReadingOrderItem[] | null>(null);
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    queryKey: ["reading-order", name, kind, guests],
    queryFn: () => api.get<ReadingOrder>(`/plans/published?${new URLSearchParams({ name, kind, guests: String(guests) })}`),
    placeholderData: keepPreviousData,
    refetchOnMount: "always", // back from the reader: what was read moves the "next" mark
  });
  const { data: jobs } = useQuery({
    queryKey: ["jobs-active", "reading-order"],
    queryFn: () => api.get<Job[]>("/jobs/active?type=story_dates_ai"),
    refetchInterval: (q) => (q.state.data?.length ? 2000 : 15000),
    enabled: user.is_admin,
  });
  const dating = (jobs ?? []).some((j) => j.status === "queued" || j.message === data?.name);

  const refresh = () => Promise.all([qc.invalidateQueries({ queryKey: ["reading-order"] }), qc.invalidateQueries({ queryKey: ["plans"] })]);
  /** One change; the page is asked again also after a refusal (another administrator may have locked it). */
  const change = async (send: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    const ok = await run(send, done);
    await refresh();
    setBusy(false);
    return ok;
  };

  if (error && !data) return <div className="page"><Crumbs /><LoadError error={error} onRetry={refetch} busy={isFetching} /></div>;
  if (isLoading || !data) return <div className="page-loading" />;

  const locked = !!data.plan?.locked;
  const canChange = user.is_admin && !locked;
  const about = { name: data.name, kind };
  const all = inOrder(data);
  const languages = new Set(all.map((i) => i.language)).size > 1; // named only where it tells them apart
  const next = all.find((i) => i.id === data.next_id);
  const edited = editing == null ? undefined : [...all, ...data.out].find((i) => i.id === editing);
  const members = (ids: number[], to: "out" | "in" | "auto", done?: string) =>
    change(() => api.put("/plans/published/members", { ...about, comic_ids: ids, to }), done);
  const lock = () =>
    change(async () => {
      const id = data.plan?.id ?? (await api.post<{ plan_id: number }>("/plans/published", about)).plan_id;
      await api.put(`/plans/${id}/lock`, { locked: !locked });
    }, locked ? t("Order unlocked") : t("Order locked"));
  const askAi = async () => {
    const provider = await pickAi();
    if (!provider) return false;
    const ok = await run(() => api.post("/plans/published/date", { ...about, guests, provider }));
    if (ok) toast(t("The AI is looking up the dates — the comics move here as its answers come."));
    await qc.invalidateQueries({ queryKey: ["jobs-active"] });
    return ok;
  };
  const row = (i: ReadingOrderItem, writers: readonly string[]) => (
    <Row key={i.id} item={i} writers={writers} next={i.id === data.next_id} languages={languages} onEdit={canChange ? setEditing : undefined} />
  );

  return (
    <div className="page reading-order">
      <Crumbs />
      <div className="page-head">
        <div>
          <h1>{data.name}</h1>
          <div className="muted">
            {[t("By first publication"), tn(data.count, "{n} comic", "{n} comics"), t("{n} read", { n: data.read })].join(" · ")}
          </div>
        </div>
      </div>
      <div className="meter">
        <div style={{ width: `${(data.read / Math.max(1, data.count)) * 100}%` }} />
      </div>
      <div className="row gap-s wrap mb order-actions">
        {next && (
          <>
            <Link to={`/read/${next.id}`} className="btn btn-primary">
              <BookOpen size={16} />
              <span className="btn-label">
                {next.progress ? t("Continue") : data.read ? t("Read next") : t("Start reading")}: {itemName(next)}
              </span>
            </Link>
            <button className="btn" onClick={() => document.getElementById(rowId(next.id))?.scrollIntoView({ behavior: "smooth", block: "center" })}>
              <ArrowDownToLine size={16} /> {t("Show in the order")}
            </button>
          </>
        )}
        {user.is_admin && data.count > 0 && (
          <>
            {!data.plan && (
              <button className="btn" disabled={busy} onClick={() => change(() => api.post("/plans/published", about), t("Saved in Reading plans"))}
                      title={t("Keeps this order in the list of reading plans. It goes on taking in new comics.")}>
                <Save size={16} /> {t("Save to reading plans")}
              </button>
            )}
            <button className="btn" onClick={lock} disabled={busy} title={t("A locked order stays exactly as it is: new comics are only counted until it is unlocked.")}>
              {locked ? <LockOpen size={16} /> : <Lock size={16} />} {locked ? t("Unlock the order") : t("Lock the order")}
            </button>
            {data.plan && (
              <button className="btn" disabled={busy || locked} title={t("Works the order out again from the library, without AI. Your changes stay; new comics lose their mark.")}
                      onClick={() => change(() => api.post(`/plans/${data.plan!.id}/recalculate`, {}), t("The order is up to date"))}>
                <RefreshCw size={16} /> {t("Recalculate")}
              </button>
            )}
            {data.plan && (
              <button className="btn btn-danger-ghost" disabled={busy || locked} onClick={() => setDeleting(true)}>
                <Trash2 size={16} /> {t("Delete plan")}
              </button>
            )}
          </>
        )}
      </div>
      {locked && (
        <p className="notice small">
          <Lock size={13} aria-hidden /> {t("This order is locked: it stays as it is.")}{" "}
          {!!data.plan?.new && tn(data.plan.new, "{n} new comic waits until it is unlocked.", "{n} new comics wait until it is unlocked.")}
        </p>
      )}
      {!locked && !!data.plan?.new && (
        <p className="small muted">{tn(data.plan.new, "{n} comic came since the last “Recalculate”; it is marked “New”.", "{n} comics came since the last “Recalculate”; they are marked “New”.")}</p>
      )}
      {data.guests > 0 && !locked && (
        <label className="check small mb">
          <input type="checkbox" checked={guests} onChange={(e) => setGuests(e.target.checked)} />
          {t("Show guest appearances ({n})", { n: data.guests })}
        </label>
      )}
      {(data.undated.length > 0 || dating || (canChange && data.ask_ai > 0)) && (
        <div className="row gap-s wrap mb small">
          {data.undated.length > 0 && (
            <button className="btn btn-small btn-ghost" onClick={() => document.getElementById("order-undated")?.scrollIntoView({ behavior: "smooth" })}>
              {tn(data.undated.length, "{n} comic without a known date stands at the end", "{n} comics without a known date stand at the end")}
            </button>
          )}
          {canChange && (data.ask_ai > 0 || dating) && aiCap.show && (
            <button className="btn btn-small" disabled={dating || aiCap.disabled} title={aiCap.hint || undefined} onClick={() => setAsking(true)}>
              {dating ? <LoaderCircle size={14} className="spin" /> : <Sparkles size={14} />}{" "}
              {dating ? t("The AI is working…") : tn(data.ask_ai, "Date {n} comic with AI", "Date {n} comics with AI")}
            </button>
          )}
        </div>
      )}
      {!data.count && !data.out.length && <Empty>{t("No comics of “{name}” in the library.", { name: data.name })}</Empty>}
      <div className={cx(isFetching && busy && "is-updating")}>
        {data.blocks.map((b) => (
          <section className="group order-block" key={b.items[0].id}>
            <BlockHead title={b.writers.join(", ") || t("Writer unknown")} years={yearsText(b.from, b.to)} items={b.items}
                       onOut={canChange ? () => setLeaving(b.items) : undefined} />
            <ol className="order-rows">{b.items.map((i) => row(i, b.writers))}</ol>
          </section>
        ))}
        {data.undated.length > 0 && (
          <section className="group order-block" id="order-undated" data-testid="order-undated">
            <BlockHead title={t("Date not known")} years={null} items={data.undated} onOut={canChange ? () => setLeaving(data.undated) : undefined} />
            <p className="muted small">
              {t("Nothing in the library says when these stories were first published. The year shown is that of the edition, so they are not put in the order by it.")}
            </p>
            <ol className="order-rows">{data.undated.map((i) => row(i, NOBODY))}</ol>
          </section>
        )}
        {data.out.length > 0 && (
          <details className="group order-out">
            <summary>
              {t("Taken out of the order")} <span className="muted">{data.out.length}</span>
            </summary>
            <ol className="order-rows">
              {data.out.map((i) => (
                <Row key={i.id} item={i} writers={NOBODY} next={false}>
                  {canChange && (
                    <button className="btn btn-small" disabled={busy} onClick={() => members([i.id], "auto")}>
                      <Undo2 size={14} /> {t("Put back")}
                    </button>
                  )}
                </Row>
              ))}
            </ol>
          </details>
        )}
      </div>

      {edited && canChange && (
        <EditItem
          key={edited.id}
          item={edited}
          order={data}
          busy={busy}
          onClose={() => setEditing(null)}
          onDate={(values) => change(() => api.put("/plans/published/comic", { ...about, comic_id: edited.id, ...values }), t("Saved"))}
          onPlace={(place) => change(() => api.put("/plans/published/place", { ...about, comic_id: edited.id, ...(place ?? { anchor: null }) }))}
          onOut={async () => {
            if (await members([edited.id], "out", t("Taken out; it is listed at the end of the page"))) setEditing(null);
          }}
          onSeriesOut={() => {
            setEditing(null);
            setLeaving(all.filter((i) => i.series_id === edited.series_id));
          }}
          onIn={edited.guest ? () => members([edited.id], "in", t("It belongs to the order now")) : undefined}
        />
      )}
      {leaving && (
        <Confirm
          title={tn(leaving.length, "Take {n} comic out of the order?", "Take {n} comics out of the order?")}
          text={t("Only out of this order: the comics stay in the library, and you can put them back at the end of the page.")}
          confirmLabel="Take out"
          onConfirm={() => members(leaving.map((i) => i.id), "out")}
          onClose={() => setLeaving(null)}
        />
      )}
      {asking && (
        <Confirm
          title={tn(data.ask_ai, "Ask the AI about {n} comic?", "Ask the AI about {n} comics?")}
          text={t("The AI is told the titles, numbers, listed issues, writers and edition years of the comics without a sure date, many in one question, and says when their stories were first published. Each comic is asked about once; what it does not know stays without a date.")}
          confirmLabel="Ask AI"
          onConfirm={askAi}
          onClose={() => setAsking(false)}
        />
      )}
      {deleting && data.plan && (
        <Confirm
          title={t("Delete this plan?")}
          text={t("Your changes to the order go: what you moved, took out and put in. The dates and writers you set stay with the comics, and the order itself can be opened again.")}
          confirmLabel="Delete plan"
          danger
          onConfirm={async () => {
            await api.del(`/plans/${data.plan!.id}`);
            await refresh();
          }}
          onClose={() => setDeleting(false)}
        />
      )}
    </div>
  );
}

function BlockHead({ title, years, items, onOut }: { title: string; years: string | null; items: ReadingOrderItem[]; onOut?: () => void }) {
  const read = items.filter((i) => i.progress?.completed).length;
  return (
    <div className="order-block-head">
      <h2 className="group-title">
        {years && <span className="order-years">{years}</span>} <span>{title}</span>
      </h2>
      <span className="muted small">{t("{n} of {total} read", { n: read, total: items.length })}</span>
      {onOut && (
        <button className="btn btn-small btn-ghost" onClick={onOut} title={t("Take the whole block out of the order")}>
          {t("Take out")}
        </button>
      )}
    </div>
  );
}

/** One comic. Rows out of sight are not laid out (content-visibility), so an order of hundreds opens at once. */
const Row = memo(function Row({ item: i, writers, next, languages, onEdit, children }: {
  item: ReadingOrderItem;
  writers: readonly string[];
  next: boolean;
  languages?: boolean;
  onEdit?: (id: number) => void;
  children?: ReactNode;
}) {
  const published = publishedText(i, getLang());
  const edition = editionYear(i);
  const others = otherWriters(i, writers);
  const read = !!i.progress?.completed;
  const facts = [
    i.issues,
    published && (isEstimate(i) ? t("about {date}", { date: published }) : published),
    !published && i.since ? t("not before {year}", { year: i.since }) : null,
    edition && i.format !== "issue" ? t("edition from {year}", { year: edition }) : null,
    others.join(", "),
    i.format === "issue" ? null : formatLabel(i.format),
    languages && i.language ? languageLabel(i.language) : null,
  ].filter(Boolean);
  return (
    <li id={rowId(i.id)} className={cx("order-row", next && "is-next", read && "is-read")}>
      <Link to={`/comic/${i.id}`} className="order-link">
        <Cover src={i.cover_url} alt="" />
        <span className="order-text">
          <span className="strong">{itemName(i)}</span>
          {i.title && <span className="order-title">{i.title}</span>}
          <span className="muted small">{facts.join(" · ")}</span>
          <span className="order-marks">
            {next && <span className="chip active">{t("Next")}</span>}
            {i.new && <span className="chip">{t("New")}</span>}
            {i.guest && <span className="chip">{t("Guest appearance")}</span>}
            {i.source === "ai" && <span className="chip"><Sparkles size={12} aria-hidden /> {t("date from the AI")}</span>}
            {(i.set_date || i.set_writer) && <span className="chip">{t("set by hand")}</span>}
            {i.moved && <span className="chip"><MapPin size={12} aria-hidden /> {t("moved by hand")}</span>}
            {i.read_inside && <span className="chip">{t("read in another edition")}</span>}
            {!read && i.progress && <span className="chip">{t("Reading")}</span>}
          </span>
        </span>
      </Link>
      <span className="order-side">
        {read && <CircleCheck size={18} className="order-read" role="img" aria-label={t("Read")} />}
        {onEdit && (
          <button className="icon-btn" onClick={() => onEdit(i.id)} aria-label={t("Change the place or date of {name}", { name: itemName(i) })} title={t("Change its place or date")}>
            <Pencil size={16} />
          </button>
        )}
        {children}
      </span>
    </li>
  );
});

interface DateValues {
  year: number | null;
  month: number | null;
  year_to: number | null;
  month_to: number | null;
  writer: string | null;
}

/** "5/1998", "1998" -> [year, month]; "" -> null; undefined: not a date. */
function readDate(text: string): [number, number | null] | null | undefined {
  const m = /^\s*(?:(\d{1,2})\s*[/.-]\s*)?(\d{4})\s*$/.exec(text);
  if (!text.trim()) return null;
  if (!m || (m[1] && (+m[1] < 1 || +m[1] > 12))) return undefined;
  return [Number(m[2]), m[1] ? Number(m[1]) : null];
}

const writeDate = (d: [number, number | null] | null) => (d ? (d[1] ? `${d[1]}/${d[0]}` : String(d[0])) : "");

/** What an administrator can change about one comic: when it was first published and by whom, its place, whether it is in. */
function EditItem({ item, order, busy, onClose, onDate, onPlace, onOut, onSeriesOut, onIn }: {
  item: ReadingOrderItem;
  order: ReadingOrder;
  busy: boolean;
  onClose: () => void;
  onDate: (values: DateValues) => Promise<boolean>;
  onPlace: (place: Place | null) => Promise<boolean>;
  onOut: () => void;
  onSeriesOut: () => void;
  onIn?: () => void;
}) {
  const shown = { from: writeDate(item.first), to: writeDate(item.last) === writeDate(item.first) ? "" : writeDate(item.last) };
  const [from, setFrom] = useState(shown.from);
  const [to, setTo] = useState(shown.to);
  const [writer, setWriter] = useState(item.writers[0] ?? "");
  const first = readDate(from);
  const last = readDate(to);
  const wrong = first === undefined || last === undefined || (!first && !!last);
  const { before, after } = neighbours(order, item.id);
  const up = step(order, item.id, "up");
  const down = step(order, item.id, "down");
  const sameSeries = inOrder(order).filter((i) => i.series_id != null && i.series_id === item.series_id).length;
  // what nobody changed is not stored as set by hand: it goes on being worked out
  const dated = item.set_date || from !== shown.from || to !== shown.to;
  const written = item.set_writer || writer.trim() !== (item.writers[0] ?? "");
  const save = () =>
    onDate({
      year: dated ? (first?.[0] ?? null) : null,
      month: dated ? (first?.[1] ?? null) : null,
      year_to: dated ? (last?.[0] ?? null) : null,
      month_to: dated ? (last?.[1] ?? null) : null,
      writer: written ? writer.trim() || null : null,
    });
  return (
    <Modal title={itemName(item)} onClose={onClose} footer={<button className="btn" onClick={onClose}>{t("Close")}</button>}>
      <form
        className="order-edit"
        onSubmit={(e) => {
          e.preventDefault();
          if (!wrong && !busy) void save();
        }}
      >
        <h3>{t("First published")}</h3>
        <p className="muted small">{t("When the stories inside first came out, not the year of this edition: 1998 or 5/1998. It counts in every order this comic is in.")}</p>
        <div className="row gap-s wrap">
          <label className="field">
            <span>{t("From")}</span>
            <input value={from} onChange={(e) => setFrom(e.target.value)} inputMode="text" maxLength={10} placeholder="5/1998" aria-invalid={first === undefined} />
          </label>
          <label className="field">
            <span>{t("To")}</span>
            <input value={to} onChange={(e) => setTo(e.target.value)} inputMode="text" maxLength={10} placeholder="1/1999" aria-invalid={last === undefined} />
          </label>
          <label className="field grow">
            <span>{t("Writer")}</span>
            <input value={writer} onChange={(e) => setWriter(e.target.value)} maxLength={255} />
          </label>
        </div>
        <div className="row gap-s wrap">
          <button className="btn btn-primary" type="submit" disabled={busy || wrong || (!dated && !written)}>
            {busy && <LoaderCircle size={16} className="spin" />} {t("Save")}
          </button>
          {(item.set_date || item.set_writer) && (
            <button className="btn" type="button" disabled={busy}
                    onClick={async () => {
                      if (await onDate({ year: null, month: null, year_to: null, month_to: null, writer: null })) onClose();
                    }}>
              <Undo2 size={16} /> {t("Forget what was set by hand")}
            </button>
          )}
        </div>
      </form>
      <div className="order-edit">
        <h3>{t("Place in the order")}</h3>
        <p className="muted small">
          {before && after ? t("Now between {a} and {b}.", { a: itemName(before), b: itemName(after) })
            : before ? t("Now last, after {a}.", { a: itemName(before) })
            : after ? t("Now first, before {b}.", { b: itemName(after) }) : null}
        </p>
        <div className="row gap-s wrap">
          <button className="btn" disabled={busy || !up} onClick={() => up && onPlace(up)}>
            <ArrowUp size={16} /> {t("Up")}
          </button>
          <button className="btn" disabled={busy || !down} onClick={() => down && onPlace(down)}>
            <ArrowDown size={16} /> {t("Down")}
          </button>
          {item.moved && (
            <button className="btn" disabled={busy} onClick={() => onPlace(null)}>
              <Undo2 size={16} /> {t("Back to its date")}
            </button>
          )}
        </div>
        <label className="field">
          <span>{t("Put it after")}</span>
          <select value="" disabled={busy} onChange={(e) => e.target.value && onPlace({ anchor: Number(e.target.value), side: "after" })}>
            <option value="">{t("Choose a comic…")}</option>
            {[...order.blocks.map((b) => ({ label: [yearsText(b.from, b.to), b.writers.join(", ") || t("Writer unknown")].filter(Boolean).join(" · "), items: b.items })),
              { label: t("Date not known"), items: order.undated }].filter((g) => g.items.length).map((g) => (
              <optgroup key={g.items[0].id} label={g.label}>
                {g.items.filter((i) => i.id !== item.id).map((i) => (
                  <option key={i.id} value={i.id}>{[itemName(i), i.issues ?? i.title].filter(Boolean).join(" · ")}</option>
                ))}
              </optgroup>
            ))}
          </select>
        </label>
        <div className="row gap-s wrap">
          {onIn && (
            <button className="btn" disabled={busy} onClick={onIn}>
              {t("It belongs to this order")}
            </button>
          )}
          <button className="btn btn-danger-ghost" disabled={busy} onClick={onOut}>
            {t("Take out of the order")}
          </button>
          {sameSeries > 1 && (
            <button className="btn btn-danger-ghost" disabled={busy} onClick={onSeriesOut}>
              {t("Take out the whole series ({n})", { n: sameSeries })}
            </button>
          )}
        </div>
      </div>
    </Modal>
  );
}
