import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { createContext, lazy, Suspense, useContext, useEffect, useState } from "react";
import { Navigate, Route, Routes, useLocation, useParams } from "react-router";
import { api, UNAUTHORIZED_EVENT, type AuthStatus, type User } from "./api";
import { t, useLang } from "./i18n";
import Maintenance from "./components/Maintenance";
import { AiProviderChooser } from "./components/AiProviderChooser";
import { chunk } from "./chunkReload";
import ChunkErrorBoundary from "./components/ChunkErrorBoundary";
import Layout from "./components/Layout";
import Splash, { askAgain } from "./components/Splash";
import AccountPage from "./pages/AccountPage";
import ComicPage from "./pages/ComicPage";
import HomePage from "./pages/HomePage";
import LibraryPage from "./pages/LibraryPage";
import LoginPage from "./pages/LoginPage";
import SeriesPage from "./pages/SeriesPage";
import TagsPage, { TagPage } from "./pages/TagsPage";
import OfflinePage from "./pages/OfflinePage";
import * as offline from "./offline";
import * as audioOffline from "./audioOffline";
import { answerWithin, serverGone } from "./patience";
import { setInstancePalette } from "./theme";

// 0.36: pages most visits never open are chunks of their own, loaded on first use (the main script was 849 KB).
// The reader is one too, fetched in the background right after start (preloadReader): a tab that loses the server
// still opens what was downloaded to the browser, and the service worker keeps it for offline starts.
const loadReadRoute = () => chunk(import("./pages/ReadRoute"));
const ReadRoute = lazy(loadReadRoute);
const AdminPage = lazy(() => chunk(import("./pages/AdminPage")));
const DumpPage = lazy(() => chunk(import("./pages/DumpPage")));
const DuplicatesPage = lazy(() => chunk(import("./pages/DuplicatesPage")));
const TrashPage = lazy(() => chunk(import("./pages/TrashPage")));
const NotesPage = lazy(() => chunk(import("./pages/NotesPage"))); // 0.90: the user's own notes
const AuthorPage = lazy(() => chunk(import("./pages/AuthorPage")));
const ArcsPage = lazy(() => chunk(import("./pages/ArcsPage")));
const ArcPage = lazy(() => chunk(import("./pages/ArcsPage")).then((m) => ({ default: m.ArcPage })));
const ReadingOrderPage = lazy(() => chunk(import("./pages/ReadingOrderPage")));
const PlansPage = lazy(() => chunk(import("./pages/PlansPage")));
const PlanView = lazy(() => chunk(import("./pages/PlansPage")).then((m) => ({ default: m.PlanView })));
const NewScopedPlan = lazy(() => chunk(import("./pages/PlansPage")).then((m) => ({ default: m.NewScopedPlan })));
const ReadingPage = lazy(() => chunk(import("./pages/ReadingPage")));
const ListsPage = lazy(() => chunk(import("./pages/ListsPage"))); // the read-later queue and favourites
const BookSearchPage = lazy(() => chunk(import("./pages/BookSearchPage")));
const UniversePage = lazy(() => chunk(import("./pages/UniversePage"))); // 0.79: a universe of books
const loadAudiobookPage = () => chunk(import("./pages/AudiobookPage"));
const AudiobookPage = lazy(loadAudiobookPage);
const VideoPage = lazy(() => chunk(import("./pages/VideoPage"))); // training videos
const PodcastPage = lazy(() => chunk(import("./pages/PodcastPage"))); // podcasts (an optional library kind)
const ArticlePage = lazy(() => chunk(import("./pages/ArticlePage"))); // a saved article (an optional library kind)
const SaveArticle = lazy(() => chunk(import("./pages/SaveArticle"))); // the bookmarklet's window
const WatchLaterPage = lazy(() => chunk(import("./pages/WatchLaterPage"))); // an EXPERIMENTAL Watch later video
const SetupWizard = lazy(() => chunk(import("./pages/SetupWizard"))); // the first-run setup
const UniversePlans = lazy(() => chunk(import("./pages/PlansPage")).then((m) => ({ default: m.UniversePlans })));

