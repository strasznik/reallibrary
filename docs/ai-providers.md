# AI provider integration

The administrator configures providers in Settings. The browser receives provider IDs and display metadata.
Keep secrets in server settings and preserve the stored key when a settings edit omits it.

Use `settings_store.provider_chain` with `services.ai.with_fallback`. An explicit ID selects that provider
alone. Automatic selection follows the enabled providers in priority order. Report an unknown ID or a disabled
provider before making a network request. Keep manual suggestions reviewable and respect owner-edited fields.

Test with a local fake service. Read the complete request body before replying to a POST. Verify fallback,
disabled providers, redacted settings responses and a failed request. The [MCP guide](mcp.md) covers the
separate inbound client API and its keys. See [settings](settings.md) for the switches.
