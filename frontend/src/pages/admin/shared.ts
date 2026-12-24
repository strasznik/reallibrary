// Types shared by more than one Admin section (pages/admin/, 0.90).

/** A gap left by an update (Admin -> Updates; Tools shows their counts as badges). */
export interface UpdateTask {
  key: string;
  title: string;
  why: string;
  count: number;
  /** values the job found, waiting for review */
  proposals: number;
  job: string;
  dismissed: boolean;
  blocked: string | null;
  /** comics the AI could fill (also those ComicVine did not help with); only for tasks that offer the AI */
  ai_count?: number;
  /** nothing to fill in: its list waits on this page */
  review?: string | null;
}
