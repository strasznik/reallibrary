// Admin -> System: the backups, HTTPS with the reverse proxy, the mail server and the notice of new versions.
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type HttpsStatus } from "../../api";
import { Fold, reg, Toggle, useSettings } from "../../components/SettingControls";
import SmtpPanel from "../../components/SmtpPanel";
import { t } from "../../i18n";
import type { SmtpSettings } from "../../sendToReader";
import Backups from "./Backups";
import Https from "./Https";

export default function SystemSection() {
  const qc = useQueryClient();
  const { settings: s, save } = useSettings();
  const { data: https } = useQuery({ queryKey: ["https"], queryFn: () => api.get<HttpsStatus>("/admin/https") });
  const { data: smtp } = useQuery({ queryKey: ["smtp"], queryFn: () => api.get<SmtpSettings>("/admin/smtp") });
  if (!s) return <div className="page-loading" />;
  return (
    <div className="settings">
      <Backups />
      <Fold id="fold-https" label={t("HTTPS")} note={https && (https.enabled ? t("On") : t("Off"))} holds={["https", "proxies", "set-cookie_secure", "set-trusted_proxies"]}>
        <Https />
      </Fold>
      <Fold id="email" label={t("E-mail (Send to Kindle)")} note={smtp && (smtp.configured ? t("Set up") : t("Not set up"))}>
        <SmtpPanel />
      </Fold>
      <section className="panel" id="versions">
        <div className="panel-title">{t("New versions")}</div>
        <Toggle
          {...reg("update_check")}
          checked={s.update_check !== false}
          onChange={async (v) => {
            await save({ update_check: v });
            qc.invalidateQueries({ queryKey: ["auth"] });
          }}
        />
      </section>
    </div>
  );
}
