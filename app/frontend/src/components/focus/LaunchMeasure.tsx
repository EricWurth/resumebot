// Two quiet lines under Launch's status on Ready to Launch (docs/PRD.md path 50.5; G14, G15): the last Launch of the day
// (tabs from roles, cents a tab, roles closed at the check) and where the owner waited today (jobs he added, a check).
// Minutes and cents only; a clause only when it has a figure, a line only when it has a clause. Queue and work times stay
// in the owner door.

import type { LaunchMeasures } from "../../api/types/measures";
import { formatCount, formatDuration, formatTime } from "../../lib/format";
import { useMeasureLines } from "../../lib/useMeasureLines";

function lastLine(last: LaunchMeasures["last"]): string | null {
  if (!last) return null;
  const at = new Date(last.at);
  const when = Number.isNaN(at.getTime()) ? "" : ` ${formatTime(at)}`;
  const tabs = `${formatCount(last.tabs)} ${last.tabs === 1 ? "tab" : "tabs"}`;
  const parts = [`${tabs} from ${formatCount(last.roles)} ${last.roles === 1 ? "role" : "roles"}`];
  if (last.cents_per_tab != null) {
    const c = Math.round(last.cents_per_tab);
    parts.push(`${formatCount(c)} ${c === 1 ? "cent" : "cents"} a tab`);
  }
  let line = `Last Launch${when}: ${parts.join(", ")}`;
  const closed = last.closed_at_check.reduce((sum, c) => sum + c.n, 0);
  if (closed > 0) {
    const why = last.closed_at_check.map((c) => c.reason).join("; ");
    line += `; ${formatCount(closed)} ${closed === 1 ? "role" : "roles"} closed at the check (${why})`;
  }
  return `${line}.`;
}

function waitsLine(w: LaunchMeasures["waits"]): string | null {
  if (!w) return null;
  const clauses: string[] = [];
  const text = w.added_job_minutes_to_text;
  const score = w.added_job_minutes_to_score;
  if (w.n >= 1 && (text != null || score != null)) {
    const got = [
      text != null ? `${formatDuration(text * 60)} to get text` : null,
      score != null ? `${formatDuration(score * 60)} to be scored` : null,
    ].filter(Boolean);
    clauses.push(`Jobs you add took about ${got.join(" and ")} today`);
  }
  if (w.check_click_seconds != null && w.check_click_seconds >= 60) {
    clauses.push(`A check takes about ${formatDuration(w.check_click_seconds)}`);
  }
  return clauses.length ? `${clauses.join(". ")}.` : null;
}

export default function LaunchMeasure() {
  const m = useMeasureLines("launch");
  const lines = [m ? lastLine(m.last) : null, m ? waitsLine(m.waits) : null].filter((l): l is string => !!l);
  if (!lines.length) return null;
  return (
    <>
      {lines.map((line) => (
        <p key={line} className="fi-ss-quiet fi-ss-measure fi-launch-measure">
          {line}
        </p>
      ))}
    </>
  );
}
