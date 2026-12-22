// the AI suggests which category a video course belongs to. The AI's category proposals for
// video courses (backend services/video_category_ai.py). On the course page (admins): the proposal with Accept /
// Reject. In Admin -> Libraries -> Video course categories: "Propose categories with AI for N courses without one"
// (job video_category_ai, proposals only), the review list (accept / change / reject, "Accept all").
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Sparkles, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api, type VideoCategoryAiReview, type VideoDetail } from "../api";
import { t, tn } from "../i18n";
import { useRun } from "./Toast";
import { CategorySelect } from "./VideoCourseTools";

function useRefresh() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: ["video"] });
    qc.invalidateQueries({ queryKey: ["videos"] });
    qc.invalidateQueries({ queryKey: ["dump-videos"] });
    qc.invalidateQueries({ queryKey: ["video-categories"] });
    qc.invalidateQueries({ queryKey: ["video-category-ai"] });
  };
}

/** The course page (admins): the AI's category waiting for an admin. */
export function CourseCategoryProposal({ course }: { course: VideoDetail }) {
  const run = useRun();
  const refresh = useRefresh();
  const proposal = course.category_ai;
  if (!proposal || course.category) return null;
  const accept = () => run(() => api.post(`/videos/${course.id}/category-ai/accept`, {}), t("Category set: {name}", { name: proposal.category })).then((ok) => ok && refresh());
  const reject = () => run(() => api.post(`/videos/${course.id}/category-ai/reject`)).then((ok) => ok && refresh());
  return (
    <div className="row gap-s wrap center-v small" data-testid="course-category-ai">
      <Sparkles size={14} />
      <span>{t("The AI proposes the category {name}", { name: proposal.category })}</span>
      {proposal.reason && <span className="muted">({proposal.reason})</span>}
      <button className="btn btn-small" onClick={accept} data-testid="course-category-ai-accept"><Check size={14} /> {t("Accept")}</button>
      <button className="btn btn-small" onClick={reject} data-testid="course-category-ai-reject"><X size={14} /> {t("Reject")}</button>
    </div>
  );
}

/** Admin -> Libraries -> Video course categories: the batch and the review list. */
export function CategoryAiReview() {
  const run = useRun();
  const refresh = useRefresh();
  const qc = useQueryClient();
  const { data } = useQuery({
    queryKey: ["video-category-ai"],
    queryFn: () => api.get<VideoCategoryAiReview>("/admin/video-categories/ai"),
    refetchInterval: (q) => (q.state.data?.job ? 15_000 : false),
  });
  if (!data) return null;
  const queue = (again: boolean) =>
    run(async () => {
      qc.setQueryData(["video-category-ai"], await api.post<VideoCategoryAiReview>("/admin/video-categories/ai", { again }));
      qc.invalidateQueries({ queryKey: ["jobs"] });
    }, t("Queued: the AI proposes categories; you decide here"));
  const acceptAll = () =>
    run(async () => {
      qc.setQueryData(["video-category-ai"], await api.post<VideoCategoryAiReview>("/admin/video-categories/ai/accept-all"));
      refresh();
    });
  const busy = !!data.job;
  return (
    <section className="panel" id="video-category-ai" data-testid="video-category-ai">
      <div className="panel-title">{t("Categories proposed by the AI")}</div>
      <p className="muted small">
        {t("The AI proposes a category of this list for every new course in the Dump (from the names of the course, its lessons and attachments; never the videos). Here it can do the same for the courses without one. Nothing is changed until you accept; a rejected proposal is not made again.")}
      </p>
      {!data.ai && <p className="small warn-text">{t("No AI provider is switched on (Admin → Metadata and AI).")}</p>}
      <div className="row gap-s wrap center-v">
        <button className="btn" disabled={busy || !data.ai || !data.eligible} onClick={() => queue(false)} data-testid="video-category-ai-queue">
          <Sparkles size={14} /> {tn(data.eligible, "Propose a category with AI for {n} course without one", "Propose categories with AI for {n} courses without one")}
        </button>
        {data.again > 0 && (
          <button className="btn btn-small" disabled={busy || !data.ai} onClick={() => queue(true)} data-testid="video-category-ai-again">
            {tn(data.again, "Ask again for {n} course (no answer or rejected)", "Ask again for {n} courses (no answer or rejected)")}
          </button>
        )}
        {busy && <span className="small muted">{t("The AI is working on it…")}</span>}
      </div>
      {data.items.length > 0 && (
        <>
          <div className="row gap-s wrap center-v" style={{ marginTop: "0.75rem" }}>
            <b>{tn(data.items.length, "{n} proposal waiting", "{n} proposals waiting")}</b>
            <button className="btn btn-small btn-primary" onClick={acceptAll} data-testid="video-category-ai-accept-all">
              <Check size={14} /> {t("Accept all")}
            </button>
          </div>
          <ul className="book-types">
            {data.items.map((x) => <ProposalRow key={x.id} item={x} onDone={refresh} />)}
          </ul>
        </>
      )}
    </section>
  );
}

function ProposalRow({ item, onDone }: { item: VideoCategoryAiReview["items"][number]; onDone: () => void }) {
  const run = useRun();
  const [pick, setPick] = useState(item.category);
  const accept = () => run(() => api.post(`/videos/${item.id}/category-ai/accept`, pick === item.category ? {} : { category: pick })).then((ok) => ok && onDone());
  const reject = () => run(() => api.post(`/videos/${item.id}/category-ai/reject`)).then((ok) => ok && onDone());
  return (
    <li className="row gap-s wrap center-v" data-testid="video-category-ai-row">
      <span className="grow">
        <Link to={`/video/${item.id}`}><b>{item.title}</b></Link>
        {item.author && <span className="muted small"> · {item.author}</span>}
        {item.is_dump && <span className="muted small"> · {t("Dump")}</span>}
        {item.reason && <div className="muted small">{item.reason}</div>}
      </span>
      <CategorySelect value={pick} onChange={(v) => setPick(v)} ariaLabel={t("Category")} />
      <button className="btn btn-small btn-primary" disabled={!pick} onClick={accept}><Check size={14} /> {pick === item.category ? t("Accept") : t("Change")}</button>
      <button className="btn btn-small" onClick={reject}><X size={14} /> {t("Reject")}</button>
    </li>
  );
}
