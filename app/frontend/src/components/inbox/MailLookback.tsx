// "Read mail from the last N days" (docs/PRD.md 14, the owner, 2026-11-19): the one number saying how far back the inbox
// is read, for Go's confirmation check and for the Read the mail mission. It is the profile's Settings, saved as its next
// version when the field is left. The least is one day; there is no most.

import { useEffect, useId, useState } from "react";
import type { Profile } from "../../api/types/profile";
import { errorMessage, loadProfile, saveSettings } from "../../state/smallSettings";

export default function MailLookback() {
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
        setText(String(p.settings.email_lookback_days));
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
      setProblem("Read mail from the last: a whole number of days, at least 1");
      return;
    }
    setProblem(null);
    if (n === profile.settings.email_lookback_days) return;
    try {
      const next = await saveSettings({ email_lookback_days: n });
      setProfile(next);
      setText(String(next.settings.email_lookback_days));
    } catch (err) {
      setProblem(errorMessage(err, "The days were not saved."));
    }
  };

  return (
    <div className="fi-field">
      <label htmlFor={id}>Read mail from the last</label>{" "}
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
      <p className="fi-ss-quiet">How far back your mailbox is read, to see an application&apos;s confirmation and what employers wrote since. Mail older than this is never looked at.</p>
      {problem && (
        <p className="fi-alert" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
