import { api } from "../api/client";
import type { MeasureScreens } from "../api/types/measures";
import { useRefreshKey } from "./appContext";
import { useResource } from "./useResource";

/** The measure lines of one screen (docs/PRD.md path 50.5): the day's numbers, read when the screen opens and again on a
 * refresh. `null` until they land and when the read fails: a measure never shows an error, its line is just left out. */
export function useMeasureLines<K extends keyof MeasureScreens>(screen: K): MeasureScreens[K] | null {
  const refreshKey = useRefreshKey();
  return useResource(() => api.measureLines(screen), [screen, refreshKey]).data;
}
