import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, KeyRound, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, type AuthStatus } from "../api";
import { useUser } from "../App";
import { plainHttpOrigin } from "../deviceAddress";
import { t } from "../i18n";
import { dateTime } from "../util";
import { Confirm } from "./Modal";
import { useRun, useToast } from "./Toast";

interface DeviceKey {
  id: number;
  name: string;
  prefix: string;
  created_at: string;
  last_used_at: string | null;
  /** ".epub,.mobi": the key opens only these file types (an e-paper reader); "" = everything */
  formats?: string;
  /** 0.70: the user's own short password, accepted only from the home network */
  lan_only?: boolean;
  key?: string;
}

// 0.70: the book formats a key may be limited to (an e-paper reader opens only some)
const KEY_FORMATS = [
  { ext: "epub", label: "EPUB" },
  { ext: "mobi", label: "MOBI" },
  { ext: "azw3", label: "AZW3" },
];

/** Per-device API keys for OPDS readers (Panels, Chunky, KOReader…). */
export default function DeviceKeys() {
  const user = useUser();
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun();
  const { data: keys } = useQuery({ queryKey: ["api-keys"], queryFn: () => api.get<DeviceKey[]>("/keys") });
  const [name, setName] = useState("");
  const [formats, setFormats] = useState<string[]>([]);
  const [lanOnly, setLanOnly] = useState(false);
  const [password, setPassword] = useState("");
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<DeviceKey | null>(null);
  const [removing, setRemoving] = useState<DeviceKey | null>(null);
  const opdsUrl = `${window.location.origin}/opds/`;
  const nowUrl = `${window.location.origin}/api/now-reading`;
  // e-paper readers: plain http (a self-signed certificate may be refused). Every signed-in user reads the server's
  // own http address in /auth/status (it knows the public http port, the browser on https does not).
  const { data: auth } = useQuery({ queryKey: ["auth"], queryFn: () => api.get<AuthStatus>("/auth/status") });
  const httpOrigin = plainHttpOrigin(window.location.origin, auth?.http_url);
  const syncUrl = `${httpOrigin}/kosync`;

  const ready = !!name.trim() && !(lanOnly && password.length < 4) && !creating;
  const create = async () => {
    setCreating(true); // a second click would make a second key, and only the last one is shown
    await run(async () => {
      const k = await api.post<DeviceKey>("/keys", {
        name: name.trim(),
        formats: formats.join(","),
        lan_only: lanOnly,
        password: lanOnly ? password : undefined,
      });
      setCreated(k);
      if (k.lan_only) toast(t("Home-network password saved for {name}", { name: k.name }), "success");
      setName("");
      setPassword("");
      qc.invalidateQueries({ queryKey: ["api-keys"] });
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
    <section className="panel">
      <div className="panel-title">{t("Reading apps (OPDS)")}</div>
      <p className="small muted">
        {t(
          "Panels, Chunky, KOReader and other OPDS readers can browse and stream your library. Create a key for each device; it works instead of your password and can be revoked at any time.",
        )}
      </p>
      <dl className="facts">
        <div>
          <dt>{t("Catalog address")}</dt>
          <dd className="row gap-s">
            <code className="break">{opdsUrl}</code>
            <button className="icon-btn small" onClick={() => copy(opdsUrl)} aria-label={t("Copy")}>
              <Copy size={14} />
            </button>
          </dd>
        </div>
        <div>
          <dt>{t("Username")}</dt>
          <dd>
            <code>{user.username}</code>
          </dd>
        </div>
        <div>
          <dt>{t("Password")}</dt>
          <dd>{t("the device key")}</dd>
        </div>
        <div>
          <dt>{t("Now reading (Home Assistant, e-paper)")}</dt>
          <dd>
            <div className="row gap-s">
              <code className="break">{nowUrl}</code>
              <button className="icon-btn small" onClick={() => copy(nowUrl)} aria-label={t("Copy")}>
                <Copy size={14} />
              </button>
            </div>
            <div className="small muted">
              {t("What you read now and how far, as JSON; the cover at …/now-reading/cover (width=300, gray=1 for e-paper). The device key goes in ?key= or the X-Api-Key header.")}
            </div>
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
          <div className="strong mt">{t("Enter on the device")}</div>
          <dl className="facts">
            <CopyFact label={t("Catalog address (OPDS)")} value={created.formats ? `${httpOrigin}/opds/` : opdsUrl} copy={copy} />
            <CopyFact label={t("Progress sync server (KOReader Sync)")} value={syncUrl} copy={copy} />
            <CopyFact label={t("Username")} value={user.username} copy={copy} />
            <CopyFact label={t("Password")} value={created.key} copy={copy} />
            <div>
              <dt>{t("Document matching")}</dt>
              <dd>{t("Binary — then “Authenticate”, not “Sign Up”")}</dd>
            </div>
          </dl>
          <ol className="howto small">
            <li>{t("KOReader / CrossPoint: Settings → System → KOReader Sync: the server address, username and password above.")}</li>
            <li>{t("OPDS catalog: add a server with the catalog address, username and password above (on CrossPoint at http://crosspoint.local/settings → OPDS Servers).")}</li>
            <li>{t("Use http://, not https://, on e-paper readers: they may refuse the self-signed certificate.")}</li>
          </ol>
          <div className="small muted">
            {t("For apps without a login field use this address (it contains the key):")}{" "}
            <code className="break">{`${window.location.origin}/opds/key/${created.key}/`}</code>
          </div>
          <div className="small muted">
            {t("Home Assistant / e-paper, with this key:")} <code className="break">{`${nowUrl}?key=${created.key}`}</code>{" "}
            · <code className="break">{`${nowUrl}/cover?key=${created.key}&width=300`}</code>
          </div>
        </div>
      )}

      <div className="row gap-s wrap mt">
        <input
          className="grow"
          placeholder={t("Device name, e.g. iPad – Panels")}
          value={name}
          maxLength={128}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && ready && create()}
        />
        <button className="btn btn-primary" disabled={!ready} onClick={create}>
          <Plus size={16} /> {t("Create key")}
        </button>
      </div>
      <div className="small mt">
        <div className="strong">{t("Only these book formats (e-paper readers): the catalog shows nothing else")}</div>
        <div className="row gap-s wrap">
          {KEY_FORMATS.map((f) => (
            <label key={f.ext} className="check">
              <input
                type="checkbox"
                checked={formats.includes(f.ext)}
                onChange={(e) => setFormats((prev) => (e.target.checked ? [...prev, f.ext] : prev.filter((x) => x !== f.ext)))}
              />
              {f.label}
            </label>
          ))}
        </div>
        <div className="muted">{t("None ticked: everything (comics and EPUB books). Xteink with CrossPoint reads EPUB; a Kindle reads MOBI and AZW3.")}</div>
      </div>
      <label className="check small mt">
        <input type="checkbox" checked={lanOnly} onChange={(e) => setLanOnly(e.target.checked)} />
        {t("Home network only, with my own short password instead of a generated key")}
      </label>
      {lanOnly && (
        <div className="sub-setting small">
          <input
            type="password"
            autoComplete="new-password"
            placeholder={t("Password (at least 4 characters)")}
            value={password}
            maxLength={64}
            onChange={(e) => setPassword(e.target.value)}
          />
          <div className="alert alert-warn small mt">
            <strong>{t("Careful:")}</strong>{" "}
            {t("A short password is easy to guess. It works only from addresses of your home network (and never in an address with the key); keep the reading apps off the internet. Use it with your user name: OPDS username and password, KOReader Sync / CrossPoint Sync username and password. Ten wrong tries lock an address out for 10 minutes.")}
          </div>
        </div>
      )}
      <details className="mt small">
        <summary className="strong">{t("Xteink X4 with CrossPoint: how to connect")}</summary>
        <ol className="howto">
          <li>{t("Create a key above with EPUB ticked and copy it (it is shown only once); or tick “Home network only” and choose your own short password.")}</li>
          <li>{t("On the reader open File Transfer and join your Wi-Fi; on a computer open http://crosspoint.local/settings (or the address the reader shows, /settings).")}</li>
          <li>
            {t("In “OPDS Servers” add a server: name RealLibrary, address")} <code className="break">{`${httpOrigin}/opds/`}</code>,{" "}
            {t("username: your RealLibrary user name ({user}), password: the key.", { user: user.username })}
          </li>
          <li>{t("Without a username and password field, use the address with the key in it (shown after creating the key).")}</li>
          <li>{t("Use http://, not https://: the reader may refuse the self-signed certificate. On the reader: Settings → System → OPDS Servers, or browse from the home screen, pick a library, a book, and download it.")}</li>
        </ol>
        <div className="strong mt">{t("Reading progress in sync (KOReader Sync)")}</div>
        <ol className="howto">
          <li>
            {t("On the reader: Settings → System → KOReader Sync. Sync Server URL:")} <code className="break">{syncUrl}</code>
          </li>
          <li>{t("Username: your RealLibrary user name ({user}); password: the same device key (a key made with this version or later).", { user: user.username })}</li>
          <li>{t("Document matching: Binary (it recognises the book by its contents, whatever the file is called on the reader). Then “Authenticate” — not “Sign Up”.")}</li>
          <li>{t("Books copied from “Download all books” (one ZIP) have other file names than in the library: keep document matching on “Binary”, not “Filename”, or their progress will not sync.")}</li>
          <li>{t("Where you stop on the reader shows in RealLibrary (Continue reading, the book opens there in the browser); where you stop in the browser, the reader picks up at its next sync.")}</li>
        </ol>
        <div className="strong mt">{t("Xteink X4 Pro: CrossPoint Sync (progress per device, bookmarks, clippings, reading stats)")}</div>
        <ol className="howto">
          <li>
            {t("On the reader: Settings → System → CrossPoint Sync. Server URL:")} <code className="break">{syncUrl}</code>
          </li>
          <li>{t("Username: your RealLibrary user name ({user}); password: the device key or your home-network password.", { user: user.username })}</li>
          <li>{t("Turn on “Send Metadata” so RealLibrary knows the title of each book, and “Sync Clippings” for your highlights: they show under the book's “Highlights and notes”.")}</li>
          <li>{t("Progress of every device is kept apart; the newest one opens the book in the browser too. Reading time the reader counts shows on the book's page.")}</li>
          <li>{t("Not offered: connectors (Hardcover, Readwise ...), the public profile, sleep images and imports; the reader skips them.")}</li>
        </ol>
      </details>

      {!!keys?.length && (
        <div className="table-wrap mt">
          <table className="table">
            <thead>
              <tr>
                <th>{t("Device")}</th>
                <th>{t("Key")}</th>
                <th>{t("Last used")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {keys.map((k) => (
                <tr key={k.id}>
                  <td className="strong">{k.name}</td>
                  <td>
                    {k.lan_only ? <span className="fmt">{t("Home network, own password")}</span> : <code>{k.prefix}…</code>}{" "}
                    {k.formats && <span className="fmt">{k.formats.replace(/\./g, "").toUpperCase()}</span>}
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
          text={t("The device loses access to the catalog immediately.")}
          confirmLabel="Revoke"
          danger
          onConfirm={async () => {
            // a failure is reported by Confirm, which keeps the dialog open
            await api.del(`/keys/${removing.id}`);
            qc.invalidateQueries({ queryKey: ["api-keys"] });
          }}
          onClose={() => setRemoving(null)}
        />
      )}
    </section>
  );
}

function CopyFact({ label, value, copy }: { label: string; value: string; copy: (text: string) => void }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd className="row gap-s">
        <code className="break">{value}</code>
        <button className="icon-btn small" onClick={() => copy(value)} aria-label={t("Copy")}>
          <Copy size={14} />
        </button>
      </dd>
    </div>
  );
}
