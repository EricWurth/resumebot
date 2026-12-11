// One quiet line under a Pipeline stage's heading (docs/PRD.md path 50.5; G10): the roles the age gate closed today before
// they were read (First Impression's alone) and the roles that have waited over the funnel's stalled days. Each clause only
// when above zero, the line only when it has one. The rail's counts, the lists and the cards are untouched.

import { formatCount } from "../../lib/format";
import { useMeasureLines } from "../../lib/useMeasureLines";

export default function StageMeasure({ stage }: { stage: string }) {
  const m = useMeasureLines("pipeline");
  const note = m?.notes?.[stage];
  if (!note) return null;
  const parts: string[] = [];
  if (note.aged_out && note.aged_out > 0) {
    const n = note.aged_out;
    parts.push(`${formatCount(n)} ${n === 1 ? "role aged out today before it was" : "roles aged out today before they were"} read`);
  }
  if (note.waited_over_days && note.waited_over_days > 0) {
    const n = note.waited_over_days;
    parts.push(`${formatCount(n)} ${n === 1 ? "role has" : "roles have"} waited over ${note.days} days`);
  }
  if (!parts.length) return null;
  return <p className="fi-ss-quiet fi-ss-measure fi-stage-measure">{parts.join("; ")}.</p>;
}
