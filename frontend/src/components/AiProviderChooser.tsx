import { useQuery } from "@tanstack/react-query";
import { Sparkles } from "lucide-react";
import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";
import { api, type AiProviderBrief, type AuthStatus } from "../api";
import { t } from "../i18n";
import Modal from "./Modal";
import { useToast } from "./Toast";

/** Human names of the provider kinds (Admin → Metadata and AI and the chooser). */
export const AI_KIND_LABELS: Record<AiProviderBrief["kind"], string> = {
  local: "Local model (Ollama, LM Studio…)",
  anthropic: "Anthropic (Claude) — API key",
  openai: "OpenAI — API key",
  chatgpt: "ChatGPT subscription — EXPERIMENTAL",
  foundry: "Azure AI Foundry — endpoint, deployment, key",
  openrouter: "OpenRouter — API key, many models",
};

type Pick = () => Promise<string | null>;

const ChooserContext = createContext<Pick>(async () => null);

/** The provider id that means "the priority order": the server uses #1 and moves to the next when it is down. */
export const AUTO_PROVIDER = "auto";

/**
 * `useAiProvider()` → `pick()`: the id of the AI provider to use for the next AI action. One switched-on
 * provider: its id. Several: "auto" (the priority order set in Admin → Metadata and AI), or, when the admin asked
 * for it ("Ask which AI to use"), the one picked in "Which AI should do this?". None: says so and resolves to
 * null (as does Cancel). Pass the id as `?provider=`.
 */
export const useAiProvider = () => useContext(ChooserContext);

export function AiProviderChooser({ children }: { children: ReactNode }) {
  const toast = useToast();
  const { data } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const providers = data?.ai_providers ?? [];
  const ask = !!data?.ai_ask_provider;
  const [open, setOpen] = useState(false);
  const resolver = useRef<((id: string | null) => void) | null>(null);

  const pick = useCallback<Pick>(() => {
    if (!providers.length) {
      toast(t("AI is not configured (Admin → Metadata and AI)"), "error");
      return Promise.resolve(null);
    }
    if (providers.length === 1) return Promise.resolve(providers[0].id);
    if (!ask) return Promise.resolve(AUTO_PROVIDER);
    return new Promise((resolve) => {
      resolver.current?.(null); // a second request replaces a forgotten one
      resolver.current = resolve;
      setOpen(true);
    });
  }, [providers, ask, toast]);

  const done = (id: string | null) => {
    resolver.current?.(id);
    resolver.current = null;
    setOpen(false);
  };

  return (
    <ChooserContext.Provider value={pick}>
      {children}
      {open && (
        <Modal title={t("Which AI should do this?")} onClose={() => done(null)}>
          <div className="ai-choices">
            <button className="btn ai-choice" onClick={() => done(AUTO_PROVIDER)}>
              <Sparkles size={16} />
              <span className="grow">
                <span className="strong">{t("In priority order")}</span>
                <span className="muted small">{t("The first one; the next one if it does not answer")}</span>
              </span>
            </button>
            {providers.map((p, i) => (
              <button key={p.id} className="btn ai-choice" onClick={() => done(p.id)}>
                <span className="ai-rank">{i + 1}</span>
                <span className="grow">
                  <span className="strong">{p.label}</span>
                  <span className="muted small">
                    {t(AI_KIND_LABELS[p.kind] ?? p.kind)}
                    {p.model ? ` · ${p.model}` : ""}
                  </span>
                </span>
              </button>
            ))}
          </div>
        </Modal>
      )}
    </ChooserContext.Provider>
  );
}
