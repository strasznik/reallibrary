import { useQuery } from "@tanstack/react-query";
import { X } from "lucide-react";
import { useEffect, useSyncExternalStore } from "react";
import { api, ApiError, serverText, type Job } from "../api";
import { useUser } from "../App";
import { t } from "../i18n";
import { jobMessage } from "../jobMessages";
import { follow, followed, keep, onFollowed, outcome } from "../restoreWatch";
import { useToast } from "./Toast";

/** Follows a restore this tab started, on every page: the app is loaded anew after a success and says so, a failure
 *  stays above the page until it is closed (restoreWatch.ts). Administrators only. */
export default function RestoreNotice() {
  const user = useUser();
  const toast = useToast();
  const restore = useSyncExternalStore(onFollowed, followed);
  const id = restore?.id ?? 0;
  const { data: job, dataUpdatedAt } = useQuery({
    queryKey: ["restore", id],
    queryFn: () =>
      api.get<Job>(`/jobs/${id}`).then((found) => ({ found }), (e) => {
        if (e instanceof ApiError && e.status === 404) return { found: undefined };
        throw e; // no answer while the database is replaced, or signed out by it: asked again
      }),
    enabled: user.is_admin && restore?.state === "running",
    refetchInterval: 1500,
    retry: false,
  });
  useEffect(() => {
    if (!user.is_admin || !restore) return;
    if (restore.state === "done") {
      follow(null);
      toast(t("The backup is restored."), "success");
    } else if (restore.state === "running" && job) {
      const end = outcome(id, job.found);
      if (end?.state === "failed") follow(end);
      if (end?.state === "done") {
        keep(end);
        window.location.reload();
      }
    }
  }, [user.is_admin, restore, id, job, dataUpdatedAt, toast]);
  if (!user.is_admin || restore?.state !== "failed") return null;
  return (
    <div className="alert alert-error notice-bar notice-hideable" role="alert" data-testid="restore-failed">
      <div className="notice-text">
        <span className="strong">{t("The backup was not restored.")}</span>{" "}
        {restore.message && jobMessage(restore.message, t, serverText)}
      </div>
      <button className="icon-btn notice-hide" onClick={() => follow(null)} aria-label={t("Close")} title={t("Close")}>
        <X size={18} aria-hidden />
      </button>
    </div>
  );
}
