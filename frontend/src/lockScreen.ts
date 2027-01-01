/** What the lock screen and the headset keys show and do (the browser's Media Session). */

export type LockScreenActions = Partial<Record<MediaSessionAction, () => void>>;

/** One player's side of it. `update` may be called at every render: the title and the picture are handed over only when
 *  they changed (the system reads the picture anew each time), and each key is registered once and does what the newest
 *  call says. */
export class LockScreen {
  private shown = "";
  private actions: LockScreenActions = {};
  private registered = new Set<string>();

  update(info: MediaMetadataInit, actions: LockScreenActions): void {
    this.actions = actions;
    const session = typeof navigator === "undefined" ? undefined : navigator.mediaSession;
    if (!session) return;
    try {
      const said = JSON.stringify(info);
      if (said !== this.shown) {
        session.metadata = new MediaMetadata(info);
        this.shown = said;
      }
      for (const name of Object.keys(actions) as MediaSessionAction[]) {
        if (this.registered.has(name)) continue;
        this.registered.add(name);
        session.setActionHandler(name, () => this.actions[name]?.());
      }
    } catch {
      /* an older browser without some actions */
    }
  }
}
