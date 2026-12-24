import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, Copy, KeyRound, Plus, Trash2, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { api } from "../api";
import { useUser } from "../App";
import { t } from "../i18n";
import { claudeCommand, codexCommands, mcpJson, mcpUrl } from "../mcp";
import { dateTime } from "../util";
import { Confirm } from "./Modal";
import { useRun, useToast } from "./Toast";

interface McpKey {
  id: number;
  name: string;
  prefix: string;
  allow_write: boolean;
  created_at: string;
  last_used_at: string | null;
  key?: string;
}

/** 1.7: the warning of the MCP switch (Admin -> Settings) and of a key that may change things (Account). */
export function McpWarning({ short = false }: { short?: boolean }) {
  return (
    <div className="alert alert-warn small" role="note" data-testid="mcp-warning">
      <TriangleAlert size={16} aria-hidden />{" "}
      <strong>{t("Careful:")}</strong>{" "}
      {short
        ? t("with this key the AI can change metadata, tags, lists and reading state by itself. It reads text from your items and articles, which can contain instructions meant for it. Every change is logged.")
        : t("an AI connected through MCP can change metadata, tags, lists and reading state (with a key that allows changes). It reads text from your items and articles, which can contain instructions meant for it, and it sends what it reads to the AI service it uses. Every change is logged (Admin → Diagnostics → Logs, “AI changes”).")}
    </div>
  );
}

/** Account -> AI clients: keys for an AI app the user runs (Claude Code, Codex CLI, LM Studio) and how to connect it. */
export default function McpKeys() {
  const user = useUser();
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun();
  const { data } = useQuery({
    queryKey: ["mcp-keys"],
    queryFn: () => api.get<{ enabled: boolean; keys: McpKey[] }>("/mcp-keys"),
  });
  const [name, setName] = useState("");
  const [write, setWrite] = useState(false);
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<McpKey | null>(null);
  const [removing, setRemoving] = useState<McpKey | null>(null);
  const origin = window.location.origin;
  if (!data || (!data.enabled && !data.keys.length)) return null; // switched off: nothing to show

  const ready = !!name.trim() && !creating;
  const create = async () => {
    setCreating(true); // a second click would make a second key, and only the last one is shown
    await run(async () => {
      const k = await api.post<McpKey>("/mcp-keys", { name: name.trim(), allow_write: write });
      setCreated(k);
      setName("");
      setWrite(false);
      qc.invalidateQueries({ queryKey: ["mcp-keys"] });
    });
    setCreating(false);
  };
  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast(t("Copied"), "success");
    } catch {
      toast(t("Copy it by hand — the browser blocked the clipboard."), "error");
    }
  };

  return (
    <section className="panel" id="ai-clients">
      <div className="panel-title">
        <Bot size={18} aria-hidden /> {t("AI clients (MCP)")}
      </div>
      <p className="small muted">
        {t("An AI app you run yourself (Claude Code, Codex CLI, LM Studio ...) can search your library, see what you read and, with a key that allows changes, edit it for you. Make a key for each app; it can be revoked at any time.")}
      </p>
      {!data.enabled && <div className="alert alert-warn small">{t("The MCP endpoint is switched off (Admin → Metadata and AI → AI clients (MCP))")}</div>}
      {!user.is_admin && (
        <p className="small muted">{t("Your key can change your own reading state, queue, favourites and shelves; editing metadata and tags needs an administrator's key.")}</p>
      )}
      <dl className="facts">
        <div>
          <dt>{t("Address")}</dt>
          <dd className="row gap-s">
            <code className="break">{mcpUrl(origin)}</code>
            <button className="icon-btn small" onClick={() => copy(mcpUrl(origin))} aria-label={t("Copy")}>
              <Copy size={14} />
            </button>
          </dd>
        </div>
        <div>
          <dt>{t("Sign-in")}</dt>
          <dd>
            <code>Authorization: Bearer …</code> {t("(the key, in this header only)")}
          </dd>
        </div>
      </dl>

      {created?.key && (
        <div className="key-reveal">
          <div className="strong">
            <KeyRound size={16} /> {t("Key for {name} — copy it now, it is shown only once", { name: created.name })}
          </div>
          <div className="row gap-s">
            <code className="break grow">{created.key}</code>
            <button className="btn btn-small" onClick={() => copy(created.key!)}>
              <Copy size={14} /> {t("Copy")}
            </button>
          </div>
          <Snippet label={t("Claude Code: run in a terminal")} text={claudeCommand(origin, created.key)} copy={copy} />
          <Snippet label={t("Codex CLI: run in a terminal (the key goes in an environment variable)")} text={codexCommands(origin, created.key)} copy={copy} />
          <Snippet label={t("LM Studio (and other apps with an mcp.json): add this server to the file")} text={mcpJson(origin, created.key)} copy={copy} />
          <div className="small muted">{t("The key works like your password for these tools: keep it out of shared files and chats.")}</div>
        </div>
      )}

      {data.enabled && (
        <>
          <div className="row gap-s wrap mt">
            <input
              className="grow"
              placeholder={t("App name, e.g. Claude Code on my laptop")}
              value={name}
              maxLength={128}
              onChange={(e) => setName(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && ready && create()}
            />
            <button className="btn btn-primary" disabled={!ready} onClick={create}>
              <Plus size={16} /> {t("Create key")}
            </button>
          </div>
          <label className="check small mt">
            <input type="checkbox" checked={write} onChange={(e) => setWrite(e.target.checked)} data-testid="mcp-allow-write" />
            {t("Allow changes (metadata, tags, lists, reading state)")}
          </label>
          {write ? <McpWarning short /> : <div className="small muted">{t("Without it the key only reads.")}</div>}
        </>
      )}

      {!!data.keys.length && (
        <div className="table-wrap mt">
          <table className="table">
            <thead>
              <tr>
                <th>{t("App")}</th>
                <th>{t("Key")}</th>
                <th>{t("Last used")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.keys.map((k) => (
                <tr key={k.id}>
                  <td className="strong">{k.name}</td>
                  <td>
                    <code>{k.prefix}…</code> <span className="fmt">{k.allow_write ? t("changes allowed") : t("read only")}</span>
                  </td>
                  <td className="small nowrap">{k.last_used_at ? dateTime(k.last_used_at) : t("never")}</td>
                  <td>
                    <button className="btn btn-small btn-danger-ghost" onClick={() => setRemoving(k)} aria-label={t("Revoke")}>
                      <Trash2 size={14} />
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {removing && (
        <Confirm
          title={t("Revoke the key for {name}?", { name: removing.name })}
          text={t("The AI app loses access immediately.")}
          confirmLabel="Revoke"
          danger
          onConfirm={async () => {
            await api.del(`/mcp-keys/${removing.id}`);
            qc.invalidateQueries({ queryKey: ["mcp-keys"] });
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </section>
  );
}

function Snippet({ label, text, copy }: { label: string; text: string; copy: (text: string) => void }) {
  return (
    <div className="mt">
      <div className="row gap-s center-v">
        <span className="strong small grow">{label}</span>
        <button className="btn btn-small" onClick={() => copy(text)}>
          <Copy size={14} /> {t("Copy")}
        </button>
      </div>
      <pre className="example mcp-snippet">{text}</pre>
    </div>
  );
}
