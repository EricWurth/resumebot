import { useState } from "react";
import type { PeakView } from "../../api/types/agents";
import { Block } from "../focus/parts";
import NumbersForm, { type NumberValue } from "./MissionNumbers";

/** Claude's peak hours (docs/PRD.md 25.8): one section for every mission that uses Claude, its settings drawn from the
 * server's registry like a mission's own. It sits beside the grids of the Schedule tab (the owner, 2026-11-28), where
 * the box greys the peak cells. */
export default function PeakSection({ peak, onSave, busy }: { peak: PeakView; onSave: (values: Record<string, NumberValue>, why: string) => Promise<unknown>; busy: boolean }) {
  const [editing, setEditing] = useState(false);
  const canEdit = !!peak.numbers && peak.numbers.length > 0;
  return (
    <Block
      id="missions-peak"
      level={3}
      title={<>Claude&rsquo;s peak hours</>}
      aside={!editing && canEdit ? <button type="button" className="fi-btn" onClick={() => setEditing(true)}>Edit</button> : undefined}
      hint={<>Applies to every mission that uses Claude.{peak.avoid ? ` The window, in your time: ${peak.window}. Those hours are hatched in the grids and cannot be ticked.` : " Not avoided: Claude work runs at any hour."}</>}
    >
      {peak.now && peak.resumes_words && (
        <p className="mission-peak-now">Peak hours now: no Claude work until {peak.resumes_words}.</p>
      )}
      {editing && canEdit && (
        <NumbersForm name="Claude's peak hours" numbers={peak.numbers ?? []} busy={busy} saveLabel="Save peak hours"
          onSave={async (values, why) => { if (await onSave(values, why)) setEditing(false); }} />
      )}
    </Block>
  );
}
