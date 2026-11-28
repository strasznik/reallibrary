# Roadmap and feature ideas

Ideas collected from comparable self-hosted apps (Komga, Kavita, Codex, Stump, Mylar3, Kapowarr, YACReader,
Calibre-Web, Suwayomi/Mihon, Panels, Chunky, Omnibus) in October 2026. Nothing here is committed. Value is
estimated for a single household on a NAS with HDDs, effort is S/M/L.

Already in 0.01: Dump upload from the browser, EN/PL UI, reading progress kept when files are moved or renamed
(hash re-attach).

## Top candidates

| # | Feature | Seen in | Value | Effort |
|---|---------|---------|-------|--------|
| 1 | OPDS 1.2 feed with page streaming (PSE) + per-device API keys, so Panels, KOReader and others can read the library | Komga, Codex, Stump, Kavita | high | M |
| 2 | Metadata editor that can also write ComicInfo.xml into CBZ (opt-in; sidecar stays default, since repacking big archives is heavy on HDDs) | Komga, Codex, Omnibus | high | M |
| 3 | Reader polish: split wide pages, "double page without cover" offset, per-series reader settings, brightness/contrast, bookmarks | Kavita, Omnibus, YACReader | medium/high | S |
| 4 | Replace a file with a better version while keeping progress; trash that recognises files by hash | Komga | medium | S/M |
| 5 | Reading lists and collections, `.cbl` import, lists generated from ComicVine story arcs | Komga, Kavita, YACReader, Omnibus | high | M |
| 6 | Coverage map: missing issues plus issues "covered" by owned TPBs/omnibuses (uses the OCR'd collected-issue lists) | Omnibus | medium/high | M |
| 7 | Admin diagnostics: log viewer, scheduled tasks page, health panel (disk space, backup age, API limits, broken archives) | Kavita, Omnibus | medium | S/M |
| 8 | Translations via Weblate | Kavita, Stump, Calibre-Web | high (OSS) | M |

## Other ideas

- **Reading:** offline reading on the tablet (PWA cache of a comic), automatic margin cropping, panel-by-panel
  view, image upscaling (low value or large effort).
- **Organization:** field search syntax (`writer:`, `arc:`, ranges), saved filters as home-page shelves,
  favourites / want-to-read, series relationships (sequel, spin-off), custom series and publisher covers,
  `series.json` (Mylar format) read/write, CBR→CBZ conversion, removal of repeated scanner/ad pages.
- **Integrations:** KOReader progress sync, Komga-compatible API (Paperback, Mihon "enhanced tracker"),
  AniList/MAL scrobbling, notifications (Apprise, Discord, Telegram, e-mail).
- **Multi-user:** per-user library access, age ratings and restrictions (useful with kids at home), reading
  statistics, ratings and reviews, OIDC / Remote-User header / 2FA.
- **Automation:** auto-accept Dump proposals above a confidence threshold, pull lists and release calendars.
  Pull lists and calendars are US-market data and of little use for translated editions; no open metadata
  source for such editions is known yet.
- **Admin:** UMASK.


## Technical debt

- Database migrations (Alembic) before the first schema change on existing tables.
- Frontend tests (Playwright smoke test of login, library, reader).
- CI: lint, tests, image build and a published image.