/** Sends what was saved offline (comic progress, audiobook positions); one run at a time, a call during a run is
 *  dropped (the run in progress sends the same queue). Nothing queued: no request. */
let flushing: Promise<unknown> | null = null;
export function flushOfflineQueues(): void {
  if (flushing) return;
  flushing = Promise.allSettled([offline.flushProgress(), audioOffline.flushPositions()]).finally(() => {
    flushing = null;
  });
}

async function downloaded() {
  const [comics, audiobooks] = await Promise.all([
    offline.list().catch(() => []),
    audioOffline.list().catch(() => []),
  ]);
  return { comics, audiobooks };
}

/** Who is signed in. As the app starts with something downloaded to this browser, it waits only a moment for a server
 *  that does not answer (patience.ts) and shows what is downloaded; an answer that comes later is taken all the same. */
async function loadStatus(qc: QueryClient): Promise<AuthStatus> {
  const asked = api.get<AuthStatus>("/auth/status");
  if (qc.getQueryData(["auth"])) return asked;
  asked.catch(() => undefined); // looked at below
  const { comics, audiobooks } = await downloaded();
  if (!comics.length && !audiobooks.length) return asked;
  return answerWithin(asked, (late) => qc.setQueryData(["auth"], late));
}

export function preloadReader(): void {
  void loadReadRoute().catch(() => undefined); // no server: the reader is whatever this tab already has
}

/** the EPUB reader and the audiobook page are chunks of their own whose names change with every release; the
 *  service worker keeps a chunk only once it was fetched. With an EPUB or an audiobook stored on this device they are
 *  fetched at idle time too, so the stored copy still opens after a release without a network. */
export async function preloadOfflineChunks(): Promise<void> {
  const { comics, audiobooks } = await downloaded();
  const loads: Promise<unknown>[] = [];
  if (comics.some((c) => offline.isEpubBook(c.detail))) loads.push(import("./pages/BookReader"));
  if (audiobooks.length) loads.push(loadAudiobookPage());
  await Promise.allSettled(loads); // no server: whatever this tab already has
}

/** Pieces of downloads cut off by closing the tab are in no list, so nobody could remove them. */
function dropCutOffDownloads(): void {
  void offline.dropCutOff().catch(() => undefined);
  void audioOffline.dropCutOff().catch(() => undefined);
}

/** Shown while a page's chunk loads (a moment, once per release). */
export function PageLoading() {
  return <div className="page-loading" aria-busy="true" />;
}

const UserContext = createContext<User | null>(null);
export const useUser = () => useContext(UserContext)!;

