// The editors of Hard pass's rows: a dial's value box (a pick list, words, a number or nothing to set), the two boxes of a
// Required items share, and the Add a gate form of each kind of gate. A form holds what is typed until it is complete, and its
// Save is enabled only then; an existing row's editor hands each change on at once (one change, one save).

import { useId, useState } from "react";
import type { Gate, GateCompensation, GateLocation, GateSet, PayAgainst, RoleGates } from "../../api/types/profile";
import { newId } from "../../lib/ids";
import { linesIn } from "../profile/gateScopes";
import { CLASS_NAMES, EMPLOYER_FACTS, factName, factValues, opsFor } from "../profile/profileSpec";
import { rolesFor } from "../profile/scope";
import { WAYS, WayRow } from "../profile/WayRow";
import { dialComplete, dialGate, dialOfGate, dialOfTermsGate, mustDials, type DialSpec } from "./dials";
import { AGAINST, TERMS_PARTS, addKinds, shareGate, termsGate, termsOf, type AddKind, type TermsPart } from "./rows";

/** A text or number box that hands its text on when it is left (or Enter is pressed), or on every key with `eager`. The
 * text it shows is the one typed; a new value from outside replaces it. */
export function CommitInput({
  value,
  eager = false,
  onCommit,
  ...props
}: {
  value: string | number;
  eager?: boolean;
  onCommit: (text: string) => void;
  type: "text" | "number";
  className: string;
  "aria-label": string;
  id?: string;
  min?: number;
  max?: number;
}) {
  const [text, setText] = useState(String(value));
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    setText(String(value));
  }
  const commit = () => {
    if (text !== String(value)) onCommit(text);
  };
  return (
    <input
      {...props}
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        if (eager) onCommit(e.target.value);
      }}
      onBlur={() => !eager && commit()}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !eager) {
          e.preventDefault();
          commit();
        }
      }}
    />
  );
}

const splitWords = (v: string | number) =>
  String(v)
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);

/** A dial's value, as a row of Hard pass says it: the options to tick, the words to list, the number, or nothing for a flag. */
export function DialValue({
  dial,
  value,
  except,
  eager = false,
  onChange,
}: {
  dial: DialSpec;
  value: string | number;
  except: string;
  eager?: boolean;
  onChange: (value: string | number, except: string) => void;
}) {
  const id = useId();
  const picked = new Set(splitWords(value));
  const tidy = (text: string) => splitWords(text).join(", ");
  return (
    <div className="fi-ss-fields">
      {dial.kind === "pick" && (
        <fieldset className="fi-ss-dial-picks">
          <legend className="fi-vh">{dial.label}: the values</legend>
          {dial.options?.map((o) => (
            <label key={o.value} className="fi-ss-dial-pick">
              <input
                type="checkbox"
                checked={picked.has(o.value)}
                onChange={(e) =>
                  onChange(
                    (dial.options ?? [])
                      .map((x) => x.value)
                      .filter((v) => (v === o.value ? e.target.checked : picked.has(v)))
                      .join(","),
                    except,
                  )
                }
              />
              {o.label}
            </label>
          ))}
        </fieldset>
      )}
      {dial.kind === "words" && (
        <label className="fi-ss-dial-words" htmlFor={`${id}-w`}>
          {dial.caption}
          <CommitInput id={`${id}-w`} type="text" className="fi-input" aria-label={`${dial.label}: the words and phrases`} value={String(value)} eager={eager} onCommit={(t) => onChange(tidy(t), except)} />
        </label>
      )}
      {dial.kind === "words" && dial.takesExcept && (
        <label className="fi-ss-dial-words" htmlFor={`${id}-x`}>
          Except in these phrases, which a listed word may sit inside. Separate them with commas.
          <CommitInput id={`${id}-x`} type="text" className="fi-input" aria-label={`${dial.label}: except in these phrases`} value={except} eager={eager} onCommit={(t) => onChange(value, tidy(t))} />
        </label>
      )}
      {dial.kind === "flag" && <p className="fi-ss-dial-words">A posting that does not name its employer is screened out.</p>}
      {dial.kind === "number" && (
        <label className="fi-ss-dial-number" htmlFor={`${id}-n`}>
          {dial.lead ?? "Within"}
          <CommitInput
            id={`${id}-n`}
            type="number"
            min={0}
            className="fi-input fi-ss-num"
            aria-label={`${dial.label}: the number of ${dial.unit === "%" ? "percent" : dial.unit}`}
            value={value}
            eager={eager}
            onCommit={(t) => onChange(t === "" ? "" : Number(t), except)}
          />
          {dial.unit}
        </label>
      )}
    </div>
  );
}

