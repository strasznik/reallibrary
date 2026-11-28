// A copyable code block (docker-compose and settings snippets): the setup wizard and the web search service block.
import { Copy } from "lucide-react";
import { t } from "../i18n";
import { useToast } from "./Toast";

export function Snippet({ text }: { text: string }) {
  const toast = useToast();
  return (
    <div className="setup-snippet">
      <pre>{text}</pre>
      <button
        type="button"
        className="btn btn-small"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(text);
            toast(t("Copied"), "success");
          } catch {
            toast(t("Copy it by hand — the browser blocked the clipboard."), "error");
          }
        }}
      >
        <Copy size={14} /> {t("Copy")}
      </button>
    </div>
  );
}
