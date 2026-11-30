// the notices admins see above every page (components/Layout.tsx) can be hidden per account until they say
// something new; the server decides what "new" is (backend services/notices.py) and lists the hidden ones in
// /auth/status
export type NoticeId = "reader_cache" | "thumbs" | "updates" | "ai_problem" | "new_version";

interface WithHidden {
  notices_hidden?: string[];
}

/** hidden by this account and nothing new since */
export function noticeHidden(status: WithHidden | null | undefined, id: NoticeId): boolean {
  return !!status?.notices_hidden?.includes(id);
}

/** the status with this notice hidden (shown at once, before the server answers); the same object when it is */
export function withNoticeHidden<T extends WithHidden>(status: T, id: NoticeId): T {
  if (noticeHidden(status, id)) return status;
  return { ...status, notices_hidden: [...(status.notices_hidden ?? []), id] };
}

/** the status with the server's list of hidden notices */
export function withHiddenList<T extends WithHidden>(status: T, hidden: string[]): T {
  return { ...status, notices_hidden: hidden };
}