export default function App() {
  const qc = useQueryClient();
  const location = useLocation();
  const [lang] = useLang(); // re-render everything when the language changes
  const { data: status, isLoading, error, errorUpdateCount, dataUpdatedAt: statusAt } = useQuery({
    queryKey: ["auth"],
    queryFn: () => loadStatus(qc),
    staleTime: 60_000,
    refetchInterval: (q) => (q.state.data?.maintenance ? 5000 : askAgain(q)),
    networkMode: "always",
    retry: (count, err) => !(err instanceof TypeError) && count < 2, // no server: go offline at once
  });

  // 0.36: the reader's chunk, once the app is up (idle time), so it is there before the network may be gone
  useEffect(() => {
    const idle = window.requestIdleCallback ?? ((cb: () => void) => window.setTimeout(cb, 2000));
    idle(() => {
      preloadReader();
      void preloadOfflineChunks();
      dropCutOffDownloads();
    });
  }, []);

  // reading progress (and audiobook positions) saved while offline go to the server as soon as it is
  // reachable: when the browser comes back online, and whenever the status call succeeds for a signed-in user
  // (the start, "Try again" after the server was gone - the browser never went offline then -, a refetch on focus).
  // Audiobook positions are per user: the queue of the signed-in user is the one that is sent (sessionUser.ts names
  // the user before any flush)
  useEffect(() => {
    window.addEventListener("online", flushOfflineQueues);
    return () => window.removeEventListener("online", flushOfflineQueues);
  }, []);
  const signedIn = !!status?.user;
  useEffect(() => {
    if (signedIn && statusAt) flushOfflineQueues();
  }, [signedIn, statusAt]);

  useEffect(() => {
    // the instance's colours (own choice wins). Not while the setup wizard runs: the server
    // still says "paper" then, and the wizard previews the user's answer itself (theme.setPreviewPalette)
    if (status && !status.setup_pending) setInstancePalette(status.default_palette);
  }, [status]);

  useEffect(() => {
    if (status?.cover_scale) document.documentElement.style.setProperty("--cover-scale", String(status.cover_scale / 100));
  }, [status?.cover_scale]);

  useEffect(() => {
    const onUnauthorized = () => qc.invalidateQueries({ queryKey: ["auth"] });
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
  }, [qc]);

  // no connection to the server: what was downloaded to this browser is still readable. While the server is asked
  // again that stays on the screen, and an item opened from there stays open when the server answers.
  const [alone, setAlone] = useState(false);
  const itemOpen = /^\/(read|audiobook)\//.test(location.pathname);
  const withoutServer = status ? alone && itemOpen : serverGone(error) || (alone && isLoading);
  if (withoutServer !== alone) setAlone(withoutServer);
  if (withoutServer) {
    return (
      <Routes>
        <Route path="/read/:id" element={<ChunkErrorBoundary resetKey={location.pathname}><Suspense fallback={<PageLoading />}><ReadRoute /></Suspense></ChunkErrorBoundary>} />
        <Route path="/audiobook/:id" element={<OfflineAudiobook connected={!!status} />} />
        <Route
          path="*"
          element={
            <div className="offline-shell">
              <div className="offline-banner">
                {t("No connection to the server — showing what is downloaded to this browser.")}{" "}
                <button className="btn btn-small" onClick={() => qc.invalidateQueries({ queryKey: ["auth"] })}>
                  {t("Try again")}
                </button>
              </div>
              <OfflinePage />
            </div>
          }
        />
      </Routes>
    );
  }
  if (isLoading || !status) return <Splash failing={errorUpdateCount > 0} again={() => qc.invalidateQueries({ queryKey: ["auth"] })} />;

  if (status.setup_pending) {
    // a fresh install: the setup wizard instead of the sign-in page and the app, on every address
    return (
      <ChunkErrorBoundary resetKey="setup">
        <Suspense fallback={<PageLoading />}>
          <SetupWizard />
        </Suspense>
      </ChunkErrorBoundary>
    );
  }

  if (location.pathname === "/save-article") {
    // the bookmarklet's window: outside the layout, its own sign-in (the same element signed in or out, so the page
    // it received stays while the user signs in)
    return (
      <ChunkErrorBoundary resetKey="save-article">
        <Suspense fallback={<PageLoading />}>
          <SaveArticle signedIn={!!status.user} />
        </Suspense>
      </ChunkErrorBoundary>
    );
  }

  if (!status.user) {
    if (location.pathname !== "/login") return <Navigate to="/login" replace state={{ from: location.pathname }} />;
    return <LoginPage key={lang} status={status} />;
  }

  const user = status.user;
  if (status.maintenance) return (
    <main className="settings" style={{ maxWidth: 640, margin: "10vh auto", padding: 18 }}>
      <h1>RealLibrary</h1>
      {user.is_admin ? <Maintenance active /> : <p role="status">{t("Maintenance in progress")}</p>}
      <button className="btn" onClick={async () => { await api.post("/auth/logout"); window.location.reload(); }}>
        {t("Sign out")}
      </button>
    </main>
  );
  return (
    // the key: another account signed in in this tab gets pages of its own, none keeps what the last one had open
    <UserContext.Provider key={user.id} value={user}>
      <AiProviderChooser>
        <Routes key={lang}>
          <Route path="/login" element={<Navigate to="/" replace />} />
          <Route path="/read/:id" element={<ChunkErrorBoundary resetKey={location.pathname}><Suspense fallback={<PageLoading />}><ReadRoute /></Suspense></ChunkErrorBoundary>} />
          <Route element={<Layout />}>
            <Route index element={<HomePage />} />
            <Route path="/library/:id" element={<LibraryPage />} />
            <Route path="/series/:id" element={<SeriesRoute />} />
            <Route path="/comic/:id" element={<ComicPage />} />
            <Route path="/author" element={<AuthorPage />} />
            <Route path="/account" element={<AccountPage />} />
            <Route path="/tags" element={<TagsPage />} />
            <Route path="/tags/:name" element={<TagPage />} />
            <Route path="/arcs" element={<ArcsPage />} />
            <Route path="/arcs/:id" element={<ArcPage />} />
            <Route path="/plans" element={<PlansPage />} />
            <Route path="/plans/universe" element={<UniversePlans />} />
            <Route path="/plans/new" element={<NewScopedPlan />} />
            <Route path="/plans/order" element={<ReadingOrderPage />} />
            <Route path="/plans/:id" element={<PlanView />} />
            <Route path="/offline" element={<OfflinePage />} />
            <Route path="/audiobook/:id" element={<Suspense fallback={<PageLoading />}><AudiobookPage /></Suspense>} />
            <Route path="/video/:id" element={<Suspense fallback={<PageLoading />}><VideoPage /></Suspense>} />
            <Route path="/podcast/:id" element={<Suspense fallback={<PageLoading />}><PodcastPage /></Suspense>} />
            <Route path="/article/:id" element={<Suspense fallback={<PageLoading />}><ArticlePageRoute /></Suspense>} />
            <Route path="/watch-later/:id" element={<Suspense fallback={<PageLoading />}><WatchLaterRoute /></Suspense>} />
            <Route path="/reading" element={<ReadingPage />} />
            <Route path="/lists" element={<ListsPage />} />
            <Route path="/search-books" element={<BookSearchPage />} />
            <Route path="/universe/:name" element={<UniversePage />} />
            {user.is_admin && (
              <>
                <Route path="/dump" element={<DumpPage />} />
                <Route path="/duplicates" element={<DuplicatesPage />} />
                <Route path="/trash" element={<TrashPage />} />
                <Route path="/notes" element={<NotesPage />} />
                <Route path="/admin/*" element={<AdminPage />} />
              </>
            )}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Route>
        </Routes>
      </AiProviderChooser>
    </UserContext.Provider>
  );
}

