import { useEffect, useRef } from "react";
import { ButtonKeys } from "./readerKeys";

/** The `ButtonKeys` of an open reader; it hears every click on the page (not those inside a book's frame). */
export function useButtonKeys(): ButtonKeys {
  const keys = useRef<ButtonKeys>(null);
  keys.current ??= new ButtonKeys();
  const mine = keys.current;
  useEffect(() => {
    const onClick = (e: MouseEvent) => mine.click(e);
    window.addEventListener("click", onClick, true);
    return () => window.removeEventListener("click", onClick, true);
  }, [mine]);
  return mine;
}
