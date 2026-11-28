// The plain-http address of this app for e-paper readers (OPDS catalogue, KOReader Sync): many readers refuse a
// self-signed certificate, so DeviceKeys shows the http address. Pure, checked by scripts/test-device-address.mjs.

/** The http origin for e-paper readers. ``httpUrl`` is the server's own http address (GET /auth/status
 *  ``http_url``, for every signed-in user): it knows the public http port, which may differ from the https one.
 *  Without it, a page opened over http keeps its origin and an https one only changes the scheme (the port is
 *  kept: the server knows the http port, the browser does not). */
export function plainHttpOrigin(origin: string, httpUrl?: string | null): string {
  const fromServer = (httpUrl || "").trim().replace(/\/+$/, "");
  if (/^http:\/\/[^/]+$/i.test(fromServer)) return fromServer;
  return origin.replace(/^https:/i, "http:");
}
