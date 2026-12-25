// Admin -> Users (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): registration, the user
// list and the administrator's password ("#password", the old /admin/password).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api, type User, type AdminLibrary } from "../../api";
import { useUser } from "../../App";
import KeysToo from "../../components/KeysToo";
import Modal, { Confirm } from "../../components/Modal";
import SelectAll from "../../components/SelectAll";
import { useRun } from "../../components/Toast";
import { t } from "../../i18n";
import { dateTime } from "../../util";
import { Toggle, useSettings } from "../../components/SettingControls";
import { PasswordForm } from "../AccountPage";

// --- users --------------------------------------------------------------------------------

/** 0.46: "Allow new accounts" (was in Settings -> Display and accounts), and whether the value still comes
 * from RC_ALLOW_REGISTRATION (never saved here). */
function Registration() {
  const { settings: s, save } = useSettings();
  const qc = useQueryClient();
  if (!s) return null;
  return (
    <Toggle
      id="set-allow_registration"
      label={t("Allow new accounts")}
      hint={
        <>
          {t("On: anyone who opens the app can create an account (not an administrator). Off: nobody can; the very first account can always be created.")}{" "}
          {s.allow_registration_from_env
            ? t("Now set by RC_ALLOW_REGISTRATION in the server's environment ({value}): it has never been saved here. Once you switch it here, the environment no longer counts.", {
                value: s.allow_registration ? t("on") : t("off"),
              })
            : t("Saved here: RC_ALLOW_REGISTRATION no longer counts.")}
        </>
      }
      checked={s.allow_registration}
      onChange={async (v) => {
        await save({ allow_registration: v });
        qc.invalidateQueries({ queryKey: ["auth"] });
      }}
    />
  );
}

type Account = User & { created_at: string; library_ids: number[] | null; device_keys: number; ai_keys: number };

function LibraryAccess({ user, close }: { user: Account; close: () => void }) {
  const qc = useQueryClient();
  const run = useRun();
  const [all, setAll] = useState(user.library_ids === null);
  const [selected, setSelected] = useState<number[]>(user.library_ids ?? []);
  const [busy, setBusy] = useState(false);
  const { data, isError } = useQuery({ queryKey: ["admin-libraries"], queryFn: () => api.get<AdminLibrary[]>("/admin/libraries") });
  const save = async () => {
    setBusy(true);
    // library_ids_before: access changed in another window since this dialog opened is not taken back
    const ok = await run(() => api.patch("/admin/users/" + user.id, { library_ids: all ? null : selected, library_ids_before: user.library_ids }), t("Saved"));
    setBusy(false);
    qc.invalidateQueries({ queryKey: ["users"] }); // also after a refusal: the dialog then shows what is stored
    if (ok) close();
  };
  const libraries = data?.filter((lib) => !lib.is_dump) ?? [];
  return <Modal title={t("Library access for {name}", { name: user.username })} onClose={close}
    footer={<><button className="btn" onClick={close}>{t("Cancel")}</button>
      <button className="btn btn-primary" disabled={!data || busy || isError} onClick={save}>{t("Save")}</button></>}>
    <label className="check"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
      {t("All current and future libraries")}</label>
    {!all && <fieldset className="mt">
      <legend>{t("Allowed libraries")}</legend>
      {libraries.length > 1 && <div className="row gap-s wrap mb">
        <SelectAll count={libraries.length} onAll={() => setSelected(libraries.map((lib) => lib.id))} onNone={() => setSelected([])} />
      </div>}
      {libraries.map((lib) => (
        <label key={lib.id} className="check mb"><input type="checkbox" checked={selected.includes(lib.id)}
          onChange={(e) => setSelected(e.target.checked ? [...selected, lib.id] : selected.filter(id => id !== lib.id))} />
          {lib.name}{!lib.enabled && " · " + t("Disabled")}</label>
      ))}
      {!selected.length && <p className="alert alert-warn">{t("No libraries will be available.")}</p>}
      <p className="muted small">{t("Shared reading plans are hidden for restricted accounts.")}</p>
    </fieldset>}
    {isError && <p role="alert">{t("Library not available")}</p>}
    <p className="muted small">{t("Saving signs this reader out. Previously downloaded files stay on their devices.")}</p>
  </Modal>;
}