const CLASS_CHOICES = ["U", "T", "P", "PT"] as const;

/** The two boxes of a Required items share: which class counts, and the percent of the required items it fails at (for
 * Proven or Transferable, the percent below which it fails). */
export function ShareFields({
  from,
  share,
  eager = false,
  onChange,
}: {
  from: Gate["from_classes"] | "";
  share: number | "";
  eager?: boolean;
  onChange: (from: Gate["from_classes"] | "", share: number | "") => void;
}) {
  return (
    <div className="fi-ss-fields fi-ss-pair">
      <div className="fi-field">
        <label htmlFor="fi-ss-class">Class of required items</label>
        <select id="fi-ss-class" className="fi-input" value={from ?? ""} onChange={(e) => onChange(e.target.value as Gate["from_classes"], share)}>
          <option value="">(choose)</option>
          {CLASS_CHOICES.map((c) => (
            <option key={c} value={c}>
              {CLASS_NAMES[c]}
            </option>
          ))}
        </select>
      </div>
      <div className="fi-field">
        <label htmlFor="fi-ss-share">Percent of the required items</label>
        <CommitInput
          type="number"
          min={1}
          max={100}
          className="fi-input fi-ss-num"
          aria-label="Percent of the required items"
          value={share}
          eager={eager}
          onCommit={(t) => onChange(from, t === "" ? "" : Math.trunc(Number(t)))}
        />
      </div>
    </div>
  );
}

/** The three boxes of a terms gate: the part of the posting it searches (Description is the whole posting), the terms (whole
 * words, any case, separated by commas) and whether a short Claude check reads the matching sentences before a role is
 * stopped. A gate that is a dial (Leads business development, Main work) always has the check on, so its tick is shown set and
 * cannot be cleared. */
export function TermsFields({
  part,
  terms,
  claudeCheck,
  always = false,
  eager = false,
  onChange,
}: {
  part: TermsPart | "";
  terms: string[];
  claudeCheck: boolean;
  always?: boolean;
  eager?: boolean;
  onChange: (change: { part?: TermsPart; terms?: string[]; claude_check?: boolean }) => void;
}) {
  const id = useId();
  return (
    <div className="fi-ss-fields">
      <div className="fi-field">
        <label htmlFor={`${id}-part`}>Part of the posting it searches</label>
        <select id={`${id}-part`} className="fi-input" value={part} onChange={(e) => e.target.value && onChange({ part: e.target.value as TermsPart })}>
          {part === "" && <option value="">(choose)</option>}
          {TERMS_PARTS.map(([v, l]) => (
            <option key={v} value={v}>
              {l}
            </option>
          ))}
        </select>
        {part !== "" && (
          <span className="fi-ss-note">
            {part === "description"
              ? "Searches the whole posting."
              : `Searches only the ${TERMS_PARTS.find(([v]) => v === part)?.[1].toLowerCase()} of the posting. A posting that has no such part passes.`}
          </span>
        )}
      </div>
      <label className="fi-ss-dial-words" htmlFor={`${id}-terms`}>
        Terms: a role is stopped when that part has any of them. Whole words, any case. Separate them with commas.
        <CommitInput id={`${id}-terms`} type="text" className="fi-input" aria-label="Terms" value={terms.join(", ")} eager={eager} onCommit={(t) => onChange({ terms: termsOf(t) })} />
      </label>
      <label className="fi-ss-tick">
        <input type="checkbox" aria-label="Claude check" checked={claudeCheck || always} disabled={always} onChange={(e) => onChange({ claude_check: e.target.checked })} />
        <span>
          {always
            ? "Claude check: a short Claude read of the matching sentences decides. It is always on for this gate."
            : "Claude check: a match only sends its sentences to a short Claude read, which must quote the line. Off: a match stops the role."}
        </span>
      </label>
    </div>
  );
}

