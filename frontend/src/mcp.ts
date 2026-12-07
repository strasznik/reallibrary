// 1.7: what Account -> AI clients shows for an MCP key: the endpoint address on this instance's own origin and the
// set-up text for Claude Code, Codex CLI and LM Studio. Pure, checked by scripts/test-mcp.mjs.

/** The MCP endpoint on the origin the page was opened from (never a fixed host). */
export function mcpUrl(origin: string): string {
  return `${origin.replace(/\/+$/, "")}/mcp`;
}

/** A name a client may use for the server: letters, digits, "-" and "_" only. */
export const SERVER_NAME = "reallibrary";

/** Claude Code: one command (the key goes in the Authorization header, the only way this endpoint signs in). */
export function claudeCommand(origin: string, key: string): string {
  return `claude mcp add --transport http ${SERVER_NAME} ${mcpUrl(origin)} --header "Authorization: Bearer ${key}"`;
}

/** Codex CLI: the key is read from an environment variable at start (it never lands in config.toml). */
export const CODEX_ENV = "REALLIBRARY_MCP_KEY";

export function codexCommands(origin: string, key: string): string {
  return [
    `codex mcp add ${SERVER_NAME} --url ${mcpUrl(origin)} --bearer-token-env-var ${CODEX_ENV}`,
    `export ${CODEX_ENV}=${key}`,
  ].join("\n");
}

/** LM Studio (and other apps that read an mcp.json): the server with its header. */
export function mcpJson(origin: string, key: string): string {
  const servers = { [SERVER_NAME]: { url: mcpUrl(origin), headers: { Authorization: `Bearer ${key}` } } };
  return JSON.stringify({ mcpServers: servers }, null, 2);
}
