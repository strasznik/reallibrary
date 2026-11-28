// Admin -> HTTPS (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): the certificate, the mode
// switch and the trusted proxies.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2, Upload } from "lucide-react";
import { useState } from "react";
import { api, type HttpsStatus } from "../../api";
import Modal, { Confirm } from "../../components/Modal";
import { useRun, useToast } from "../../components/Toast";
import { t } from "../../i18n";
import { cx, dateTime } from "../../util";
import { reg, Toggle, useSettings } from "../../components/SettingControls";

export default function Https() {
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun();
  const { data: st } = useQuery({ queryKey: ["https"], queryFn: () => api.get<HttpsStatus>("/admin/https") });
  const [names, setNames] = useState(window.location.hostname);
  const [certFile, setCertFile] = useState<File | null>(null);
  const [keyFile, setKeyFile] = useState<File | null>(null);
  const [switching, setSwitching] = useState<null | boolean>(null);
  const [removing, setRemoving] = useState(false);
  const [waiting, setWaiting] = useState<string | null>(null);
  if (!st) return <div className="page-loading" />;

  const refresh = (next: HttpsStatus) => qc.setQueryData(["https"], next);
  const upload = async () => {
    if (!certFile || !keyFile) return;
    const [cert, key] = await Promise.all([certFile.text(), keyFile.text()]);
    await run(async () => refresh(await api.post<HttpsStatus>("/admin/https/certificate", { cert, key })), t("Certificate saved"));
  };
  const generate = () =>
    run(
      async () => refresh(await api.post<HttpsStatus>("/admin/https/self-signed", { names: names.split(/[\s,]+/).filter(Boolean) })),
      t("Certificate created"),
    );
  // called from Confirm, which reports a failure and keeps the dialog open
  const remove = async () => {
    refresh(await api.del<HttpsStatus>("/admin/https/certificate"));
    toast(t("Certificate removed"), "success");
  };
  const toggle = async (enabled: boolean) => {
    const r = await api.put<{ restarting: boolean; url: string }>("/admin/https", { enabled });
    if (!r.restarting) {
      toast(t("Saved. Restart the app to apply."), "success");
      qc.invalidateQueries({ queryKey: ["https"] });
      return;
    }
    setWaiting(r.url);
    // The app restarts in the new mode: wait until this server has gone (open connections may keep it
    // a few seconds), give the new one a moment to start, then open the new address.
    const started = Date.now();
    while (Date.now() - started < 30_000) {
      await new Promise((ok) => setTimeout(ok, 700));
      const alive = await fetch("/api/health", { cache: "no-store", redirect: "manual" }).then((res) => res.ok, () => false);
      if (!alive) break;
    }
    await new Promise((ok) => setTimeout(ok, 2500));
    window.location.assign(r.url + window.location.pathname);
  };
  const cert = st.certificate;

  return (
    <div className="settings">
      <section className="panel" id="https">
        <div className="panel-title">{t("HTTPS")}</div>
        <p className="muted small">
          {t("Encrypts the connection between your devices and the app. Plain HTTP addresses are redirected to HTTPS while it is on.")}
        </p>
        <dl className="facts">
          <div>
            <dt>{t("Status")}</dt>
            <dd>
              {st.enabled ? t("On") : t("Off")}
              {st.enabled !== st.active && <span className="muted small"> — {t("this page is open over {s}", { s: st.active ? "HTTPS" : "HTTP" })}</span>}
            </dd>
          </div>
          <div>
            <dt>{t("Address")}</dt>
            <dd className="break">{st.enabled ? st.https_url : st.http_url}</dd>
          </div>
        </dl>
        {!st.supervised && (
          <p className="small warn-text">{t("The app is not running from the Docker image, so switching needs a manual restart.")}</p>
        )}
        <div className="row gap-s wrap">
          {st.enabled ? (
            <button className="btn" onClick={() => setSwitching(false)}>
              {t("Turn HTTPS off")}
            </button>
          ) : (
            <button className="btn btn-primary" disabled={!cert} onClick={() => setSwitching(true)} title={cert ? undefined : t("Add a certificate first")}>
              {t("Turn HTTPS on")}
            </button>
          )}
        </div>
        <p className="muted small mt">
          {t("Locked out? Over SSH on the server: {cmd}", { cmd: "docker exec reallibrary python -m app.manage https off && docker restart reallibrary" })}
        </p>
      </section>

      <section className="panel">
        <div className="panel-title">{t("Certificate")}</div>
        {cert ? (
          <>
            <dl className="facts">
              <div>
                <dt>{t("Addresses")}</dt>
                <dd className="break">{cert.names.join(", ") || cert.subject}</dd>
              </div>
              <div>
                <dt>{t("Issued by")}</dt>
                <dd className="break">{cert.self_signed ? t("Self-signed") : cert.issuer}</dd>
              </div>
              <div>
                <dt>{t("Valid until")}</dt>
                <dd className={cx(cert.days_left < 21 && "warn-text")}>
                  {dateTime(cert.not_after)} · {t("{n} days left", { n: cert.days_left })}
                </dd>
              </div>
            </dl>
            {cert.self_signed && (
              <p className="muted small">
                {t("Browsers warn once about a self-signed certificate; accept it on each device. Some OPDS reader apps refuse such certificates.")}
              </p>
            )}
            <button className="btn btn-small btn-danger-ghost" disabled={st.enabled} onClick={() => setRemoving(true)} title={st.enabled ? t("Turn HTTPS off before removing the certificate") : undefined}>
              <Trash2 size={14} /> {t("Remove certificate")}
            </button>
          </>
        ) : (
          <p className="muted small">{t("No certificate yet. Upload your own, or create a self-signed one below.")}</p>
        )}
      </section>

      <section className="panel">
        <div className="panel-title">{t("Upload a certificate")}</div>
        <p className="muted small">
          {t("PEM files: the certificate with its intermediate chain (often fullchain.pem) and the matching private key (privkey.pem). The pair is checked before it is saved.")}
        </p>
        <label className="field">
          <span>{t("Certificate (PEM)")}</span>
          <input type="file" accept=".pem,.crt,.cer" onChange={(e) => setCertFile(e.target.files?.[0] ?? null)} />
        </label>
        <label className="field">
          <span>{t("Private key (PEM)")}</span>
          <input type="file" accept=".pem,.key" onChange={(e) => setKeyFile(e.target.files?.[0] ?? null)} />
        </label>
        <button className="btn" disabled={!certFile || !keyFile} onClick={upload}>
          <Upload size={16} /> {t("Save certificate")}
        </button>
      </section>

      <section className="panel">
        <div className="panel-title">{t("Create a self-signed certificate")}</div>
        <p className="muted small">{t("Enough for a home network. List every address you open the app with (IP and host names), separated by spaces or commas.")}</p>
        <label className="field">
          <span>{t("Addresses")}</span>
          <input className="wide" value={names} onChange={(e) => setNames(e.target.value)} />
        </label>
        <button className="btn" disabled={!names.trim()} onClick={generate}>
          <Plus size={16} /> {t("Create certificate")}
        </button>
      </section>

      {switching !== null && (
        <Confirm
          title={switching ? t("Turn HTTPS on?") : t("Turn HTTPS off?")}
          text={t("The app restarts (a few seconds) and opens at {url}. Running jobs are interrupted; most resume on their own.", {
            url: switching ? st.https_url : st.http_url,
          })}
          confirmLabel={switching ? "Turn HTTPS on" : "Turn HTTPS off"}
          onConfirm={() => toggle(switching)}
          onClose={() => setSwitching(null)}
        />
      )}
      {removing && (
        <Confirm
          title={t("Remove certificate?")}
          text={t("The certificate and its private key are deleted from the server.")}
          confirmLabel="Remove certificate"
          danger
          onConfirm={remove}
          onClose={() => setRemoving(false)}
        />
      )}
      {waiting && (
        <Modal title={t("Restarting…")} onClose={() => setWaiting(null)}>
          <p>{t("Opening {url} in a moment.", { url: waiting })}</p>
          <a className="btn btn-primary" href={waiting}>
            {t("Open now")}
          </a>
        </Modal>
      )}
      <TrustedProxies />
    </div>
  );
}

