// 0.90: the TipTap extensions of the user's notes editor (components/NoteEditor.tsx), apart so that
// scripts/test-own-notes.mjs reads and writes Markdown with exactly the editor's set (tables, task lists, pictures).
import { Image } from "@tiptap/extension-image";
import { TaskItem, TaskList } from "@tiptap/extension-list";
import { TableKit } from "@tiptap/extension-table";
import { Markdown } from "@tiptap/markdown";
import StarterKit from "@tiptap/starter-kit";
import type { AnyExtension } from "@tiptap/core";

export function noteExtensions(): AnyExtension[] {
  return [
    StarterKit.configure({
      underline: false, // not Markdown
      link: {
        openOnClick: false,
        autolink: true,
        linkOnPaste: true,
        defaultProtocol: "https",
        HTMLAttributes: { rel: "noopener noreferrer nofollow", target: "_blank" },
      },
    }),
    Image.configure({ inline: false, allowBase64: false }),
    TaskList,
    TaskItem.configure({ nested: true }),
    TableKit.configure({ table: { resizable: false } }),
    Markdown,
  ];
}
