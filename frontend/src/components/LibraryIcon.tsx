import { BookImage, BookText, Clapperboard, Headphones, Inbox, MonitorPlay, Newspaper, Palette, Podcast, ScrollText } from "lucide-react";
import type { LibraryKind } from "../api";

/** A torii gate in the lucide style: the manga library's icon. */
function Torii({ size = 18 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M3 5c3 1 15 1 18 0" />
      <path d="M5 9h14" />
      <path d="M7 5.5V21" />
      <path d="M17 5.5V21" />
      <path d="M12 5.5V9" />
    </svg>
  );
}

/** One icon per library kind, so the sidebar tells comics, manga, books and artbooks apart at a glance. */
export default function LibraryIcon({ kind, size = 18 }: { kind: LibraryKind | string; size?: number }) {
  if (kind === "manga") return <Torii size={size} />;
  if (kind === "book") return <BookText size={size} />;
  if (kind === "artbook") return <Palette size={size} />;
  if (kind === "audiobook") return <Headphones size={size} />;
  if (kind === "video") return <Clapperboard size={size} />;
  if (kind === "magazine") return <Newspaper size={size} />;
  if (kind === "podcast") return <Podcast size={size} />;
  if (kind === "article") return <ScrollText size={size} />; // saved web pages (Newspaper is the magazines')
  if (kind === "watch_later") return <MonitorPlay size={size} />; // EXPERIMENTAL saved YouTube videos
  if (kind === "dump") return <Inbox size={size} />;
  return <BookImage size={size} />;
}
