// "Count a layoff as recent for N days" (docs/PRD.md 21.4, the owner, 2026-11-21): how far back an employer's dated layoffs
// are counted for the layoff count the rows and gates read. The profile's Settings, saved as its next version when the
// field is left. The least is one day; there is no most.

import { useEffect, useId, useState } from "react";
import type { Profile } from "../../api/types/profile";
import { errorMessage, loadProfile, saveSettings } from "../../state/smallSettings";

export default function LayoffWindow() {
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
        setText(String(p.settings.layoff_window_days));
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, []);

  if (!profile) return null;

  const save = async () => {
    const n = Number(text);
    if (text.trim() === "" || !Number.isInteger(n) || n < 1) {
      setProblem("Count a layoff as recent for: a whole number of days, at least 1");
      return;
    }
    setProblem(null);
    if (n === profile.settings.layoff_window_days) return;
    try {
      const next = await saveSettings({ layoff_window_days: n });
      setProfile(next);
      setText(String(next.settings.layoff_window_days));
    } catch (err) {
      setProblem(errorMessage(err, "The days were not saved."));
    }
  };

  return (
    <div className="fi-field">
      <label htmlFor={id}>Count a layoff as recent for</label>{" "}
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
      <p className="fi-ss-quiet">A dated layoff newer than this counts as recent on an employer: it is what the recent-layoffs count the rows and gates read is made of.</p>
      {problem && (
        <p className="fi-alert" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
