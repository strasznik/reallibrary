import { createContext, useCallback, useContext, useState, type ReactNode } from "react";
import { ApiError } from "../api";
import { t } from "../i18n";

interface Toast {
  id: number;
  text: string;
  kind: "info" | "error" | "success";
}

const ToastContext = createContext<(text: string, kind?: Toast["kind"]) => void>(() => {});

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((text: string, kind: Toast["kind"] = "info") => {
    const id = Date.now() + Math.random();
    setToasts((t) => [...t, { id, text, kind }]);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), kind === "error" ? 7000 : 3500);
  }, []);
  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={`toast toast-${t.kind}`}>
            {t.text}
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export const useToast = () => useContext(ToastContext);

/**
 * `run(fn, okMsg?)` awaits a request, shows `okMsg` as a success toast and the API error
 * (or a generic one) as an error toast. Resolves to true on success, false on failure — never throws.
 */
export function useRun() {
  const toast = useToast();
  return useCallback(
    async (fn: () => Promise<unknown>, okMsg?: string): Promise<boolean> => {
      try {
        await fn();
        if (okMsg) toast(okMsg, "success");
        return true;
      } catch (err) {
        toast(err instanceof ApiError ? err.message : t("Error"), "error");
        return false;
      }
    },
    [toast],
  );
}
