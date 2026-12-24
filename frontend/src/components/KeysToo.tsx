import { t } from "../i18n";

/** With a new password: how many keys go on working without it (a session ends, a key does not), and the tick that
 *  removes them too. Nothing to show without keys. */
export default function KeysToo({ devices, ai, checked, onChange }: { devices: number; ai: number; checked: boolean; onChange: (v: boolean) => void }) {
  if (!devices && !ai) return null;
  return (
    <div className="small">
      <p className="muted">{t("These keys keep working after the change: reading apps {devices}, AI clients {ai}.", { devices, ai })}</p>
      <label className="check">
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} data-testid="keys-too" />
        {t("Remove them too: every app then needs a new key")}
      </label>
    </div>
  );
}