function Users() {
  const me = useUser();
  const qc = useQueryClient();
  const runRequest = useRun();
  const { data: users } = useQuery({ queryKey: ["users"], queryFn: () => api.get<Account[]>("/admin/users") });
  const [accessOf, setAccessOf] = useState<number | null>(null);
  const access = users?.find((u) => u.id === accessOf);
  const [removing, setRemoving] = useState<User | null>(null);
  const [resetting, setResetting] = useState<Account | null>(null);
  const [newPassword, setNewPassword] = useState("");
  const [keysToo, setKeysToo] = useState(false);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    const done = await runRequest(fn, ok);
    if (done) qc.invalidateQueries({ queryKey: ["users"] });
    return done;
  };
  const closeReset = () => {
    setResetting(null);
    setNewPassword("");
    setKeysToo(false);
  };

  return (
    <section className="panel">
      <div className="panel-title">{t("Users")}</div>
      <Registration />
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th>{t("Username")}</th>
              <th>{t("Created")}</th>
              <th>{t("Administrator")}</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {users?.map((u) => (
              <tr key={u.id}>
                <td className="strong">{u.username}</td>
                <td>{dateTime(u.created_at)}</td>
                <td>
                  <input
                    type="checkbox"
                    role="switch"
                    className="switch"
                    checked={u.is_admin}
                    disabled={u.id === me.id}
                    onChange={(e) => run(() => api.patch(`/admin/users/${u.id}`, { is_admin: e.target.checked }), t("Saved"))}
                  />
                </td>
                <td className="row gap-s wrap">
                  {!u.is_admin && <button className="btn btn-small" onClick={() => setAccessOf(u.id)}>
                    {t("Libraries")} · {u.library_ids === null ? t("All") : u.library_ids.length}
                  </button>}
                  <button className="btn btn-small" onClick={() => setResetting(u)}>
                    {t("Set password")}
                  </button>
                  {u.id !== me.id && (
                    <button className="btn btn-small btn-danger-ghost" onClick={() => setRemoving(u)} aria-label={t("Delete")}>
                      <Trash2 size={14} />
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {access && <LibraryAccess key={String(access.library_ids)} user={access} close={() => setAccessOf(null)} />}
      {resetting && (
        <Modal
          title={t("New password for {name}", { name: resetting.username })}
          onClose={closeReset}
          footer={
            <>
              <button className="btn" onClick={closeReset}>
                {t("Cancel")}
              </button>
              <button
                className="btn btn-primary"
                disabled={newPassword.length < 8}
                onClick={async () => {
                  if (await run(() => api.patch(`/admin/users/${resetting.id}`, { password: newPassword, remove_keys: keysToo }), t("Password changed"))) {
                    // the administrator's own keys are listed in My account and in the form below
                    for (const key of ["api-keys", "mcp-keys"]) qc.invalidateQueries({ queryKey: [key] });
                    closeReset();
                  }
                }}
              >
                {t("Set password")}
              </button>
            </>
          }
        >
          <label className="field">
            <span>{t("New password (min. 8 characters)")}</span>
            <input type="password" autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} autoFocus />
          </label>
          <KeysToo devices={resetting.device_keys} ai={resetting.ai_keys} checked={keysToo} onChange={setKeysToo} />
        </Modal>
      )}
      {removing && (
        <Confirm
          title={t("Delete account {name}?", { name: removing.username })}
          text={
            <>
              <p>{t("What goes, for good: how far this account read, listened and watched, its statuses, goals and reading history, its shelves, favourites and queue, its highlights and the notes on them, its saved views, and the keys of its devices and AI clients with what those devices sent.")}</p>
              <p>{t("What stays: the whole collection, also the articles and videos this account saved, and the notes in “My notes”.")}</p>
            </>
          }
          confirmLabel="Delete"
          danger
          onConfirm={() => run(() => api.del(`/admin/users/${removing.id}`), t("Deleted"))}
          onClose={() => setRemoving(null)}
        />
      )}
    </section>
  );
}

/** /admin/users: the users, then Change password ("#password"). */
export default function UsersSection() {
  return (
    <>
      <Users />
      <section id="password" className="panel narrow-panel admin-section">
        <div className="panel-title">{t("Change administrator password")}</div>
        <PasswordForm />
      </section>
    </>
  );
}
