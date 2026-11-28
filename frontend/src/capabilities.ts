// Actions that need an optional service (an AI provider, a ComicVine key, a Whisper server) follow one rule: while
// the service is not set up, ordinary users do not see them and admins see them switched off, with a hint that
// names where to set it up. ``/auth/status`` says what is set up (``features``); a server that does not say
// (an older build) or a status not loaded yet hides nothing.

export type Capability = "ai" | "comicvine" | "subtitles";
export type Features = Partial<Record<Capability, boolean>>;

export interface Availability {
  /** the action is rendered at all */
  show: boolean;
  /** the action is rendered but cannot be used (admins, service not set up) */
  disabled: boolean;
  /** why it is switched off and where to set it up ("" when usable) */
  hint: string;
  /** the admin page that sets it up (a link where the component has room for one), null when usable */
  to: string | null;
}

/** Where each service is set up (Admin -> Settings / Libraries anchors). */
export const SETUP_LINK: Record<Capability, string> = {
  ai: "/admin#ai",
  comicvine: "/admin#comicvine",
  subtitles: "/admin/libraries#whisper",
};

// marks the hints below for the translation check (scripts/check-i18n.mjs); ``availability`` translates them
const t = (text: string) => text;

/** The hint of a switched-off action (English: the key of the translation). */
export const SETUP_HINT: Record<Capability, string> = {
  ai: t("No AI provider is set up: add one in Admin → Settings → AI providers"),
  comicvine: t("No ComicVine API key is set up: add it in Admin → Settings → ComicVine"),
  subtitles: t("Subtitles need a Whisper server and ffmpeg: set Whisper up in Admin → Libraries → Subtitles (Whisper)"),
};

const USABLE: Availability = { show: true, disabled: false, hint: "", to: null };
const HIDDEN: Availability = { show: false, disabled: true, hint: "", to: null };

/** Whether and how an action that needs ``cap`` is shown. ``status``: the ``/auth/status`` answer (or undefined
 * while it loads); ``isAdmin``: the signed-in user is an admin; ``translate``: ``t`` for the hint. */
export function availability(cap: Capability, status: { features?: Features | null } | null | undefined, isAdmin: boolean,
                             translate: (text: string) => string = (s) => s): Availability {
  const features = status?.features;
  if (!features || typeof features[cap] !== "boolean" || features[cap]) return USABLE;
  if (!isAdmin) return HIDDEN;
  return { show: true, disabled: true, hint: translate(SETUP_HINT[cap]), to: SETUP_LINK[cap] };
}
