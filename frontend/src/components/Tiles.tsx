import { memo } from "react";
import type { ComicSummary, SeriesSummary } from "../api";
import { ComicCard, SeriesCard, TitleCard } from "./Cards";

/** The cards of the library page's long lists. A card is drawn again only when something of its own changed: ticking one
 *  or loading more must not cost all of them. */
interface TileProps {
  /** selection mode, and whether this one is ticked */
  selecting: boolean;
  picked: boolean;
  onToggle: (id: number) => void;
  /** a long press starts the selection with it */
  onHold?: (id: number) => void;
  /** only so that another language draws the cards again */
  lang: string;
}

export const SeriesTile = memo(function SeriesTile({ series, noWriters, selecting, picked, onToggle, onHold }: TileProps & { series: SeriesSummary; noWriters?: boolean }) {
  return (
    <SeriesCard
      series={series}
      noWriters={noWriters}
      select={selecting ? { selected: picked, onToggle: () => onToggle(series.id) } : undefined}
      onLongPress={onHold && (() => onHold(series.id))}
    />
  );
});

export const ComicTile = memo(function ComicTile({ comic, selecting, picked, onToggle, onHold }: TileProps & { comic: ComicSummary }) {
  return (
    <ComicCard
      comic={comic}
      select={selecting ? { selected: picked, onToggle: () => onToggle(comic.id) } : undefined}
      onLongPress={onHold && (() => onHold(comic.id))}
    />
  );
});

export const TitleTile = memo(TitleCard as (props: Parameters<typeof TitleCard>[0] & { lang: string }) => ReturnType<typeof TitleCard>);
