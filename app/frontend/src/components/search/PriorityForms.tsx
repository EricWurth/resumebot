// The editors of Prioritization's rows that are new to the checklist: the weight box of an opened row's pane, and the Add a row forms of a Fact
// and of Tiers. A form holds what is typed until it is complete, and its Save is enabled only then; the weight box hands its
// number on when it is left (or Enter is pressed), so a weight of more than one digit is one save.

import { useState } from "react";
import type { Ask, Group } from "../../api/types/profile";
import { factValues, opsFor } from "../profile/profileSpec";
import { DIALS } from "./dials";
import { CommitInput, DialValue } from "./HardRowForms";
import {
  FACT_FIELDS, TIER_FIELDS, factAsk, factComplete, tiersComplete, tiersGroup,
  type AddKind, type Level, type NewFact,
} from "./priorityRows";

/** A row's weight, in the pane of the opened row: a whole number from 0. A weight of 0 or more is handed on when the box is left; a
 * weight stored below 0 shows what is stored until it is changed, and a new or changed one below 0 is not taken. */
export function WeightBox({ value, label, onCommit }: { value: number; label: string; onCommit: (weight: number) => void }) {
  return (
    <CommitInput
      type="number"
      min={0}
      className="fi-input fi-ss-pts"
      aria-label={label}
      value={value}
      onCommit={(text) => {
        const n = Math.trunc(Number(text));
        if (text !== "" && Number.isFinite(n) && n >= 0) onCommit(n);
      }}
    />
  );
}

/** The two boxes of a new Fact's weight. */
function WeightField({ value, onChange }: { value: number | ""; onChange: (weight: number | "") => void }) {
  return (
    <div className="fi-field">
      <label htmlFor="fi-ss-new-weight">Weight (a whole number, 1 or more)</label>
      <input id="fi-ss-new-weight" className="fi-input fi-ss-pts" type="number" min={1} step={1} value={value} onChange={(e) => onChange(e.target.value === "" ? "" : Math.trunc(Number(e.target.value)))} />
    </div>
  );
}

const START: NewFact = { field: "", value: "", op: ">=", above: true, weight: "" };

