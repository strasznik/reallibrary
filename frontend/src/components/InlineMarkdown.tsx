// The inline markup of HISTORY.md lines (Admin -> Updates -> Version history, the "What's new" dialog).
import type { ReactNode } from "react";

/** HISTORY.md text: `code` and **bold**, the rest as plain text (never HTML). */
export function inlineMarkdown(text: string): ReactNode[] {
  return text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g).map((part, i) =>
    part.startsWith("`") && part.endsWith("`") && part.length > 1 ? (
      <code key={i}>{part.slice(1, -1)}</code>
    ) : part.startsWith("**") && part.endsWith("**") && part.length > 3 ? (
      <strong key={i}>{part.slice(2, -2)}</strong>
    ) : (
      part
    ),
  );
}
