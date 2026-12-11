import type { Gate } from "../../api/types/profile";
import GrowingText from "../primitives/GrowingText";
import { FactFields } from "./EditParts";
import { factValues } from "./profileSpec";

/** The editor of a row of Hard pass that is not one of the page's own kinds: a sentence a reader answers (a requirement,
 * written before sentence rows were retired), an employer fact (a fact, a comparison and a value) and a posting's age. A
 * requirement saved with a class and a share is the app's (`from_classes`, `share`): it has its own boxes (search/HardRowForms)
 * and is not drawn here. A row has no switch here: its tick is in the list. */
export function GateLine({
  gate, says, focus, onChange,
}: {
  gate: Gate;
  says: string;
  /** Takes keyboard focus as it appears (the sentence just added). */
  focus: boolean;
  onChange: (next: Gate) => void;
}) {
  return (
    <li>
      <div className="fi-ss-rule">
        {gate.kind === "rule" && (
          <GrowingText
            className="fi-input"
            aria-label="A requirement"
            placeholder="A requirement a posting must meet"
            autoFocus={focus}
            oneLine
            value={gate.text}
            onText={(text) => onChange({ ...gate, text })}
          />
        )}
        {gate.kind === "employer_fact" && (
          <FactFields fact={gate.fact} op={gate.op} value={gate.value} onChange={(change) => onChange({ ...gate, ...change })} />
        )}
        {gate.kind === "posting_age" && <p className="fi-ss-sentence">{says}</p>}
        {gate.kind === "employer_fact" && (
          <p className="fi-ss-note">Checked automatically from what the app knows about the employer.</p>
        )}
        {gate.kind === "employer_fact" && factValues(gate.fact) && <p className="fi-ss-note">The value is one of: {factValues(gate.fact)}.</p>}
      </div>
    </li>
  );
}
