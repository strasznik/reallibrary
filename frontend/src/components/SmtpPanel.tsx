// 0.56: Admin -> Settings -> E-mail (#email): the SMTP server "Send to Kindle" mails books through. The password is
// never sent back (password_set only): an empty field keeps the stored one, "Remove the password" clears it.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Mail, Send } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import type { SmtpSettings } from "../sendToReader";
import { useRun } from "./Toast";

type Draft = Pick<SmtpSettings, "host" | "port" | "security" | "user" | "from_addr" | "max_mb">;

export default function SmtpPanel() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({ queryKey: ["smtp"], queryFn: () => api.get<SmtpSettings>("/admin/smtp") });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [password, setPassword] = useState("");
  const [clear, setClear] = useState(false);
  const [testTo, setTestTo] = useState("");
  const [testing, setTesting] = useState(false);
  useEffect(() => {
    if (data && !draft) {
      setDraft({ host: data.host, port: data.port, security: data.security, user: data.user, from_addr: data.from_addr, max_mb: data.max_mb });
      setTestTo((v) => v || data.from_addr);
    }
  }, [data, draft]);
  if (!data || !draft) return null;
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft({ ...draft, [key]: value });

  const save = () =>
    run(async () => {
      const res = await api.put<SmtpSettings>("/admin/smtp", { ...draft, password, clear_password: clear });
      qc.setQueryData(["smtp"], res);
      qc.invalidateQueries({ queryKey: ["send-info"] });
      qc.invalidateQueries({ queryKey: ["me-reader"] });
      setPassword("");
      setClear(false);
    }, t("Saved"));
  const test = async () => {
    setTesting(true);
    await run(() => api.post("/admin/smtp/test", { to: testTo.trim() }), t("Test e-mail sent: check the inbox (and the spam folder)"));
    setTesting(false);
  };

  return (
    <section className="panel admin-section">
      <div className="panel-title">
        <Mail size={16} /> {t("E-mail (Send to Kindle)")}
      </div>
      <p className="small muted">
        {t("Books go to a Kindle by e-mail through this mail server. Each user enters their own Kindle address in My account, and adds the sender address below to Amazon's “Approved Personal Document E-mail List” (Amazon → Manage Your Content and Devices → Preferences → Personal Document Settings).")}
      </p>
      {!data.configured && <div className="alert alert-warn small">{t("Not set up: nothing can be sent until the server and the sender address are saved.")}</div>}
      <div className="form-grid">
        <label className="field">
          <span>{t("SMTP server")}</span>
          <input value={draft.host} onChange={(e) => set("host", e.target.value)} placeholder="smtp.example.org" autoComplete="off" />
        </label>
        <label className="field">
          <span>{t("Port")}</span>
          <input type="number" min={1} max={65535} value={draft.port} onChange={(e) => set("port", Number(e.target.value))} />
        </label>
        <label className="field">
          <span>{t("Security")}</span>
          <select
            value={draft.security}
            onChange={(e) => {
              const security = e.target.value as Draft["security"];
              setDraft({ ...draft, security, port: security === "ssl" ? 465 : security === "starttls" ? 587 : draft.port });
            }}
          >
            <option value="starttls">{t("STARTTLS (usually port 587)")}</option>
            <option value="ssl">{t("SSL/TLS (usually port 465)")}</option>
            <option value="none">{t("None (only inside your own network)")}</option>
          </select>
        </label>
        <label className="field">
          <span>{t("User name")}</span>
          <input value={draft.user} onChange={(e) => set("user", e.target.value)} autoComplete="off" />
        </label>
        <label className="field">
          <span>{t("Password")}</span>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder={data.password_set ? t("stored — leave empty to keep it") : ""}
            autoComplete="new-password"
          />
        </label>
        <label className="field">
          <span>{t("Sender address")}</span>
          <input type="email" value={draft.from_addr} onChange={(e) => set("from_addr", e.target.value)} placeholder="library@example.org" />
        </label>
        <label className="field">
          <span>{t("Largest e-mail (MB)")}</span>
          <input type="number" min={1} max={data.amazon_max_mb} value={draft.max_mb} onChange={(e) => set("max_mb", Number(e.target.value))} />
          <span className="small muted">{t("Amazon takes at most {n} MB per e-mail; many mail servers stop at 25 MB.", { n: data.amazon_max_mb })}</span>
        </label>
      </div>
      {data.password_set && (
        <label className="check small">
          <input type="checkbox" checked={clear} onChange={(e) => setClear(e.target.checked)} /> {t("Remove the stored password")}
        </label>
      )}
      <div className="row gap-s wrap mt">
        <button className="btn btn-primary" onClick={save}>
          {t("Save")}
        </button>
      </div>
      <div className="row gap-s wrap center-v mt">
        <input type="email" value={testTo} onChange={(e) => setTestTo(e.target.value)} placeholder={t("Test address")} aria-label={t("Test address")} />
        <button className="btn" onClick={test} disabled={!data.configured || testing || !testTo.trim()}>
          <Send size={14} /> {testing ? t("Sending…") : t("Send test e-mail")}
        </button>
      </div>
      <p className="small muted mt">
        {data.tools.kepubify ? t("Kobo: KEPUB conversion is available (kepubify).") : t("Kobo: kepubify is not installed; Kobo gets the plain EPUB.")}{" "}
        {data.tools.ebook_convert
          ? t("calibre's ebook-convert is installed: MOBI, AZW3 and FB2 books are converted to EPUB when needed.")
          : t("calibre is not installed: books without an EPUB or PDF cannot be sent to a Kindle.")}
      </p>
    </section>
  );
}
