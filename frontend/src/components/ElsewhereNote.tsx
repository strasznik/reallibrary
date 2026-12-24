import { t } from "../i18n";

/** Read, heard or watched further on another device while this page was open: one quiet line and the user's choice
 *  (placeKeeper.ts). `text` says where that is; `inPage`: under a player, not over a reader's page. */
export default function ElsewhereNote({ text, onGo, onStay, inPage = false }: {
  text: string;
  onGo: () => void;
  onStay: () => void;
  inPage?: boolean;
}) {
  return (
    <div className={inPage ? "elsewhere-note in-page" : "elsewhere-note"} role="status" data-testid="elsewhere-note"
         onPointerDown={(e) => e.stopPropagation()} onClick={(e) => e.stopPropagation()}>
      <span>{text}</span>
      <span className="row gap-s">
        <button className="btn btn-small btn-primary" onClick={onGo}>{t("Go there")}</button>
        <button className="btn btn-small" onClick={onStay}>{t("Stay here")}</button>
      </span>
    </div>
  );
}
