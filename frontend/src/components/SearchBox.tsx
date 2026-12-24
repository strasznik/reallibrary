import { Search, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { createAddressText } from "../addressText";
import { t } from "../i18n";
import { cx } from "../util";

/** The search field of a page whose text lives in the address (addressText.ts). The letters are its own business: the
 *  page behind draws again only when the address changes. */
export default function SearchBox({
  value,
  onSearch,
  placeholder,
  label,
  delay = 350,
  trim,
  grow,
  autoFocus,
  textRef,
  children,
}: {
  /** the text in the address */
  value: string;
  /** puts a text into the address */
  onSearch: (text: string) => void;
  placeholder: string;
  label?: string;
  delay?: number;
  trim?: boolean;
  grow?: boolean;
  autoFocus?: boolean;
  /** what stands in the field right now, for the page */
  textRef?: RefObject<string>;
  /** drawn after the field, from what stands in it */
  children?: (text: string) => ReactNode;
}) {
  const [text, setText] = useState(value);
  const search = useRef(onSearch);
  useEffect(() => {
    search.current = onSearch;
  });
  // another page may be on its way already (its code is loading): then nothing goes into the address any more
  const [path] = useState(() => window.location.pathname);
  const [address] = useState(() =>
    createAddressText(value, { delay, trim, write: (x) => window.location.pathname === path && search.current(x) }),
  );
  useEffect(() => address.stop, [address]);
  useEffect(() => {
    const changed = address.fromAddress(value);
    if (changed !== undefined) setText(changed);
  }, [address, value]);
  useEffect(() => {
    if (textRef) textRef.current = text;
  }, [text, textRef]);
  const type = (x: string) => {
    setText(x);
    address.typed(x);
  };
  return (
    <>
      <div className={cx("search", grow && "grow")}>
        <Search size={16} />
        <input autoFocus={autoFocus} placeholder={placeholder} value={text} onChange={(e) => type(e.target.value)} aria-label={label} />
        {text && (
          <button className="icon-btn small" onClick={() => type("")} aria-label={t("Clear")}>
            <X size={14} />
          </button>
        )}
      </div>
      {children?.(text)}
    </>
  );
}
