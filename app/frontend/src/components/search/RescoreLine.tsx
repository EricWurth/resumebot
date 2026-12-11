// The profile History sheet's measure line (docs/PRD.md path 50.5; G11): what the newest re-score did after a profile
// edit, a release or an ask. One quiet line; left out when there is no pass or it checked no role. The re-read when the
// part's version moves is the sheet's: it mounts this line with the version as its key.

import { formatCount } from "../../lib/format";
import { useMeasureLines } from "../../lib/useMeasureLines";

const AFTER = { "profile edit": "After your last profile edit", release: "After the release", owner: "After you asked" } as const;
const OF = { "profile edit": "after your last profile edit", release: "after the release", owner: "when you asked" } as const;

export default function RescoreLine() {
  const r = useMeasureLines("profile")?.rescore;
  if (!r) return null;
  if (!r.finished) return <p className="fi-ss-quiet fi-ss-measure">Still re-scoring {OF[r.trigger]}.</p>;
  if (r.roles < 1) return null;
  const roles = `${formatCount(r.roles)} ${r.roles === 1 ? "role was" : "roles were"}`;
  const time = r.minutes != null ? `, ${Math.max(1, Math.round(r.minutes))} min` : "";
  return (
    <p className="fi-ss-quiet fi-ss-measure">
      {AFTER[r.trigger]}, {roles} re-scored: {formatCount(r.moved)} moved stage{time}.
    </p>
  );
}