/** one page per Watch later video (a new id starts with its own player) */
function WatchLaterRoute() {
  const { id } = useParams();
  return <WatchLaterPage key={id} />;
}

/** one page per article (a new id starts with its own state: the scroll progress follows the article) */
function ArticlePageRoute() {
  const { id } = useParams();
  return <ArticlePage key={id} />;
}

/** one page per series. The route keeps its element when only :id changes, so without a key the language
 *  filter and the bulk selection of the previous series stayed (the covers/table choice is kept in localStorage). */
function SeriesRoute() {
  const { id } = useParams();
  return <SeriesPage key={id} />;
}

/** an audiobook stored on this device, played without the server (the offline shell has no user yet). */
function OfflineAudiobook({ connected }: { connected: boolean }) {
  const location = useLocation();
  const qc = useQueryClient();
  return (
    <div className="offline-shell">
      {!connected && (
        <div className="offline-banner">
          {t("No connection to the server — showing what is downloaded to this browser.")}{" "}
          <button className="btn btn-small" onClick={() => qc.invalidateQueries({ queryKey: ["auth"] })}>
            {t("Try again")}
          </button>
        </div>
      )}
      <UserContext.Provider value={{ id: 0, username: "", is_admin: false }}>
        <ChunkErrorBoundary resetKey={location.pathname}>
          <Suspense fallback={<PageLoading />}>
            <AudiobookPage />
          </Suspense>
        </ChunkErrorBoundary>
      </UserContext.Provider>
    </div>
  );
}
