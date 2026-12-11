// The Day cost block's measure lines (docs/PRD.md path 50.5; G2, G7, G12): where the day's time and Claude dollars went,
// how long the Claude sessions ran, and what a Claude dollar bought. One quiet line each; a part that is null leaves its
// line out. Page loads, bytes, seconds per look and machine counters stay in the owner door's night.summary.

import type { MeasureJob, MeasureKindMinutes, MeasureYield } from "../../api/types/measures";
import { formatDuration } from "../../lib/format";
import { useMeasureLines } from "../../lib/useMeasureLines";
import MeasureLine from "../primitives/MeasureLine";

type Labels = Record<string, string>;

const word = (key: string, label: string, labels: Labels) => labels[key] ?? label.split("_").join(" ");
const dollars = (n: number) => `$${n.toFixed(2)}`;
const each = (n: number) => (n < 0.01 ? `$${n.toFixed(3)}` : dollars(n));
const minutes = (n: number) => formatDuration(n * 60);

function jobsLine(jobs: MeasureJob[], labels: Labels): string {
  const parts = jobs.map((j) => {
    const name = word(j.key, j.label, labels);
    const tail: string[] = [];
    if (j.minutes != null) tail.push(minutes(j.minutes));
    if (j.usd != null) tail.push(dollars(j.usd));
    return tail.length ? `${name} ${tail.join(", ")}` : name;
  });
  return `Where the day went: ${parts.join("; ")}.`;
}

function sessionsLine(total: number, kinds: MeasureKindMinutes[], wait: number | null, labels: Labels): string {
  const top = kinds[0];
  let s = `Claude sessions ran ${minutes(total)}`;
  if (top) s += `; busiest: ${word(top.kind, top.label, labels)} ${minutes(top.minutes)}`;
  s += ".";
  if (wait) s += ` Every session was busy for ${minutes(wait)} while work waited.`;
  return s;
}

function yieldLine(rows: MeasureYield[]): string {
  return `What a Claude dollar bought: ${rows.map((y) => `${y.unit} ${each(y.usd_per_unit)} each`).join("; ")}.`;
}

export default function CostMeasures({ labels }: { labels: Labels }) {
  const m = useMeasureLines("cost");
  if (!m) return null;
  const { jobs, sessions, yield: bought } = m;
  return (
    <>
      {jobs && jobs.length > 0 && <MeasureLine>{jobsLine(jobs, labels)}</MeasureLine>}
      {sessions && sessions.minutes > 0 && (
        <MeasureLine>{sessionsLine(sessions.minutes, sessions.by_kind, sessions.all_busy_wait_minutes, labels)}</MeasureLine>
      )}
      {bought && bought.length > 0 && <MeasureLine>{yieldLine(bought)}</MeasureLine>}
    </>
  );
}
