// What a mission did, in up to three quiet lines under its grid on the Schedule tab (docs/PRD.md 25.14): its last run, the
// page browser's use today and the hours it was due but did not run, with the reason. Only what the owner can act on:
// page loads, busy and waiting time and seconds a look stay in the owner door's night.summary. A line with nothing to
// say is left out, and the reasons are shown as the server wrote them.

import type { Mission } from "../../api/types/agents";
import { dateTimeInWords } from "../../lib/dates";
import { formatCount, formatDollarsCents, formatDuration, formatTime } from "../../lib/format";

const SKIPS_SHOWN = 3;

function lastRunLine(m: Mission): string | null {
  const run = m.last_run;
  if (!run || run.outcome === "running" || run.outcome === "skipped") return null;
  const when = dateTimeInWords(run.started_at);
  if (run.outcome === "failed") return run.summary ? `Last run ${when} failed: ${run.summary}` : `Last run ${when} failed.`;
  const c = run.counts;
  if (c?.idle) return `Last run ${when}: nothing to do.`;
  const parts: string[] = [];
  if (c?.seconds) parts.push(`ran ${formatDuration(c.seconds)}`);
  if (c?.items) parts.push(`${formatCount(c.items)} ${c.items === 1 ? "item" : "items"}`);
  if (c?.usd) parts.push(formatDollarsCents(c.usd));
  return parts.length ? `Last run ${when}: ${parts.join(", ")}.` : `Last run ${when}.`;
}

function browserLine(m: Mission): string | null {
  const b = m.today?.page_browser;
  if (!b || b.looks + b.found + b.would_not_load + b.let_go <= 0) return null;
  const parts: string[] = [];
  if (b.found) parts.push(`${formatCount(b.found)} found`);
  if (b.would_not_load) parts.push(`${formatCount(b.would_not_load)} would not load`);
  if (b.let_go) parts.push(`${formatCount(b.let_go)} let go`);
  const looks = b.looks ? `${formatCount(b.looks)} ${b.looks === 1 ? "look" : "looks"}` : "";
  if (!looks) return `Page browser today: ${parts.join(", ")}.`;
  return `Page browser today: ${looks}${parts.length ? ` (${parts.join(", ")})` : ""}.`;
}

function backlogLine(m: Mission): string | null {
  const clauses = (m.today?.backlog?.kinds ?? [])
    .filter((k) => k.waiting >= 1)
    .map((k) => {
      let text = `${formatCount(k.waiting)} ${k.label}`;
      if (k.oldest_hours != null) text += ` (oldest ${formatCount(Math.round(k.oldest_hours))} h)`;
      if (k.per_hour != null) text += `, about ${formatCount(k.per_hour)} an hour`;
      if (k.nights_to_clear != null) {
        const n = Math.max(1, Math.round(k.nights_to_clear));
        text += `, about ${formatCount(n)} ${n === 1 ? "night" : "nights"} to clear`;
      }
      return text;
    });
  return clauses.length ? `Waiting: ${clauses.join("; ")}` : null;
}

export default function ScheduleMeasures({ mission, paused = false }: { mission: Mission | undefined; paused?: boolean }) {
  if (!mission) return null;
  const last = lastRunLine(mission);
  const browser = browserLine(mission);
  const backlog = backlogLine(mission);
  const skips = mission.state === "on" && !paused ? (mission.today?.skips ?? []).slice(0, SKIPS_SHOWN) : [];
  return (
    <>
      {last && <p className="fi-ss-quiet fi-ss-measure">{last}</p>}
      {browser && <p className="fi-ss-quiet fi-ss-measure">{browser}</p>}
      {backlog && <p className="fi-ss-quiet fi-ss-measure">{backlog}</p>}
      {skips.map((s) => (
        <p key={s.at} className="fi-ss-quiet fi-ss-measure is-skip">
          Did not run at {formatTime(new Date(s.at))}: {s.why}
        </p>
      ))}
    </>
  );
}
