// "Skip these mail tabs" (docs/PRD.md 14, the owner, 2026-11-21): the tabs a mail server that files mail into tabs is asked
// to leave out when the inbox is read. An editable list in the profile's Settings, saved as its next version at each add or
// remove. An empty list leaves none out.

import { useEffect, useId, useState } from "react";
import type { Profile } from "../../api/types/profile";
import { errorMessage, loadProfile, saveSettings } from "../../state/smallSettings";

export default function MailTabs() {
  const id = useId();
  const [profile, setProfile] = useState<Profile | null>(null);
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    loadProfile()
      .then((p) => {
        if (live) setProfile(p);
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, []);

  if (!profile) return null;
  const tabs = profile.settings.mail_leave_out_tabs;

  const save = async (next: string[]) => {
    try {
      setProfile(await saveSettings({ mail_leave_out_tabs: next }));
      setProblem(null);
    } catch (err) {
      setProblem(errorMessage(err, "The tabs were not saved."));
    }
  };
  const add = () => {
    const word = text.trim().toLowerCase();
    if (word === "") return;
    if (!/^[a-z0-9-]+$/.test(word)) {
      setProblem("Skip these mail tabs: a tab is one word, letters and digits only");
      return;
    }
    setProblem(null);
    setText("");
    if (!tabs.includes(word)) void save([...tabs, word]);
  };

  return (
    <div className="fi-field">
      <label htmlFor={id}>Skip these mail tabs</label>{" "}
      <input
        id={id}
        className="fi-input"
        value={text}
        placeholder="For example: updates"
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && add()}
      />{" "}
      <button type="button" className="fi-link" onClick={add}>
        Add tab
      </button>
      <div className="fi-chips" role="list" aria-label="Mail tabs skipped">
        {tabs.map((tab) => (
          <span key={tab} role="listitem" className="fi-chip">
            {tab}{" "}
            <button type="button" className="fi-link" aria-label={`Remove ${tab}`} onClick={() => void save(tabs.filter((t) => t !== tab))}>
              Remove
            </button>
          </span>
        ))}
      </div>
      <p className="fi-ss-quiet">
        Mail the server files under these tabs is left out when your inbox is read, for a server that files mail into tabs. Some recruiter mail lands in them: remove a tab to read it. With none listed, no tab is left out.
      </p>
      {problem && (
        <p className="fi-alert" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}
