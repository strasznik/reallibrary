import { Component, type ReactNode } from "react";
import { isChunkError, reloadOnce } from "../chunkReload";
import { t } from "../i18n";

/** 0.45: around the lazily loaded pages. A page whose code cannot be loaded (usually: the app was updated since this
 * tab opened) reloads the tab once; otherwise, or for any other error while drawing the page, a card with "Reload"
 * instead of a blank page. A new address (``resetKey``) tries again. */
export default class ChunkErrorBoundary extends Component<{ resetKey?: string; children: ReactNode }, { error: unknown }> {
  state = { error: null as unknown };

  static getDerivedStateFromError(error: unknown) {
    return { error };
  }

  componentDidCatch(error: unknown) {
    if (isChunkError(error)) reloadOnce();
  }

  componentDidUpdate(prev: { resetKey?: string }) {
    if (prev.resetKey !== this.props.resetKey && this.state.error) this.setState({ error: null });
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="prepare-card chunk-error" role="alert">
        <div className="strong">{t("This page could not be loaded")}</div>
        <div className="muted small">{t("The app may have been updated since this tab was opened.")}</div>
        <button className="btn btn-primary" onClick={() => window.location.reload()}>
          {t("Reload")}
        </button>
      </div>
    );
  }
}
