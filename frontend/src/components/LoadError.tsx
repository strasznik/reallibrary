import { RefreshCw } from "lucide-react";
import { ApiError } from "../api";
import { t } from "../i18n";
import { Empty } from "./Cards";

/**
 * A list that could not be loaded (server error, network gone). Shown before the "empty" text: a failed load
 * must never read as "nothing here". `onRetry` asks again (react-query's `refetch`).
 */
export function LoadError({ error, onRetry, busy }: { error: unknown; onRetry: () => unknown; busy?: boolean }) {
  const detail = error instanceof ApiError && error.message ? error.message : null;
  return (
    <Empty>
      <div role="alert">
        <p className="strong">{t("Could not load this list.")}</p>
        {detail && <p className="muted small break">{detail}</p>}
        <button type="button" className="btn" onClick={() => onRetry()} disabled={busy}>
          <RefreshCw size={16} className={busy ? "spin" : undefined} /> {t("Try again")}
        </button>
      </div>
    </Empty>
  );
}
