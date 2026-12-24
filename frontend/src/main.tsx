import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router";
import { ApiError } from "./api";
import App from "./App";
import { setPositionsUser } from "./audioOffline";
import { listenForPreloadErrors } from "./chunkReload";
import { ToastProvider } from "./components/Toast";
import { browserTabs, watchUser } from "./sessionUser";
import "./styles.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 20_000,
      retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 2,
    },
  },
});

// another account in this tab starts with an empty cache, and with its own places (audiobooks, offline reading)
watchUser(queryClient, setPositionsUser, browserTabs());

listenForPreloadErrors(); // 0.45: a chunk gone after a deploy reloads the tab once (chunkReload.ts)

// The app opens without a network once the service worker has cached it (HTTPS or localhost only).
if ("serviceWorker" in navigator && window.isSecureContext && import.meta.env.PROD) {
  navigator.serviceWorker.register("/sw.js").catch(() => undefined);
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <ToastProvider>
          <App />
        </ToastProvider>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