/** The Add a row form of a Fact: the field, its fixed condition and value, and the weight. */
function FactForm({ taken, roles, onSave, onCancel }: { taken: readonly { id: string }[]; roles: string[]; onSave: (ask: Ask) => void; onCancel: () => void }) {
  const [f, setF] = useState<NewFact>(START);
  const dial = f.field.startsWith("dial:") ? DIALS.find((d) => d.id === f.field.slice(5)) : undefined;
  const complete = factComplete(f);
  const pick = (field: string) => setF({ ...START, field, weight: f.weight, op: field.startsWith("emp:") ? "=" : ">=" });
  return (
    <form
      className="fi-ss-fields"
      aria-label="Add a row: Fact"
      onSubmit={(e) => {
        e.preventDefault();
        if (complete) onSave(factAsk(f, taken, roles));
      }}
    >
      <div className="fi-field">
        <label htmlFor="fi-ss-new-fact">Fact</label>
        <select id="fi-ss-new-fact" className="fi-input" value={f.field} onChange={(e) => pick(e.target.value)}>
          <option value="">(choose)</option>
          {FACT_FIELDS.map((x) => (
            <option key={x.key} value={x.key}>
              {x.label}
            </option>
          ))}
        </select>
      </div>
      {dial && <DialValue dial={dial} value={f.value} except="" eager onChange={(value) => setF({ ...f, value })} />}
      {f.field.startsWith("emp:") && (
        <div className="fi-ss-fact">
          <select aria-label="Must be" className="fi-input" value={f.op} onChange={(e) => setF({ ...f, op: e.target.value })}>
            {opsFor(f.field.slice(4)).map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
          <input type="text" className="fi-input" aria-label="This value" value={String(f.value)} onChange={(e) => setF({ ...f, value: e.target.value })} />
          {factValues(f.field.slice(4)) && <span className="fi-ss-note">One of: {factValues(f.field.slice(4))}.</span>}
        </div>
      )}
      {f.field === "age" && (
        <div className="fi-ss-fact">
          <select aria-label="Which way" className="fi-input" value={f.above ? "older" : "within"} onChange={(e) => setF({ ...f, above: e.target.value === "older" })}>
            <option value="older">The posting is older than</option>
            <option value="within">Posted within the last</option>
          </select>
          <input type="number" min={f.above ? 0 : 1} className="fi-input fi-ss-num" aria-label="Days" value={f.value} onChange={(e) => setF({ ...f, value: e.target.value === "" ? "" : Number(e.target.value) })} />
          <span>days</span>
        </div>
      )}
      {f.field === "pay" && (
        <div className="fi-ss-fact">
          <select aria-label="Which way" className="fi-input" value={f.above ? "over" : "under"} onChange={(e) => setF({ ...f, above: e.target.value === "over" })}>
            <option value="over">The likely ask is over</option>
            <option value="under">The likely ask is under</option>
          </select>
          <input type="number" min={0} className="fi-input fi-ss-num" aria-label="Pay a year" value={f.value} onChange={(e) => setF({ ...f, value: e.target.value === "" ? "" : Number(e.target.value) })} />
          <span>a year</span>
        </div>
      )}
      <WeightField value={f.weight} onChange={(weight) => setF({ ...f, weight })} />
      <FormFoot complete={complete} onCancel={onCancel} />
    </form>
  );
}

/** The Add a row form of Tiers: one fact and its levels, each a threshold and a weight; the best level met counts once. */
function TiersForm({ taken, roles, onSave, onCancel }: { taken: readonly { id: string }[]; roles: string[]; onSave: (group: Group) => void; onCancel: () => void }) {
  const [field, setField] = useState("");
  const [levels, setLevels] = useState<Level[]>([{ threshold: "", weight: "" }, { threshold: "", weight: "" }]);
  const complete = tiersComplete(field, levels);
  const set = (i: number, patch: Partial<Level>) => setLevels(levels.map((l, j) => (j === i ? { ...l, ...patch } : l)));
  return (
    <form
      className="fi-ss-fields"
      aria-label="Add a row: Tiers"
      onSubmit={(e) => {
        e.preventDefault();
        if (complete) onSave(tiersGroup(field, levels, taken, roles));
      }}
    >
      <div className="fi-field">
        <label htmlFor="fi-ss-new-tiers">Fact</label>
        <select id="fi-ss-new-tiers" className="fi-input" value={field} onChange={(e) => setField(e.target.value)}>
          <option value="">(choose)</option>
          {TIER_FIELDS.map((x) => (
            <option key={x.key} value={x.key}>
              {x.label}
            </option>
          ))}
        </select>
      </div>
      <ol className="fi-ss-set-rows">
        {levels.map((l, i) => (
          <li key={i} className="fi-ss-fact">
            <span>Level {i + 1}: at</span>
            <input type="number" min={0} className="fi-input fi-ss-num" aria-label={`Level ${i + 1} number`} value={l.threshold} onChange={(e) => set(i, { threshold: e.target.value === "" ? "" : Number(e.target.value) })} />
            <span>weight</span>
            <input type="number" min={1} step={1} className="fi-input fi-ss-pts" aria-label={`Level ${i + 1} weight`} value={l.weight} onChange={(e) => set(i, { weight: e.target.value === "" ? "" : Math.trunc(Number(e.target.value)) })} />
            {levels.length > 2 && (
              <button type="button" className="fi-link is-danger" aria-label={`Remove level ${i + 1}`} onClick={() => setLevels(levels.filter((_, j) => j !== i))}>
                Remove
              </button>
            )}
          </li>
        ))}
      </ol>
      <button type="button" className="fi-link" onClick={() => setLevels([...levels, { threshold: "", weight: "" }])}>
        Add a level
      </button>
      <FormFoot complete={complete} onCancel={onCancel} />
    </form>
  );
}

function FormFoot({ complete, onCancel }: { complete: boolean; onCancel: () => void }) {
  return (
    <div className="fi-ss-foot">
      <button type="submit" className="fi-btn" disabled={!complete}>
        Save row
      </button>{" "}
      <button type="button" className="fi-link" onClick={onCancel}>
        Cancel
      </button>
    </div>
  );
}

/** The Add a row form of one kind of row. */
export function NewPriorityForm({
  kind, taken, roles, onFact, onTiers, onCancel,
}: {
  kind: AddKind;
  taken: readonly { id: string }[];
  roles: string[];
  onFact: (ask: Ask) => void;
  onTiers: (group: Group) => void;
  onCancel: () => void;
}) {
  return kind === "fact" ? (
    <FactForm taken={taken} roles={roles} onSave={onFact} onCancel={onCancel} />
  ) : (
    <TiersForm taken={taken} roles={roles} onSave={onTiers} onCancel={onCancel} />
  );
}
