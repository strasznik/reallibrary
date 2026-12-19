import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { useRun } from "./Toast";
import { Confirm } from "./Modal";

interface State { enabled: boolean; ready: boolean; active: Record<string, number> }

export default function Maintenance({ active = false }: { active?: boolean }) {
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false);
  const run = useRun();
  const { data, isError } = useQuery({
    queryKey: ["maintenance"],
    queryFn: () => api.get<State>("/admin/maintenance"),
    refetchInterval: active ? 2000 : 15000,
  });
  const switchMode = async (enabled: boolean) => {
    setBusy(true);
    const ok = await run(() => api.put("/admin/maintenance", { enabled }));
    if (ok) window.location.reload();
    setBusy(false);
  };
  return (
    <section className="panel">
      <div className="panel-title">{t("Maintenance mode")}</div>
      {isError ? <p role="alert">{t("Could not check maintenance status")}</p> : data?.enabled ? (
        <div role="status">
          <p>{data.ready ? t("Ready to stop the server") : t("Waiting for active operations to finish")}</p>
          <ul>{Object.entries(data.active).map(([name, count]) => <li key={name}>{t(name)} · {count}</li>)}</ul>
          <p className="muted small">{t("Queued jobs resume when maintenance ends or the server restarts.")}</p>
        </div>
      ) : <p>{t("Pause all job queues and block new library requests before an update.")}</p>}
      {data && (data.enabled ?
        <button className="btn btn-primary" disabled={busy} onClick={() => switchMode(false)}>{t("End maintenance")}</button> :
        <button className="btn" disabled={busy || isError} onClick={() => setConfirm(true)}>{t("Start maintenance")}</button>)}
      {confirm && <Confirm title={t("Start maintenance?")}
        text={t("Readers will lose access until you resume or restart the server. Active work can finish.")}
        onConfirm={() => switchMode(true)} onClose={() => setConfirm(false)} />}
    </section>
  );
}
