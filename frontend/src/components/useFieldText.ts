import { useState } from "react";
import { followedText } from "../changedTexts";

/** The text of a field that is saved in place, following the item's value (changedTexts.ts `followedText`). */
export function useFieldText(value: string): [string, (text: string) => void] {
  const [text, setText] = useState(value);
  const [before, setBefore] = useState(value);
  if (value !== before) {
    setBefore(value);
    setText(followedText(text, before, value));
  }
  return [text, setText];
}
