import type { Query } from "@tanstack/react-query";
import { ApiError } from "../api";
import { t } from "../i18n";

/** `refetchInterval` of the question the app starts with: an error of the server (its disk is full, it is still
 *  starting) is asked about again until there is an answer. No server at all is the offline page's business. */
export const askAgain = ({ state }: Pick<Query, "state">) => (state.data === undefined && state.error instanceof ApiError ? 5000 : false);

/** The app's name until the server has given its first answer; `failing`: it has answered with an error so far. */
export default function Splash({ failing, again }: { failing: boolean; again: () => unknown }) {
  return (
    <div className="splash">
      <div>RealLibrary</div>
      {failing && (
        <div className="splash-note" role="status">
          <p>{t("The server answered with an error. The app asks again every few seconds; the server's log says what is wrong.")}</p>
          <button className="btn" onClick={() => void again()}>
            {t("Try again")}
          </button>
        </div>
      )}
    </div>
  );
}
