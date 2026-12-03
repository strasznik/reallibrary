// "What's new" after an update (backend services/whats_new.py): opens by itself once after an update (/auth/status
// whats_new), and any time from the version number in the footer (openWhatsNew). The text is in the UI language
// (HISTORY.pl.md for Polish; a section without its Polish twin is shown in English and says so). OK, the close button,
// Escape or a click outside mark it seen, so it does not come back until the next update.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { api, type AuthStatus } from "../api";
import { t, useLang } from "../i18n";
import { headline, opensByItself, type WhatsNewData, type WhatsNewEntry, type WhatsNewVersion } from "../whatsNew";
import { inlineMarkdown } from "./InlineMarkdown";
import Modal from "./Modal";

const OPEN_EVENT = "rl:whats-new";

/** Opens the dialog (the footer's version number). */
export function openWhatsNew(): void {
  window.dispatchEvent(new Event(OPEN_EVENT));
}

function Note({ entry }: { entry: WhatsNewEntry }) {
  // one bold line per change; a tap unfolds the rest (long HISTORY lines filled a phone screen each)
  const { head, body } = headline(entry.text);
  const points = entry.points.length > 0 && (
    <ul>
      {entry.points.map((pt, j) => (
        <li key={j}>{inlineMarkdown(pt)}</li>
      ))}
    </ul>
  );
  if (!body && !points) return <li><strong>{inlineMarkdown(head)}</strong></li>;
  return (
    <li>
      <details className="whats-new-note">
        <summary><strong>{inlineMarkdown(head)}</strong></summary>
        {body && <div className="whats-new-body">{inlineMarkdown(body)}</div>}
        {points}
      </details>
    </li>
  );
}

function InEnglish({ shown }: { shown?: boolean }) {
  return shown ? <span className="muted small whats-new-en"> {t("(in English)")}</span> : null;
}

function VersionNotes({ v, heading }: { v: WhatsNewVersion; heading: boolean }) {
  return (
    <section className="whats-new-version">
      {heading && (
        <h4>
          {v.version}
          {v.date && <span className="muted small"> · {v.date}</span>}
        </h4>
      )}
      {v.features.length > 0 && (
        <>
          {v.features_in_english && (
            <p className="muted small">
              <InEnglish shown />
            </p>
          )}
          <ul className="whats-new-list">
            {v.features.map((e, i) => (
              <Note key={i} entry={e} />
            ))}
          </ul>
        </>
      )}
      {v.fixes.length > 0 && (
        <details className="whats-new-fixes">
          <summary>
            {t("Also fixed ({n})", { n: v.fixes.length })}
            <InEnglish shown={v.fixes_in_english} />
          </summary>
          <ul className="whats-new-list small">
            {v.fixes.map((e, i) => (
              <Note key={i} entry={e} />
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

export default function WhatsNew() {
  const qc = useQueryClient();
  const [lang] = useLang();
  const { data: status } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status"), staleTime: 60_000 });
  const [open, setOpen] = useState(false);
  const autoOpened = useRef(false);

  useEffect(() => {
    const onOpen = () => setOpen(true);
    window.addEventListener(OPEN_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_EVENT, onOpen);
  }, []);

  // after an update: once, by itself
  useEffect(() => {
    if (opensByItself(status) && !autoOpened.current) {
      autoOpened.current = true;
      setOpen(true);
    }
  }, [status]);

  const { data, isError } = useQuery({
    queryKey: ["whats-new", lang, status?.user?.id],
    queryFn: () => api.get<WhatsNewData>(`/auth/whats-new?lang=${lang}`),
    enabled: open,
    staleTime: 5 * 60_000,
  });

  const close = useCallback(async () => {
    setOpen(false);
    if (!status?.whats_new) return; // opened again from the footer: nothing to store
    qc.setQueryData<AuthStatus>(["auth"], (old) => old && { ...old, whats_new: false });
    try {
      await api.post("/auth/whats-new/seen");
      qc.invalidateQueries({ queryKey: ["whats-new"] });
    } catch {
      qc.invalidateQueries({ queryKey: ["auth"] }); // not stored: it opens again next time
    }
  }, [status?.whats_new, qc]);

  if (!open || !status?.user) return null;
  const versions = data?.versions ?? [];
  const title = t("What's new in {v}", { v: data?.current ?? status.version });
  return (
    <Modal
      title={title}
      onClose={close}
      footer={
        <>
          {status.user.is_admin && (
            <Link className="btn btn-ghost" to="/admin/updates#history" onClick={close}>
              {t("Full version history")}
            </Link>
          )}
          <button className="btn btn-primary" onClick={close}>
            {t("OK")}
          </button>
        </>
      }
    >
      <div className="whats-new">
        {isError && <p className="warn-text">{t("The change notes could not be loaded.")}</p>}
        {!data && !isError && <div className="page-loading" />}
        {data && data.pending && versions.length > 1 && (
          <p className="muted small">{t("Since your last visit ({v}):", { v: data.last_seen ?? "" })}</p>
        )}
        {data && !versions.length && <p className="muted">{t("No change notes for this version.")}</p>}
        {versions.map((v) => (
          <VersionNotes key={v.version} v={v} heading={versions.length > 1} />
        ))}
      </div>
    </Modal>
  );
}