/** 0.70: reverse proxies whose X-Forwarded-For is believed for "home network only" device passwords. */
function TrustedProxies() {
  const { settings: s, save } = useSettings();
  if (!s) return null;
  const value = (s.trusted_proxies ?? []).join(", ");
  return (
    <section className="panel" id="proxies">
      <div className="panel-title">{t("Home network and proxies")}</div>
      <p className="muted small">
        {t("Device passwords marked “Home network only” work only from private addresses (192.168.x.x, 10.x.x.x, ...). What a reverse proxy says about a request (the client address, https, the host name) is believed only when the proxy is listed here: then the address it forwards for decides, also for the brake on wrong passwords. Leave it empty when no reverse proxy forwards to this app.")}
      </p>
      <label className="toggle-row" id="set-trusted_proxies">
        <div>
          <div className="strong">{t("Trusted proxies")}</div>
          <div className="muted small">{t("IP addresses, separated by commas, of the reverse proxy in front of this app. Without it, a page opened through the proxy's https name gets no Secure cookie and http:// links.")}</div>
        </div>
        <input className="num-input wide" defaultValue={value} onBlur={(e) => e.target.value !== value && save({ trusted_proxies: e.target.value.split(/[\s,]+/).filter(Boolean) })} />
      </label>
      {/* was only RC_COOKIE_SECURE; the variable stays the default until this is saved */}
      <Toggle {...reg("cookie_secure", "https")} checked={!!s.cookie_secure} onChange={(v) => save({ cookie_secure: v })} />
    </section>
  );
}
