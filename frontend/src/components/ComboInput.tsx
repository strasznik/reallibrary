import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useMemo, useRef, useState, type TextareaHTMLAttributes } from "react";
import { api } from "../api";
import { t } from "../i18n";
import { runOptions, type ComboOption, type SeriesRun } from "../seriesRuns";
import { cx } from "../util";
import WrapInput from "./WrapInput";

export type Option = string | ComboOption;
const row = (o: Option): ComboOption => (typeof o === "string" ? { value: o, label: o, key: o } : o);

/** Existing values of a text field (publishers, series of a library, universes), most used first. `kind` "book": a
 *  book's field whatever its library (a book's "Universe" lists the book universes, never Marvel / DC). */
export function useSuggestions(
  field: "publisher" | "series" | "universe" | "author" | "cycle" | "title_group",
  libraryId?: number | null,
  enabled = true,
  kind?: "book",
) {
  const params = new URLSearchParams();
  if (libraryId) params.set("library_id", String(libraryId));
  if (kind) params.set("kind", kind);
  const qs = params.toString() ? `?${params}` : "";
  const data = useQuery({
    queryKey: ["suggest", field, libraryId ?? null, kind ?? null],
    queryFn: () => api.get<string[] | SeriesRun[]>(`/suggest/${field}${qs}`),
    staleTime: 60_000,
    enabled,
  }).data;
  // series: one row per series, so same-name runs are separate options that carry their series id
  return useMemo((): Option[] => {
    if (!data?.length) return [];
    return typeof data[0] === "string" ? (data as string[]) : runOptions(data as SeriesRun[], t);
  }, [data]);
}

const fold = (s: string) => s.normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase();

type Props = Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "value" | "onChange" | "rows"> & {
  value: string;
  onChange: (value: string) => void;
  options: Option[];
  /** a value taken from the list (the Dump saves it at once); ``key``: the option's own key when it has one (a
   *  series id: the run picked among series of one name) */
  onPick?: (value: string, key?: string) => void;
};

/**
 * A text field with a list: a click shows every existing value to pick from; typing filters the list, and any
 * text is still allowed (a new publisher or series). Keyboard: arrows (ArrowDown opens the list), Enter, Escape. A
 * long value wraps onto more lines (WrapInput) instead of scrolling sideways.
 * focus alone (a dialog focusing its first field) no longer opens the list, and while the
 * list is open the caller's onBlur waits for a tap on it: a pick cancels it, so a phone sends the picked value only,
 * not first the half-typed text.
 */
export default function ComboInput({ value, onChange, options, onPick, className, onBlur, onKeyDown, onFocus, ...rest }: Props) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState(false); // the list filters only once the user types
  const [active, setActive] = useState(-1);
  const listId = useId();
  const listRef = useRef<HTMLUListElement>(null);
  const closeTimer = useRef<number | undefined>(undefined);
  // the caller's onBlur held back while a tap on the list may still come
  const pendingBlur = useRef<{ timer: number; run: () => void } | null>(null);
  const runPendingBlur = () => {
    const p = pendingBlur.current;
    if (!p) return;
    window.clearTimeout(p.timer);
    pendingBlur.current = null;
    p.run();
  };
  const cancelPendingBlur = () => {
    if (pendingBlur.current) window.clearTimeout(pendingBlur.current.timer);
    pendingBlur.current = null;
  };
  useEffect(
    () => () => {
      window.clearTimeout(closeTimer.current);
      runPendingBlur(); // leaving (a dialog closing, another page): what was typed is still committed
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  const shown = useMemo(() => {
    const rows = options.map(row);
    if (!typed || !value.trim()) return rows.slice(0, 300);
    const q = fold(value.trim());
    const starts = rows.filter((o) => fold(o.value).startsWith(q));
    const contains = rows.filter((o) => !fold(o.value).startsWith(q) && fold(o.label).includes(q));
    return [...starts, ...contains].slice(0, 300);
  }, [options, typed, value]);

  useEffect(() => {
    if (active >= 0) listRef.current?.children[active]?.scrollIntoView({ block: "nearest" });
  }, [active]);

  const pick = (o: ComboOption) => {
    window.clearTimeout(closeTimer.current);
    cancelPendingBlur(); // the half-typed text is not committed: the pick is
    onChange(o.value);
    setOpen(false);
    setTyped(false);
    setActive(-1);
    onPick?.(o.value, o.key !== o.value ? o.key : undefined);
  };

  return (
    <div className="combo">
      <WrapInput
        {...rest}
        className={className}
        value={value}
        role="combobox"
        aria-expanded={open && shown.length > 0}
        aria-controls={listId}
        aria-autocomplete="list"
        autoComplete="off"
        onFocus={(e) => {
          window.clearTimeout(closeTimer.current);
          runPendingBlur(); // focus came back before the tap: the earlier blur stands
          setTyped(false);
          onFocus?.(e);
        }}
        onClick={() => setOpen(true)}
        onChange={(e) => {
          onChange(e.target.value);
          setTyped(true);
          setOpen(true);
          setActive(-1);
        }}
        onBlur={(e) => {
          // a tap on the list (phones) blurs the input before the click lands: close a moment later
          closeTimer.current = window.setTimeout(() => setOpen(false), 200);
          if (!onBlur) return;
          if (open && shown.length > 0) {
            cancelPendingBlur();
            const run = () => onBlur(e);
            pendingBlur.current = { run, timer: window.setTimeout(runPendingBlur, 200) };
          } else onBlur(e);
        }}
        onKeyDown={(e) => {
          if (!open && e.key === "ArrowDown") {
            e.preventDefault();
            setOpen(true);
            return;
          }
          if (open && shown.length && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            setActive((a) => (e.key === "ArrowDown" ? Math.min(shown.length - 1, a + 1) : Math.max(0, a - 1)));
            return;
          }
          if (e.key === "Enter" && open && active >= 0 && shown[active]) {
            e.preventDefault();
            pick(shown[active]);
            return;
          }
          if (e.key === "Escape" && open) {
            e.stopPropagation(); // closes the list, not the dialog around it
            setOpen(false);
            return;
          }
          onKeyDown?.(e);
        }}
      />
      {open && shown.length > 0 && (
        <ul className="combo-list" id={listId} role="listbox" ref={listRef}>
          {shown.map((o, i) => (
            <li
              key={o.key}
              role="option"
              aria-selected={o.value === value}
              className={cx(i === active && "active", o.value === value && "current")}
              // desktop: keep the input focused while clicking; phones: the click comes after the blur (see onBlur),
              // and a finger scrolling the list never picks
              onMouseDown={(e) => e.preventDefault()}
              onClick={(e) => {
                e.preventDefault(); // inside a <label>: no second click forwarded to the input (it would reopen)
                pick(o);
              }}
            >
              {o.label}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
