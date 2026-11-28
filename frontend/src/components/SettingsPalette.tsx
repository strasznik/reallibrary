// The settings search as a dialog over any page (Ctrl+K / Cmd+K / "/", administrators only; Layout opens it). A chunk
// of its own: the settings registry is loaded the first time it opens.
import { t } from "../i18n";
import Modal from "./Modal";
import SettingsSearch from "./SettingsSearch";

export default function SettingsPalette({ onClose }: { onClose: () => void }) {
  // a touch screen has no arrow keys: no key hints there
  const touch = typeof window !== "undefined" && !!window.matchMedia?.("(pointer: coarse)").matches;
  return (
    <Modal
      title={t("Search in settings")}
      onClose={onClose}
      footer={touch ? undefined : <span className="muted small settings-palette-keys">{t("↑ ↓ choose · Enter opens · Esc closes")}</span>}
    >
      <SettingsSearch variant="palette" onDone={onClose} />
    </Modal>
  );
}
