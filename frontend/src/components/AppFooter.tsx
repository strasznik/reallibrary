import { useQuery } from "@tanstack/react-query";
import { api, type AuthStatus } from "../api";
import { t } from "../i18n";
import { openWhatsNew } from "./WhatsNew";

/** Where the project lives (the author's name in the footer links here). */
const REPO_URL = "https://github.com/strasznik/reallibrary";

/** Credits + release number, shown at the bottom of every page; signed in, the number opens "What's new". */
export default function AppFooter() {
  const { data } = useQuery({
    queryKey: ["auth"],
    queryFn: () => api.get<AuthStatus>("/auth/status"),
    staleTime: 60_000,
  });
  return (
    <footer className="app-footer">
      <span>
        {t("Designed and built by")}{" "}
        <a href={REPO_URL} target="_blank" rel="noreferrer" title="GitHub">
          <b>{data?.author ?? "real"}</b>
        </a>
      </span>
      <span className="dot" aria-hidden>
        ·
      </span>
      {data?.user ? (
        // signed in: the version opens "What's new" (the notes of this version, in the UI language)
        <button type="button" className="mono footer-version" onClick={openWhatsNew} title={t("What's new")}>
          {t("version")} {data.version}
        </button>
      ) : (
        <span className="mono">{t("version")} {data?.version ?? "…"}</span>
      )}
    </footer>
  );
}
