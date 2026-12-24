// The Admin panel's sections as a grouped side menu (a select on a phone): the settings, one page per topic, and the
// work (tools, jobs, diagnostics). Sections that were pages of their own (Search links, Backups, HTTPS, Naming, ...) are
// parts of these; the old addresses redirect.
// 0.74: Tools holds every one-off action (TOOL_GROUPS); the old anchors of the
// actions lead there (MOVED_ANCHORS, movedTo). Pure data, so scripts/test-admin-menu.mjs checks that every section is
// in exactly one group and every action in exactly one tool group.

export interface AdminItem {
  /** the route under /admin ("" = /admin itself) */
  path: string;
  label: string;
}

export interface AdminGroup {
  label: string;
  items: AdminItem[];
}

export const ADMIN_GROUPS: AdminGroup[] = [
  {
    label: "Settings",
    items: [
      { path: "", label: "Overview" }, // what works now, what is where, the way to the technical settings
      { path: "libraries", label: "Libraries" }, // + Naming (#naming), articles and YouTube (#saving)
      { path: "files", label: "Files and disks" },
      { path: "metadata", label: "Metadata and AI" },
      { path: "look", label: "Look and reading" }, // + Search links (#search)
      { path: "system", label: "System" }, // backups, HTTPS, e-mail, new versions
      { path: "users", label: "Users" }, // + Change password (#password)
    ],
  },
  {
    label: "Work",
    items: [
      { path: "tools", label: "Tools" }, // 0.74: every one-off action (+ CBR -> CBZ, #convert)
      { path: "jobs", label: "Jobs" }, // the job history
      { path: "diagnostics", label: "Diagnostics" }, // + Statistics on top (#stats); read only since 0.74
      { path: "updates", label: "Gaps after updates" }, // + Version history (#history)
    ],
  },
];

/** Pages without a menu entry: reached from the Overview and the settings search. */
export const HIDDEN_SECTIONS = ["technical"];

/** Sections that became a part of another one; their old addresses lead there (client-side). An address that already
 *  names a place on the page (its own "#anchor") keeps it. */
export const ADMIN_REDIRECTS: Record<string, { path: string; hash: string }> = {
  naming: { path: "libraries", hash: "#naming" },
  convert: { path: "tools", hash: "#convert" }, // 0.74: was jobs#convert
  history: { path: "updates", hash: "#history" },
  password: { path: "users", hash: "#password" },
  search: { path: "look", hash: "#search" },
  backups: { path: "system", hash: "#backups" },
  https: { path: "system", hash: "#https" },
};

export const adminHref = (path: string) => `/admin${path ? `/${path}` : ""}`;

/** The section a location shows: "/admin/jobs" -> "jobs", "/admin" -> "" (null: no such page). */
export function currentSection(pathname: string): string | null {
  const rest = pathname.replace(/^\/admin\/?/, "").split("/")[0] ?? "";
  return HIDDEN_SECTIONS.includes(rest) || ADMIN_GROUPS.some((g) => g.items.some((i) => i.path === rest)) ? rest : null;
}

/** 0.74: one button of Tools: a job started with POST /jobs {type} (label and hint are English UI strings) */
export interface ToolJob {
  type: string;
  label: string;
  hint: string;
}

/** 0.74: a group of Tools, in the order of real use; ``panels`` names the panels shown under the buttons (their
 *  element ids, also the anchors that lead to them). */
export interface ToolGroup {
  id: string;
  label: string;
  jobs: ToolJob[];
  panels: string[];
}

export const TOOL_GROUPS: ToolGroup[] = [
  {
    id: "tools-dump",
    label: "Dump and metadata",
    jobs: [
      // 0.48: a full Dump re-analysis after rule changes (the API always allowed it)
      { type: "dump_analyze", label: "Dump proposals", hint: "Re-proposes every Dump file with the current rules (can take a while on a large Dump). Your own edits in the Dump are kept." },
      // proposals made before a rule changed (magazines, book names); the user's choices stay
      { type: "dump_repropose", label: "Refresh Dump proposals", hint: "Proposes again only the Dump files whose library, series and title you did not change, so newer rules (magazines, book names) apply to them. Shows how many changed." },
      { type: "metadata", label: "Fetch metadata", hint: "Matches comics still waiting for metadata (and earlier failures) on ComicVine now, also with “AI first”. Needs “Use ComicVine automatically”." },
      { type: "collected", label: "Detect TPB contents", hint: "OCR of the indicia page in collected editions." },
      { type: "write_comicinfo", label: "Write ComicInfo.xml", hint: "Embeds metadata into every CBZ file (rewrites archives — takes a while on HDDs)." },
    ],
    panels: ["convert"],
  },
  {
    id: "tools-tidy",
    label: "Tidying up",
    jobs: [
      { type: "duplicates", label: "Find duplicates", hint: "Compares file hashes, issue numbers and covers." },
      { type: "tag_suggestions", label: "Find tag suggestions", hint: "Looks for known tag names in series names and titles (database only). Nothing is tagged until you accept it on the Tags page." },
    ],
    panels: ["corrections", "tag-cleanup", "tidy-folders", "series-names", "series-runs", "series-fixes", "mixed-runs", "authors-to-merge", "book-authors", "book-names", "publisher-names"],
  },
  {
    id: "tools-fill",
    label: "Filling in",
    jobs: [],
    panels: ["fill-links", "series-descriptions"],
  },
  {
    id: "tools-repair",
    label: "Repairs",
    jobs: [
      { type: "scan", label: "Scan for changes", hint: "Walks all library folders (only file dates and sizes)." },
      { type: "detect_language", label: "Detect languages", hint: "OCR of two pages for comics whose language is still unknown." },
    ],
    panels: ["missing", "cleanup", "db-cleanup", "books-outside", "languages"],
  },
];

/** 0.74: anchors of actions that moved to Tools, per section they were in: "/admin/jobs#convert" -> "/admin/tools#convert" */
export const MOVED_ANCHORS: Record<string, string[]> = {
  jobs: ["convert", "series-descriptions"],
  diagnostics: ["missing", "cleanup", "db-cleanup", "books-outside", "languages"],
  libraries: ["tidy-folders", "series-names", "mixed-runs", "authors-to-merge"],
  updates: ["tag-cleanup"],
};

/** Where an address of a moved action leads now (null: it did not move). */
export function movedTo(pathname: string, hash: string): { path: string; hash: string } | null {
  const section = currentSection(pathname);
  const id = decodeURIComponent(hash.replace(/^#/, ""));
  if (section === null || !id || !(MOVED_ANCHORS[section] ?? []).includes(id)) return null;
  return { path: "tools", hash: `#${id}` };
}
