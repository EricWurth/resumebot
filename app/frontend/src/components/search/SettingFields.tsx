// Fields of Search Settings that hold one number, one line of words or one list, each saving itself when it is left
// (docs/PRD.md 30.3a and 30.5d, the owner, 2026-11-21: nothing the search depends on is hidden in code). A number has a least
// and no most; the hint says what it does and its unit. Used by What to look for and Where to look.

import { useId, useState } from "react";
import { Field } from "../focus/parts";

/** A number typed into a setting: 1 or more (whole unless `whole` is false), else null (the box goes back to what it held). There is no most. */
export function numberFrom(text: string, whole = true): number | null {
  const n = Number(text.trim());
  return text.trim() !== "" && Number.isFinite(n) && n >= 1 && (!whole || Number.isInteger(n)) ? n : null;
}

interface NumberProps {
  label: string;
  /** The unit and what the number does, in one line under the field. */
  hint: string;
  value: number;
  onSave: (n: number) => void;
  /** False: days and the like may carry a fraction. */
  whole?: boolean;
}

/** One number of a setting. */
export function NumberSetting({ label, hint, value, onSave, whole = true }: NumberProps) {
  return (
    <>
      <Field
        label={label}
        type="number"
        value={String(value)}
        onSave={(text) => {
          const n = numberFrom(text, whole);
          if (n !== null) onSave(n);
        }}
      />
      <p className="fi-ss-quiet">{hint}</p>
    </>
  );
}

/** A line of words of a setting. */
export function TextSetting({ label, hint, value, onSave }: { label: string; hint: string; value: string; onSave: (text: string) => void }) {
  return (
    <>
      <Field label={label} value={value} onSave={onSave} />
      <p className="fi-ss-quiet">{hint}</p>
    </>
  );
}

/** A list of words of a setting, each its own line with Remove, and one box to add another. The order is the owner's, as typed. */
export function ListSetting({ label, hint, empty, items, onSave }: { label: string; hint: string; empty: string; items: string[]; onSave: (items: string[]) => void }) {
  const id = useId();
  const [text, setText] = useState("");
  const add = () => {
    const word = text.trim();
    if (!word) return;
    setText("");
    if (!items.some((i) => i.toLowerCase() === word.toLowerCase())) onSave([...items, word]);
  };
  return (
    <div className="fi-field">
      <span className="fi-ss-label" id={`${id}-label`}>
        {label}
      </span>
      <ul className="fi-ss-lines" aria-labelledby={`${id}-label`}>
        {items.length === 0 && <li className="fi-ss-none">{empty}</li>}
        {items.map((item) => (
          <li key={item} className="fi-ss-role">
            <span>{item}</span>
            <button type="button" className="fi-btn fi-btn-quiet" aria-label={`Remove ${item}`} onClick={() => onSave(items.filter((i) => i !== item))}>
              Remove
            </button>
          </li>
        ))}
      </ul>
      <label htmlFor={id} className="fi-vh">
        {`Add to ${label}`}
      </label>
      <input
        id={id}
        className="fi-input"
        value={text}
        autoComplete="off"
        spellCheck={false}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            add();
          }
        }}
      />{" "}
      <button type="button" className="fi-btn" disabled={!text.trim()} onClick={add}>
        Add
      </button>
      <p className="fi-ss-quiet">{hint}</p>
    </div>
  );
}
