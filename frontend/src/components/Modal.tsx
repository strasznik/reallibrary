import { useQuery } from "@tanstack/react-query";
import { LoaderCircle, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { api, type TrashSummary } from "../api";
import { cx } from "../util";
import { t, tn } from "../i18n";
import { useRun } from "./Toast";

const FOCUSABLE = 'input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])';

/** Tab and Shift+Tab go round the topmost dialog instead of reaching the page behind the backdrop. */
function trapTab(e: KeyboardEvent, root: HTMLElement | null) {
  if (!root) return;
  const items = [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => el.getClientRects().length > 0);
  const active = document.activeElement;
  if (!items.length) {
    e.preventDefault();
    root.focus();
    return;
  }
  const first = items[0];
  const last = items[items.length - 1];
  const inside = active instanceof Node && root.contains(active);
  if (e.shiftKey && (!inside || active === first || active === root)) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && (!inside || active === last)) {
    e.preventDefault();
    first.focus();
  }
}

export default function Modal({
  title,
  onClose,
  children,
  footer,
  wide,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  // the control that opened the dialog (read during the first render, before focus moves)
  const [opener] = useState(() => document.activeElement);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" && e.key !== "Tab") return;
      const open = document.querySelectorAll(".modal-backdrop");
      if (open[open.length - 1] !== ref.current?.parentElement) return; // only the topmost dialog answers
      if (e.key === "Escape") onClose();
      else trapTab(e, ref.current);
    };
    window.addEventListener("keydown", onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = prev;
    };
    // ref is stable; the backdrop is looked up when a key is pressed
  }, [onClose]);

  // move focus into the dialog (body first, then footer, then the close button) and restore it on close
  useEffect(() => {
    const root = ref.current;
    if (root && !root.contains(document.activeElement)) {
      const first =
        root.querySelector(".modal-body")?.querySelector<HTMLElement>(FOCUSABLE) ??
        root.querySelector(".modal-foot")?.querySelector<HTMLElement>(FOCUSABLE) ??
        root.querySelector<HTMLElement>(FOCUSABLE);
      first?.focus();
    }
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, [opener]);

  // 0.90: rendered into <body>, not in place: a dialog opened from inside a positioned box with its own stacking
  // context (a video card's menu: position absolute, z-index 3) was trapped under the top bar and the other cards.
  // React events still bubble through the component tree (a click in the dialog reaches the opener's handlers), and the
  // backdrops stay in the order they opened, so "the last .modal-backdrop" is still the topmost dialog.
  return createPortal(
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={cx("modal", wide && "wide")} role="dialog" aria-modal="true" aria-label={title} ref={ref} tabIndex={-1}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button className="icon-btn" onClick={onClose} aria-label={t("Close")}>
            <X size={20} />
          </button>
        </div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

/**
 * Confirmation dialog. `onConfirm` may be async: the confirm button is busy meanwhile and the dialog
 * closes only when it succeeds. Throwing (the API error is shown as a toast) or resolving to `false`
 * (the handler has already reported the problem) keeps the dialog open.
 */
export function Confirm({
  title,
  text,
  confirmLabel = "Confirm",
  danger,
  disabled,
  onConfirm,
  onClose,
}: {
  title: string;
  text: ReactNode;
  confirmLabel?: string;
  danger?: boolean;
  /** the confirm button cannot be pressed (the text says why) */
  disabled?: boolean;
  onConfirm: () => void | boolean | Promise<void | boolean>;
  onClose: () => void;
}) {
  const run = useRun();
  const [busy, setBusy] = useState(false);
  const confirm = async () => {
    if (busy) return;
    setBusy(true);
    let result: unknown; // assigned in the closure, so keep it wide for the control-flow analysis
    const ok = await run(async () => {
      result = await onConfirm();
    });
    setBusy(false);
    if (ok && result !== false) onClose();
  };
  return (
    <Modal
      title={title}
      onClose={onClose}
      footer={
        <>
          <button className="btn" onClick={onClose} disabled={busy}>
            {t("Cancel")}
          </button>
          <button className={cx("btn", danger ? "btn-danger" : "btn-primary")} onClick={confirm} disabled={busy || disabled}>
            {busy && <LoaderCircle size={16} className="spin" />} {t(confirmLabel)}
          </button>
        </>
      }
    >
      <div className="prose">{text}</div>
    </Modal>
  );
}

/** "Goes to the trash and is deleted after N days" — shared by every remove action. */
export function TrashNote() {
  const { data } = useQuery({ queryKey: ["trash-summary"], queryFn: () => api.get<TrashSummary>("/trash/summary") });
  if (!data) return null;
  return (
    <>
      {data.retention_days > 0
        ? tn(data.retention_days, "The file goes to the trash and is deleted permanently after {n} day, unless you restore it.", "The file goes to the trash and is deleted permanently after {n} days, unless you restore it.")
        : t("The file goes to the trash and stays there until you empty it.")}
    </>
  );
}
