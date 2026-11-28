// 0.56: My account -> E-readers (#reader): the user's own Send to Kindle address, and how a Kobo gets books (no
// e-mail delivery: a KEPUB over USB, or KOReader with the OPDS catalogue and sync).
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../api";
import { t } from "../i18n";
import type { MeReader } from "../sendToReader";
import { useRun } from "./Toast";

export default function ReaderDelivery() {
  const qc = useQueryClient();
  const run = useRun();
  const { data } = useQuery({ queryKey: ["me-reader"], queryFn: () => api.get<MeReader>("/me/reader") });
  const [address, setAddress] = useState<string | null>(null);
  useEffect(() => {
    if (data && address === null) setAddress(data.kindle_email);
  }, [data, address]);
  if (!data || address === null) return null;
  const save = () =>
    run(async () => {
      const res = await api.put<MeReader>("/me/reader", { kindle_email: address.trim() });
      qc.setQueryData(["me-reader"], res);
      qc.invalidateQueries({ queryKey: ["send-info"] });
      setAddress(res.kindle_email);
    }, t("Saved"));

  return (
    <section className="panel" id="reader">
      <div className="panel-title">{t("E-readers: Kindle and Kobo")}</div>
      <label className="field">
        <span>{t("Your Send to Kindle address")}</span>
        <div className="row gap-s">
          <input className="grow" type="email" value={address} onChange={(e) => setAddress(e.target.value)} placeholder="name_123@kindle.com" />
          <button className="btn" onClick={save} disabled={address.trim() === data.kindle_email}>
            {t("Save")}
          </button>
        </div>
      </label>
      <p className="small muted">
        {t("Amazon shows it under Manage Your Content and Devices → Preferences → Personal Document Settings. Add the sender address there to the “Approved Personal Document E-mail List”, or Amazon drops the e-mail.")}
      </p>
      {data.smtp_configured ? (
        <p className="small">
          {t("Sender address to approve:")} <code>{data.from_addr}</code> · {t("at most {n} MB per book", { n: data.max_mb ?? "?" })}
        </p>
      ) : (
        <p className="small muted">{t("E-mail is not set up yet (an administrator does it in Admin → Settings → E-mail)")}</p>
      )}
      <p className="small muted">
        {t("Kobo has no e-mail delivery. On a book's page, “Download for Kobo” gives a KEPUB (Kobo's own reader: page numbers, reading statistics); copy it to the Kobo over USB. With KOReader on the Kobo you need no KEPUB: add the catalog address and the progress sync server from “Reading apps” below, and KOReader downloads EPUBs and keeps your place in step with the browser.")}
      </p>
    </section>
  );
}
