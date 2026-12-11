// The limits block's measure lines (docs/PRD.md path 50.5; G16, G17): the day's backup and the silent work that fixed
// itself. One quiet line each; a part that is null leaves its line out. Seconds and per-attempt detail stay in the
// owner door's night.summary.

import type { LimitsMeasures } from "../../api/types/measures";
import { formatTime } from "../../lib/format";
import { useMeasureLines } from "../../lib/useMeasureLines";
import MeasureLine from "../primitives/MeasureLine";

type Backup = NonNullable<LimitsMeasures["backup"]>;
type Silent = NonNullable<LimitsMeasures["silent"]>;

const size = (mb: number) => (mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${Math.round(mb)} MB`);

function lastLine(b: Backup): string | null {
  const parts: string[] = [];
  if (b.last_at) {
    const at = new Date(b.last_at);
    if (!Number.isNaN(at.getTime())) parts.push(`Last backup ${formatTime(at).toLowerCase()}${b.size_mb != null ? `, ${size(b.size_mb)}` : ""}`);
  }
  if (b.free_gb != null) parts.push(`${Math.round(b.free_gb)} GB free`);
  return parts.length ? `${parts.join("; ")}.` : null;
}

function silentLine(s: Silent): string {
  return `Quietly fixed overnight: ${s.total} (${s.by_kind.map((k) => `${k.n} ${k.label}`).join(", ")}).`;
}

export default function AgentHealth() {
  const m = useMeasureLines("limits");
  if (!m) return null;
  const { backup, silent } = m;
  const last = backup ? lastLine(backup) : null;
  return (
    <>
      {last && <MeasureLine>{last}</MeasureLine>}
      {backup && backup.covered === false && !backup.failed_last && <MeasureLine>The day's backup has not been made yet.</MeasureLine>}
      {backup?.failed_last && <MeasureLine note>The last backup failed.</MeasureLine>}
      {silent && silent.total >= 1 && <MeasureLine>{silentLine(silent)}</MeasureLine>}
    </>
  );
}
