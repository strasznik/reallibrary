import { forwardRef, useCallback, useLayoutEffect, useRef, type TextareaHTMLAttributes } from "react";
import { cx } from "../util";

type Props = Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "value" | "rows"> & { value: string };

/** A line break typed or pasted into a one-line value becomes a space. */
export const oneLine = (v: string) => v.replace(/\s*[\r\n]+\s*/g, " ");

/**
 * A one-line text field whose text wraps onto more lines instead of scrolling sideways (long series names on a
 * phone). It is a textarea that grows with its content; Enter never adds a line: it submits the surrounding form,
 * as Enter in an <input> does, unless an onKeyDown handler already handled it (preventDefault).
 */
const WrapInput = forwardRef<HTMLTextAreaElement, Props>(function WrapInput(
  { value, className, onChange, onKeyDown, ...rest },
  outer,
) {
  const inner = useRef<HTMLTextAreaElement | null>(null);
  const setRef = useCallback(
    (el: HTMLTextAreaElement | null) => {
      inner.current = el;
      if (typeof outer === "function") outer(el);
      else if (outer) outer.current = el;
    },
    [outer],
  );
  const fit = useCallback(() => {
    const el = inner.current;
    if (!el) return;
    el.style.height = "auto";
    const cs = getComputedStyle(el);
    const border = parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth);
    el.style.height = `${el.scrollHeight + border}px`;
  }, []);
  useLayoutEffect(fit, [fit, value]);
  useLayoutEffect(() => {
    // the width decides the wrapping: refit when the field gets narrower or wider (rotation, dialog, sidebar)
    const el = inner.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let width = el.clientWidth;
    const ro = new ResizeObserver(() => {
      if (el.clientWidth !== width) {
        width = el.clientWidth;
        fit();
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [fit]);
  return (
    <textarea
      {...rest}
      ref={setRef}
      rows={1}
      value={value}
      className={cx("wrap-input", className)}
      onChange={(e) => {
        const clean = oneLine(e.target.value);
        if (clean !== e.target.value) e.target.value = clean;
        onChange?.(e);
      }}
      onKeyDown={(e) => {
        onKeyDown?.(e);
        if (e.nativeEvent.isComposing) return; // Enter confirms an IME composition
        if (e.defaultPrevented) return; // handled by the caller, e.g. ComboInput picked a list item with Enter
        if ((e.key === "Home" || e.key === "End") && !e.ctrlKey && !e.metaKey && !e.altKey) {
          // like an <input>: to the start / end of the whole value, not of the wrapped line
          const el = e.currentTarget;
          e.preventDefault();
          if (e.key === "End") el.setSelectionRange(e.shiftKey ? el.selectionStart : el.value.length, el.value.length, "forward");
          else el.setSelectionRange(0, e.shiftKey ? el.selectionEnd : 0, "backward");
          return;
        }
        if (e.key !== "Enter") return;
        e.preventDefault(); // never a line break
        e.currentTarget.form?.requestSubmit();
      }}
    />
  );
});

export default WrapInput;
