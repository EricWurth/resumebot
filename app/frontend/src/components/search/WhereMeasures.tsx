// Where to look's measure lines (docs/PRD.md path 50.5; G3, G13): what learning sites came to and cost today, and what
// refusals and stops held back. Up to two quiet lines, each clause only when above zero and the line only when it has one.
// Host keys, refusals by path and kind and page loads stay in the owner door's night.summary; nothing names a site.

import type { WhereMeasures as Where } from "../../api/types/measures";
import { formatCount } from "../../lib/format";
import { useMeasureLines } from "../../lib/useMeasureLines";

const dollars = (n: number) => `$${n.toFixed(2)}`;

function learningLine(p: NonNullable<Where["site_learning"]>): string | null {
  const heads: string[] = [];
  if (p.learned > 0) heads.push(`${formatCount(p.learned)} learned`);
  if (p.given_up > 0) heads.push(`${formatCount(p.given_up)} given up`);
  if (p.waiting > 0) heads.push(`${formatCount(p.waiting)} waiting`);
  if (!heads.length) return null;
  let line = `Learning sites today: ${heads.join(", ")}`;
  if (p.usd_per_learned != null) line += `; ${dollars(p.usd_per_learned)} for each site it worked on`;
  if (p.days_to_readable != null) {
    const days = Math.max(1, Math.round(p.days_to_readable));
    line += `${p.usd_per_learned != null ? "," : ";"} about ${days} ${days === 1 ? "day" : "days"} from adding to readable`;
  }
  return `${line}.`;
}

function refusalsLine(p: NonNullable<Where["refusals"]>): string | null {
  const parts: string[] = [];
  if (p.newly_stopped > 0) parts.push(`${formatCount(p.newly_stopped)} ${p.newly_stopped === 1 ? "site" : "sites"} newly stopped`);
  if (p.waiting_behind_stop > 0) parts.push(`${formatCount(p.waiting_behind_stop)} ${p.waiting_behind_stop === 1 ? "read" : "reads"} waiting behind a stop`);
  if (p.robots_unread > 0) parts.push(`${formatCount(p.robots_unread)} ${p.robots_unread === 1 ? "board" : "boards"} left unread by robots.txt`);
  return parts.length ? `Held back by refusals: ${parts.join(", ")}.` : null;
}

export default function WhereMeasures() {
  const m = useMeasureLines("where");
  if (!m) return null;
  const learning = m.site_learning ? learningLine(m.site_learning) : null;
  const held = m.refusals ? refusalsLine(m.refusals) : null;
  if (!learning && !held) return null;
  return (
    <li className="fi-ss-line">
      <div>
        {learning && <p className="fi-ss-quiet fi-ss-measure">{learning}</p>}
        {held && <p className="fi-ss-quiet fi-ss-measure">{held}</p>}
      </div>
    </li>
  );
}
