import { useEffect, useMemo, useState } from "react";
import { PlaceKeeper, type KeeperOptions } from "./placeKeeper";

export interface OpenPlace<P extends { completed?: boolean }> {
  keeper: PlaceKeeper<P>;
  /** another device's newer place, while the user has not said where to go on (components/ElsewhereNote.tsx) */
  elsewhere: P | null;
}

/** The place in one open item (`item`: what names it; another name is another keeper), told when the page hides or
 *  goes. The options are read once per item. The rules: placeKeeper.ts. */
export function usePlace<P extends { completed?: boolean }>(item: string, options: Omit<KeeperOptions<P>, "onElsewhere">): OpenPlace<P> {
  const [found, setFound] = useState<{ item: string; place: P } | null>(null);
  const keeper = useMemo(
    () => new PlaceKeeper<P>({ ...options, onElsewhere: (place) => setFound(place && { item, place }) }),
    [item], // eslint-disable-line react-hooks/exhaustive-deps
  );
  useEffect(() => {
    const hide = () => document.visibilityState === "hidden" && keeper.leave();
    const gone = () => keeper.leave();
    document.addEventListener("visibilitychange", hide);
    window.addEventListener("pagehide", gone);
    return () => {
      document.removeEventListener("visibilitychange", hide);
      window.removeEventListener("pagehide", gone);
      keeper.leave();
    };
  }, [keeper]);
  return { keeper, elsewhere: found?.item === item ? found.place : null };
}