/** What a new row saves, for the page to put in the document. */
export type NewRow = { kind: "place"; location: GateLocation } | { kind: "pay"; compensation: GateCompensation } | { kind: "gate"; gate: Gate };

/** The facts of an employer a row can be about: each dial of the employer's with a pick list (a line the page edits with its
 * boxes), and each fact a rule can name with its own comparison. */
const EMPLOYER_DIALS = mustDials("employer");
const EMPLOYER_FIELDS: { key: string; label: string }[] = [
  ...EMPLOYER_DIALS.map((d) => ({ key: `dial:${d.id}`, label: `${d.label} (pick list)` })),
  ...EMPLOYER_FACTS.map(([v, l]) => ({ key: `fact:${v}`, label: factName(l) })),
];

/** The Add a gate form of one kind of gate. Save is enabled only while the row says enough to be stored. */
export function NewRowForm({
  kind,
  tab,
  gates,
  roleIds,
  view,
  onSave,
  onCancel,
}: {
  kind: AddKind;
  tab: string;
  gates: GateSet;
  roleIds: ReadonlySet<string>;
  view: RoleGates;
  onSave: (row: NewRow) => void;
  onCancel: () => void;
}) {
  const roles = rolesFor(tab);
  const usedDials = new Set(linesIn(gates, tab, roleIds).map((g) => (dialOfGate(g) ?? dialOfTermsGate(g))?.id));
  const [loc, setLoc] = useState<GateLocation>(view.location);
  const [amount, setAmount] = useState<number | "">(view.compensation.amount ?? "");
  const [against, setAgainst] = useState<PayAgainst>(view.compensation.against);
  const [from, setFrom] = useState<Gate["from_classes"] | "">("");
  const [share, setShare] = useState<number | "">("");
  const jobDials = mustDials("job").filter((d) => !usedDials.has(d.id));
  const employerFields = EMPLOYER_FIELDS.filter((f) => !f.key.startsWith("dial:") || !usedDials.has(f.key.slice(5)));
  const [field, setField] = useState("");
  const [dialId, setDialId] = useState("");
  const [value, setValue] = useState<string | number>("");
  const [except, setExcept] = useState("");
  const [op, setOp] = useState("=");
  const [part, setPart] = useState<TermsPart | "">("");
  const [terms, setTerms] = useState<string[]>([]);
  const [check, setCheck] = useState(false);

  const dialKey = kind === "job_fact" ? dialId : field.startsWith("dial:") ? field.slice(5) : "";
  const dial = [...mustDials("job"), ...EMPLOYER_DIALS].find((d) => d.id === dialKey);
  const gateId = (name: string) => newId({ name: roles.length ? `${name}-${roles[0]}` : name }, gates.other);

  let complete = false;
  let build: () => NewRow = () => ({ kind: "gate", gate: { id: "", kind: "rule", text: "" } });
  if (kind === "place") {
    complete = loc.remote.on || loc.hybrid.on || loc.in_person.on;
    build = () => ({ kind: "place", location: { ...loc, on: true } });
  } else if (kind === "pay") {
    complete = amount !== "" && Number.isFinite(Number(amount)) && Number(amount) >= 0;
    build = () => ({ kind: "pay", compensation: { ...view.compensation, amount: Number(amount), against, on: true } });
  } else if (kind === "share") {
    complete = !!from && share !== "" && share >= 1 && share <= 100;
    build = () => ({ kind: "gate", gate: shareGate(gateId("required-items-share"), from as NonNullable<Gate["from_classes"]>, Number(share), roles) });
  } else if (kind === "terms") {
    complete = part !== "" && terms.length > 0;
    build = () => ({ kind: "gate", gate: termsGate(gateId("terms"), part as TermsPart, terms, check, roles) });
  } else if (dial) {
    complete = dialComplete(dial, value);
    build = () => ({ kind: "gate", gate: dialGate(dial, value, except, roles, gateId(`dial-${dial.id}-must`)) });
  } else if (kind === "employer_fact" && field.startsWith("fact:")) {
    complete = String(value).trim() !== "";
    build = () => ({
      kind: "gate",
      gate: { id: gateId("employer-fact"), kind: "employer_fact", section: "company", text: "", fact: field.slice(5), op, value: String(value).trim(), roles, on: true },
    });
  }

  const pickDial = (id: string) => {
    setDialId(id);
    const d = mustDials("job").find((x) => x.id === id);
    setValue(d?.kind === "flag" ? "yes" : "");
    setExcept("");
  };
  const pickField = (key: string) => {
    setField(key);
    const d = EMPLOYER_DIALS.find((x) => `dial:${x.id}` === key);
    setValue(d?.kind === "flag" ? "yes" : "");
    setExcept("");
    setOp("=");
  };

  return (
    <form
      className="fi-ss-fields"
      aria-label={`Add a gate: ${addKinds(view).find((k) => k.key === kind)?.label ?? kind}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (complete) onSave(build());
      }}
    >
      {kind === "place" && (
        <div className="fi-ss-ways">
          {WAYS.map(({ key, name, field: f }) => (
            <WayRow key={key} name={name} field={f} way={loc[key]} onChange={(next) => setLoc({ ...loc, [key]: next })} />
          ))}
        </div>
      )}
      {kind === "pay" && (
        <div className="fi-ss-fields fi-ss-pair">
          <div className="fi-field">
            <label htmlFor="fi-ss-pay-new">At least (a year)</label>
            <input id="fi-ss-pay-new" className="fi-input" type="number" min={0} value={amount} onChange={(e) => setAmount(e.target.value === "" ? "" : Number(e.target.value))} />
          </div>
          <div className="fi-field">
            <label htmlFor="fi-ss-against-new">Compared with</label>
            <select id="fi-ss-against-new" className="fi-input" value={against} onChange={(e) => setAgainst(e.target.value as PayAgainst)}>
              {AGAINST.map(([v, l]) => (
                <option key={v} value={v}>
                  {l}
                </option>
              ))}
            </select>
          </div>
        </div>
      )}
      {kind === "share" && (
        <ShareFields
          from={from}
          share={share}
          eager
          onChange={(f, s) => {
            setFrom(f);
            setShare(s);
          }}
        />
      )}
      {kind === "terms" && (
        <TermsFields
          part={part}
          terms={terms}
          claudeCheck={check}
          eager
          onChange={(c) => {
            if (c.part) setPart(c.part);
            if (c.terms) setTerms(c.terms);
            if (c.claude_check !== undefined) setCheck(c.claude_check);
          }}
        />
      )}
      {kind === "job_fact" && (
        <div className="fi-field">
          <label htmlFor="fi-ss-job-fact">Job fact</label>
          <select id="fi-ss-job-fact" className="fi-input" value={dialId} onChange={(e) => pickDial(e.target.value)}>
            <option value="">(choose)</option>
            {jobDials.map((d) => (
              <option key={d.id} value={d.id}>
                {d.label}
              </option>
            ))}
          </select>
        </div>
      )}
      {kind === "employer_fact" && (
        <div className="fi-field">
          <label htmlFor="fi-ss-emp-fact">The employer&rsquo;s</label>
          <select id="fi-ss-emp-fact" className="fi-input" value={field} onChange={(e) => pickField(e.target.value)}>
            <option value="">(choose)</option>
            {employerFields.map((f) => (
              <option key={f.key} value={f.key}>
                {f.label}
              </option>
            ))}
          </select>
        </div>
      )}
      {dial && (
        <DialValue
          dial={dial}
          value={value}
          except={except}
          eager
          onChange={(v, x) => {
            setValue(v);
            setExcept(x);
          }}
        />
      )}
      {kind === "employer_fact" && field.startsWith("fact:") && (
        <div className="fi-ss-fact">
          <select aria-label="Must be" className="fi-input" value={op} onChange={(e) => setOp(e.target.value)}>
            {opsFor(field.slice(5)).map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
          <input type="text" className="fi-input" aria-label="This value" value={String(value)} onChange={(e) => setValue(e.target.value)} />
          {factValues(field.slice(5)) && <span className="fi-ss-note">One of: {factValues(field.slice(5))}.</span>}
        </div>
      )}
      <div className="fi-ss-foot">
        <button type="submit" className="fi-btn" disabled={!complete}>
          Save row
        </button>{" "}
        <button type="button" className="fi-link" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
