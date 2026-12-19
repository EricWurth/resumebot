// Fields of Search Settings that hold one number, one line of words or one list, each saving itself when it is left
// (docs/PRD.md 30.3a and 30.5d, the owner, 2026-11-21: nothing the search depends on is hidden in code). A number has a least
// and no most; the hint says what it does and its unit. Used by What to look for and Where to look.

import { useEffect, useId, useState } from "react";
import type { Profile, ProfileSettings } from "../../api/types/profile";
import { numberFrom } from "../../lib/numberText";
import { errorMessage, loadProfile, saveSettings } from "../../state/smallSettings";
import { Field } from "../focus/parts";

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
  // A refused number remounts the field, which puts the stored value back in the box.
  const [refused, setRefused] = useState(0);
  return (
    <>
      <Field
        key={refused}
        label={label}
        type="number"
        value={String(value)}
        onSave={(text) => {
          const n = numberFrom(text, 1, whole);
          if (n !== null) onSave(n);
          else setRefused((r) => r + 1);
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

/** The Settings fields that hold a number of days. */
type DaysKey = "layoff_window_days" | "email_lookback_days";

/** One number of days of the profile's Settings (at least one day, no most), read when the screen opens and saved as the next
 * version of Settings when the box is left. The setting and its words are data: the screens that show one are wrappers. */
export function DaysSetting({ settingsKey, label, note }: { settingsKey: DaysKey & keyof ProfileSettings; label: string; note: string }) {
  const id = useId();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    loadProfile()
      .then((p) => {
        if (!live) return;
        setProfile(p);
        setText(String(p.settings[settingsKey]));
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [settingsKey]);

  if (!profile) return null;

  const save = async () => {
    const n = numberFrom(text, 1, true);
    if (n === null) {
      setProblem(`${label}: a whole number of days, at least 1`);
      return;
    }
    setProblem(null);
    if (n === profile.settings[settingsKey]) return;
    try {
      const next = await saveSettings({ [settingsKey]: n });
      setProfile(next);
      setText(String(next.settings[settingsKey]));
    } catch (err) {
      setProblem(errorMessage(err, "The days were not saved."));
    }
  };

  return (
    <div className="fi-field">
      <label htmlFor={id}>{label}</label>{" "}
      <input
        id={id}
        className="fi-input"
        type="number"
        inputMode="numeric"
        min={1}
        step={1}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => void save()}
        onKeyDown={(e) => e.key === "Enter" && void save()}
      />{" "}
      days
      <p className="fi-ss-quiet">{note}</p>
      {problem && (
        <p className="fi-alert" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
