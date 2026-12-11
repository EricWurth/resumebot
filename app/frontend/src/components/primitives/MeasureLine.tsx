import type { ReactNode } from "react";

/** One quiet line of a measure under a screen's own content (docs/PRD.md path 50.5), in the style of the Schedule tab's
 * lines. `note` gives it the one accent, for the thing worth a look. Leave the line out when its part is null. */
export default function MeasureLine({ children, note = false }: { children: ReactNode; note?: boolean }) {
  return <p className={note ? "fi-measure is-note" : "fi-measure"}>{children}</p>;
}
