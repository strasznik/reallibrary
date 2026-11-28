import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, ChevronUp, TriangleAlert, CircleCheck } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink } from "react-router";
import { api } from "../api";
import { useUser } from "../App";
import { locale, t } from "../i18n";
import { alertLine, anyFailing, foldedTitle, type ServiceAlert } from "../serviceAlerts";
import { cx } from "../util";

const POLL_MS = 3 * 60_000; // memory-only on the server; also asked again when the tab gets the focus
const PHONE = "(max-width: 640px)";

function usePhone(): boolean {
  const [phone, setPhone] = useState(() => window.matchMedia?.(PHONE).matches ?? false);
  useEffect(() => {
    const mq = window.matchMedia?.(PHONE);
    if (!mq) return;
    const on = () => setPhone(mq.matches);
    mq.addEventListener?.("change", on);
    return () => mq.removeEventListener?.("change", on);
  }, []);
  return phone;
}

/** admins see the external services with problems (AI providers, ComicVine, the ChatGPT sign-in,
 *  the ISBN catalogues, Whisper) on every page, also those that work again until someone says "Got it", so a
 *  problem that came and went while nobody looked is still shown (backend services/service_alerts.py). */
export default function ServiceAlerts() {
  const user = useUser();
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  const phone = usePhone();
  const [expanded, setExpanded] = useState(false);
  const { data } = useQuery({
    queryKey: ["service-alerts"],
    queryFn: () => api.get<{ alerts: ServiceAlert[] }>("/admin/service-alerts"),
    enabled: user.is_admin,
    refetchInterval: POLL_MS,
    refetchOnWindowFocus: true,
    staleTime: 30_000,
  });
  const alerts = data?.alerts ?? [];
  if (!user.is_admin || !alerts.length) return null;

  const ack = async (id?: string) => {
    setBusy(true);
    try {
      await api.post("/admin/service-alerts/ack", id ? { id } : {});
    } catch {
      /* the next poll shows it again */
    }
    setBusy(false);
    qc.invalidateQueries({ queryKey: ["service-alerts"] });
    qc.invalidateQueries({ queryKey: ["health"] });
  };

  const failing = anyFailing(alerts);
  const now = new Date();
  // 0.90: on a phone 2+ services fold to one line; a tap shows the list
  const foldable = phone && alerts.length > 1;
  if (foldable && !expanded) {
    return (
      <div className={cx("alert notice-bar service-alerts is-folded", failing ? "alert-warn" : "alert-info")} role="status">
        <button className="service-alerts-fold" onClick={() => setExpanded(true)} aria-expanded={false} data-testid="service-alerts-fold">
          {failing ? <TriangleAlert size={16} aria-hidden /> : <CircleCheck size={16} aria-hidden />}
          <span className="strong grow">{foldedTitle(alerts, t)}</span>
          <ChevronDown size={16} aria-hidden />
        </button>
      </div>
    );
  }
  return (
    <div className={cx("alert notice-bar service-alerts", failing ? "alert-warn" : "alert-info")} role="status">
      <div className="service-alerts-head">
        {failing ? <TriangleAlert size={16} aria-hidden /> : <CircleCheck size={16} aria-hidden />}
        <span className="strong">
          {failing ? t("External services have problems") : t("External services had problems and work again")}
        </span>
        <NavLink to="/admin/diagnostics" className="small">
          {t("Diagnostics")}
        </NavLink>
        {alerts.length > 1 && (
          <button className="btn btn-small" disabled={busy} onClick={() => ack()}>
            {t("Got it, all")}
          </button>
        )}
        {foldable && (
          <button className="icon-btn" onClick={() => setExpanded(false)} aria-expanded={true} aria-label={t("Fold")} title={t("Fold")}
                  data-testid="service-alerts-unfold">
            <ChevronUp size={16} />
          </button>
        )}
      </div>
      <ul className="service-alerts-list">
        {alerts.map((a) => (
          <li key={a.id} className={cx(a.state === "recovered" && "muted")}>
            <div className="grow service-alerts-text">
              <div className="break">{alertLine(a, t, now, locale())}</div>
              {a.message && (
                <div className="muted small service-alerts-message" title={a.message}>
                  {a.message}
                </div>
              )}
            </div>
            <button className="btn btn-small" disabled={busy} onClick={() => ack(a.id)}>
              {t("Got it")}
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
