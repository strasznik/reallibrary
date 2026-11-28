// Admin -> Users (moved out of pages/AdminPage.tsx in 0.90, a chunk loaded on first use): registration, the user
// list and the administrator's password ("#password", the old /admin/password).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { useState } from "react";
import { api, type User } from "../../api";
import { useUser } from "../../App";
import Modal, { Confirm } from "../../components/Modal";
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

function Users() {
  const me = useUser();
  const qc = useQueryClient();
  const runRequest = useRun();
  const { data: users } = useQuery({ queryKey: ["users"], queryFn: () => api.get<(User & { created_at: string })[]>("/admin/users") });
  const [removing, setRemoving] = useState<User | null>(null);
  const [resetting, setResetting] = useState<User | null>(null);
  const [newPassword, setNewPassword] = useState("");

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    const done = await runRequest(fn, ok);
    if (done) qc.invalidateQueries({ queryKey: ["users"] });
    return done;
  };
  const closeReset = () => {
    setResetting(null);
    setNewPassword("");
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
                <td className="row gap-s nowrap">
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
                  if (await run(() => api.patch(`/admin/users/${resetting.id}`, { password: newPassword }), t("Password changed"))) closeReset();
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
        </Modal>
      )}
      {removing && (
        <Confirm
          title={t("Delete account {name}?", { name: removing.username })}
          text={t("The account and its reading progress will be deleted.")}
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
