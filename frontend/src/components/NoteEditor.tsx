// the visual Markdown editor of the user's own notes (TipTap, MIT; loaded as its own chunk only
// when a notes panel opens). Typing works like a word processor; Markdown shortcuts ("# ", "- ", "**") work too.
// Links: the toolbar button, a pasted address over selected text, or an address typed (made a link). Pictures: pasted
// or dropped into the text, or the picture button: uploaded into the level's images folder and shown in place.
// 0.90: tables and task lists (noteExtensions.ts); a note the editor would not keep whole (raw HTML, footnotes, ...)
// opens read only with a warning until the user chooses "Edit anyway"; "Open link" opens the link at the cursor.
import { EditorContent, useEditor, type Editor } from "@tiptap/react";
import {
  BetweenHorizontalEnd, BetweenVerticalEnd, Bold, Code, ExternalLink, Grid2x2X, Heading2, ImagePlus, Italic, Link as LinkIcon, List, ListChecks,
  ListOrdered, Quote, Redo2, Strikethrough, Table, TriangleAlert, Undo2, Unlink,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { t } from "../i18n";
import { noteExtensions } from "../noteExtensions";
import { imageExt, openableLink, sameNote } from "../ownNotes";
import { cx } from "../util";

export interface NoteEditorProps {
  /** the note as the editor shows it (relative links already pointed at the app: ownNotes.toEditor) */
  initial: string;
  editable: boolean;
  onChange: (markdown: string) => void;
  /** uploads a picture and returns the address to show it at (null: refused, the caller said why) */
  onImage: (file: File) => Promise<string | null>;
  onBlur?: () => void;
}

export default function NoteEditor({ initial, editable, onChange, onImage, onBlur }: NoteEditorProps) {
  const change = useRef(onChange);
  const image = useRef(onImage);
  const blur = useRef(onBlur);
  change.current = onChange;
  image.current = onImage;
  blur.current = onBlur;

  const insertImages = async (editor: Editor, files: File[], pos?: number) => {
    for (const file of files) {
      const src = await image.current(file);
      if (!src) continue;
      const node = { type: "image", attrs: { src, alt: "" } };
      if (pos != null) editor.chain().focus().insertContentAt(pos, node).run();
      else editor.chain().focus().insertContent(node).run();
    }
  };

  const editor = useEditor({
    extensions: noteExtensions(),
    content: initial,
    contentType: "markdown",
    editable,
    immediatelyRender: true,
    shouldRerenderOnTransaction: true, // the toolbar shows what is on at the cursor
    // 0.90: only the user's own edits count (never a read-only note, never the editor's own re-render)
    onUpdate: ({ editor }) => {
      if (editor.isEditable) change.current(editor.getMarkdown());
    },
    onBlur: () => blur.current?.(),
    editorProps: {
      attributes: { class: "note-editor-text prose", "data-testid": "note-text", spellcheck: "true" },
      handlePaste: (_view, event) => {
        const files = Array.from(event.clipboardData?.files ?? []).filter((f) => imageExt(f));
        if (!files.length || !editorRef.current) return false;
        event.preventDefault();
        void insertImages(editorRef.current, files);
        return true;
      },
      handleDrop: (view, event) => {
        const files = Array.from((event as DragEvent).dataTransfer?.files ?? []).filter((f) => imageExt(f));
        if (!files.length || !editorRef.current) return false;
        event.preventDefault();
        event.stopPropagation();
        const at = view.posAtCoords({ left: (event as DragEvent).clientX, top: (event as DragEvent).clientY });
        void insertImages(editorRef.current, files, at?.pos);
        return true;
      },
    },
  });
  const editorRef = useRef<Editor | null>(null);
  editorRef.current = editor;
  // 0.90: the editor's own Markdown of the note as it opened: something it cannot keep (it would be rewritten by the
  // first keystroke) makes the note read only until the user chooses otherwise
  const [lossy] = useState(() => !!editor && !!initial.trim() && !sameNote(initial, editor.getMarkdown()));
  const [anyway, setAnyway] = useState(false);
  const canEdit = editable && (!lossy || anyway);
  useEffect(() => {
    editor?.setEditable(canEdit, false); // 0.90: no "update": opening a note never saves it
  }, [editor, canEdit]);

  const pick = useRef<HTMLInputElement>(null);
  if (!editor) return null;
  const openHref = editor.isActive("link") ? openableLink(editor.getAttributes("link").href as string | undefined) : null;
  const inTable = editor.isActive("table");
  const link = () => {
    if (editor.isActive("link")) {
      editor.chain().focus().extendMarkRange("link").unsetLink().run();
      return;
    }
    const url = window.prompt(t("Link address (https://…)"), "https://");
    if (!url || url === "https://") return;
    const href = /^[a-z][a-z0-9+.-]*:/i.test(url) ? url : `https://${url}`;
    if (editor.state.selection.empty) {
      editor.chain().focus().insertContent({ type: "text", text: url, marks: [{ type: "link", attrs: { href } }] }).run();
    } else {
      editor.chain().focus().extendMarkRange("link").setLink({ href }).run();
    }
  };
  const openLink = () => {
    if (openHref) window.open(openHref, "_blank", "noopener,noreferrer");
  };
  return (
    <div className={cx("note-editor", !canEdit && "is-readonly")} data-testid="note-editor">
      {editable && lossy && !anyway && (
        <div className="alert alert-warn small note-lossy" data-testid="note-lossy">
          <TriangleAlert size={14} />{" "}
          {t("This note has formatting the editor cannot keep (for example HTML or footnotes): edit it in a text editor. Editing it here rewrites the whole note without that formatting.")}
          <div className="row gap-s wrap">
            <button type="button" className="btn btn-small" onClick={() => setAnyway(true)} data-testid="note-edit-anyway">{t("Edit anyway")}</button>
          </div>
        </div>
      )}
      {!canEdit && openHref && (
        <div className="note-toolbar" role="toolbar" aria-label={t("Formatting")}>
          <Tool label={t("Open link")} run={openLink} testid="note-open-link"><ExternalLink size={16} /></Tool>
        </div>
      )}
      {canEdit && (
        <div className="note-toolbar" role="toolbar" aria-label={t("Formatting")}>
          <Tool label={t("Bold")} on={editor.isActive("bold")} run={() => editor.chain().focus().toggleBold().run()}><Bold size={16} /></Tool>
          <Tool label={t("Italic")} on={editor.isActive("italic")} run={() => editor.chain().focus().toggleItalic().run()}><Italic size={16} /></Tool>
          <Tool label={t("Strikethrough")} on={editor.isActive("strike")} run={() => editor.chain().focus().toggleStrike().run()}><Strikethrough size={16} /></Tool>
          <Tool label={t("Heading")} on={editor.isActive("heading")} run={() => editor.chain().focus().toggleHeading({ level: 2 }).run()}><Heading2 size={16} /></Tool>
          <Tool label={t("Bulleted list")} on={editor.isActive("bulletList")} run={() => editor.chain().focus().toggleBulletList().run()}><List size={16} /></Tool>
          <Tool label={t("Numbered list")} on={editor.isActive("orderedList")} run={() => editor.chain().focus().toggleOrderedList().run()}><ListOrdered size={16} /></Tool>
          <Tool label={t("Task list")} on={editor.isActive("taskList")} run={() => editor.chain().focus().toggleTaskList().run()} testid="note-tasks"><ListChecks size={16} /></Tool>
          <Tool label={t("Quote")} on={editor.isActive("blockquote")} run={() => editor.chain().focus().toggleBlockquote().run()}><Quote size={16} /></Tool>
          <Tool label={t("Code")} on={editor.isActive("codeBlock")} run={() => editor.chain().focus().toggleCodeBlock().run()}><Code size={16} /></Tool>
          <Tool label={editor.isActive("link") ? t("Remove the link") : t("Add a link")} on={editor.isActive("link")} run={link} testid="note-link">
            {editor.isActive("link") ? <Unlink size={16} /> : <LinkIcon size={16} />}
          </Tool>
          {openHref && <Tool label={t("Open link")} run={openLink} testid="note-open-link"><ExternalLink size={16} /></Tool>}
          <Tool label={t("Add a picture")} run={() => pick.current?.click()} testid="note-image"><ImagePlus size={16} /></Tool>
          {inTable ? (
            <>
              <Tool label={t("Add a row")} run={() => editor.chain().focus().addRowAfter().run()} testid="note-table-row"><BetweenHorizontalEnd size={16} /></Tool>
              <Tool label={t("Add a column")} run={() => editor.chain().focus().addColumnAfter().run()} testid="note-table-col"><BetweenVerticalEnd size={16} /></Tool>
              <Tool label={t("Delete the table")} run={() => editor.chain().focus().deleteTable().run()} testid="note-table-delete"><Grid2x2X size={16} /></Tool>
            </>
          ) : (
            <Tool label={t("Insert a table")} run={() => editor.chain().focus().insertTable({ rows: 3, cols: 2, withHeaderRow: true }).run()} testid="note-table"><Table size={16} /></Tool>
          )}
          <span className="grow" />
          <Tool label={t("Undo")} run={() => editor.chain().focus().undo().run()}><Undo2 size={16} /></Tool>
          <Tool label={t("Redo")} run={() => editor.chain().focus().redo().run()}><Redo2 size={16} /></Tool>
          <input ref={pick} type="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden onChange={(e) => {
            const files = Array.from(e.target.files ?? []);
            e.target.value = "";
            if (files.length) void insertImages(editor, files);
          }} />
        </div>
      )}
      <EditorContent editor={editor} />
    </div>
  );
}

function Tool({ label, on, run, testid, children }: { label: string; on?: boolean; run: () => void; testid?: string; children: ReactNode }) {
  return (
    <button type="button" className={cx("icon-btn note-tool", on && "is-on")} title={label} aria-label={label} aria-pressed={on}
            onMouseDown={(e) => e.preventDefault()} onClick={run} data-testid={testid}>
      {children}
    </button>
  );
}
