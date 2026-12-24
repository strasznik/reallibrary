// Saved articles: the "Save to RealLibrary" bookmarklet and the checks of its popup (pages/SaveArticle.tsx). Pure;
// scripts/test-article-bookmarklet.mjs checks it.
//
// How it works: the bookmarklet runs in the page the user is reading. A request from that page to RealLibrary would
// die on the page's Content-Security-Policy (connect-src) and on mixed content (an https page, an http instance),
// so it opens a small window on the instance's own origin instead (/save-article, a top-level page of the app:
// the user's session, the app's own CSRF header) and hands it the page through postMessage: the address, the title
// and the HTML the browser shows (so a page behind a sign-in the user can see is saved as they see it). Nothing is
// saved until the user presses Save in that window: any site could open it, and the bookmarklet's code runs in the
// visited page, so a key embedded in it would be readable there.

/** the window the bookmarklet opens, its size and the messages both sides send */
export const POPUP_NAME = "reallibrary-save";
export const POPUP_FEATURES = "width=520,height=640";
export const READY = "reallibrary-ready";
export const ARTICLE = "reallibrary-article";
/** the HTML the popup accepts (the server's limit for a page is the same) */
export const MAX_HTML_CHARS = 8 * 1024 * 1024;
/** how long the popup waits for the page from the bookmarklet before it offers the address alone */
export const WAIT_MS = 3000;
/** how long the popup only shows that the page is being saved before it says that it may be closed */
export const LONG_SAVE_MS = 30_000;
/** how long "Saved" stays before the popup closes by itself (time to press "Open it") */
export const CLOSE_AFTER_MS = 3000;

/** The bookmarklet for an instance at ``origin`` ("https://library.example.org"): one ``javascript:`` URL.
 *  ``blocked`` is the message shown when the browser blocks the window. The origin and the message are embedded as
 *  JSON strings, and the whole program is percent-encoded (no newline, no quote breaks out of it). The page goes
 *  only to ``origin`` (postMessage's target origin, never "*"), and only to the window it opened. */
export function bookmarklet(origin: string, blocked = "Allow pop-up windows for this site to save it to RealLibrary"): string {
  const o = JSON.stringify(origin.replace(/\/+$/, ""));
  const b = JSON.stringify(blocked);
  const code =
    "(function(){" +
    `var o=${o},u=location.href,ti=document.title;` +
    `var w=window.open(o+"/save-article?url="+encodeURIComponent(u)+"&title="+encodeURIComponent(ti),${JSON.stringify(POPUP_NAME)},${JSON.stringify(POPUP_FEATURES)});` +
    `if(!w){alert(${b});return;}` +
    "function f(e){" +
    `if(e.source!==w||e.origin!==o||!e.data||e.data.type!==${JSON.stringify(READY)})return;` +
    'window.removeEventListener("message",f);' +
    'var h="";try{h=document.documentElement.outerHTML;}catch(x){}' +
    `w.postMessage({type:${JSON.stringify(ARTICLE)},url:u,title:ti,html:h},o);` +
    "}" +
    'window.addEventListener("message",f);' +
    'setTimeout(function(){window.removeEventListener("message",f);},10000);' +
    "})();void 0";
  return "javascript:" + encodeURIComponent(code);
}

/** What the popup takes from a message: the page, or null for anything that is not the bookmarklet's answer. */
export interface ReceivedPage {
  url: string;
  title: string;
  html: string;
  /** where it came from (the visited page's origin), shown to the user */
  origin: string;
}

/** The popup's check of a message: only from the window that opened it (``opener``), of the bookmarklet's shape,
 *  with an http(s) address; the HTML is cut to ``MAX_HTML_CHARS`` (too long: dropped, the server fetches instead). */
export function acceptMessage(
  e: { source: unknown; origin: string; data: unknown },
  opener: unknown,
): ReceivedPage | null {
  if (!opener || e.source !== opener) return null;
  const d = e.data as Record<string, unknown> | null;
  if (!d || typeof d !== "object" || d.type !== ARTICLE) return null;
  if (typeof d.url !== "string" || !isWebAddress(d.url)) return null;
  const title = typeof d.title === "string" ? d.title.slice(0, 500) : "";
  const html = typeof d.html === "string" && d.html.length <= MAX_HTML_CHARS ? d.html : "";
  return { url: d.url.slice(0, 2048), title, html, origin: typeof e.origin === "string" ? e.origin : "" };
}

/** What the popup says about the job that saves the page. Queued is not saved: the server may refuse the address, or
 *  find nothing to read on the page; a save the app's restart interrupted does not go on by itself. */
export function saveOutcome(status: string | null | undefined): "saving" | "saved" | "failed" {
  if (status === "done") return "saved";
  return status === "failed" || status === "stopped" || status === "interrupted" ? "failed" : "saving";
}

export function isWebAddress(url: string): boolean {
  try {
    const u = new URL(url);
    return u.protocol === "http:" || u.protocol === "https:";
  } catch {
    return false;
  }
}

/** The host of an address without "www." ("" for anything else). */
export function siteOf(url: string | null | undefined): string {
  if (!url) return "";
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

/** The date a row of the list shows: the publication date when sorted by it (the saved date when the page named
 *  none), else the saved date. */
export function rowDate(item: { saved_at: string | null; published_at: string | null }, sort: "saved" | "published"): string | null {
  return sort === "published" ? item.published_at ?? item.saved_at : item.saved_at;
}
