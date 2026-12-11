// What each kind of agent runs on, how long a session may run, the owner's time zone (Agent Settings, docs/PRD.md
// 16.6, the owner, 2026-11-19) and the Backups group (docs/PRD.md 17.11). All of it is the profile's Settings, saved as
// its next version when a field is left or a choice is made. A number is at least 1 and has no most; the browser session's time limit may be empty (no limit).

import { useEffect, useId, useState } from "react";
import type { AgentModels } from "../../api/client";
import type { ProfileSettings } from "../../api/types/profile";
import { errorMessage, load, save, zones, type Loaded } from "../../state/agentSettings";
import { Block } from "../focus/parts";
import AgentHealth from "./AgentHealth";
import { Prices, RankingBands, ResearchStages, WorkOrder } from "./AgentRules";

type NumberKey =
  | "longest_session_minutes"
  | "most_steps"
  | "browser_session_minutes"
  | "source_item_minutes"
  | "read_item_minutes"
  | "scan_item_minutes"
  | "browser_items_per_session"
  | "silent_run_minutes"
  | "agent_offline_hours"
  | "agent_stuck_minutes"
  | "usage_limit_retry_minutes"
  | "backup_days_kept";

interface NumberSpec {
  key: NumberKey;
  label: string;
  unit: string;
  hint: string;
  optional?: boolean;
}

const NUMBERS: NumberSpec[] = [
  { key: "longest_session_minutes", label: "Longest session", unit: "minutes", hint: "An agent session that runs longer than this is stopped." },
  { key: "most_steps", label: "Most steps in a session", unit: "steps", hint: "The most turns a session that does not use the browser may take." },
  { key: "browser_session_minutes", label: "Browser session time limit", unit: "minutes", optional: true, hint: "Leave empty for no limit: a browser session then ends when it has no more items." },
  { key: "source_item_minutes", label: "Time to find a posting", unit: "minutes", hint: "How long a browser session may spend finding the posting of one role." },
  { key: "read_item_minutes", label: "Time to read a posting", unit: "minutes", hint: "How long a browser session may spend reading one posting." },
  { key: "scan_item_minutes", label: "Time to scan a board", unit: "minutes", hint: "How long a browser session may spend on one board's search." },
  { key: "browser_items_per_session", label: "Items per browser session", unit: "items", hint: "After this many items a browser session ends and a fresh one continues." },
  { key: "silent_run_minutes", label: "A silent run is closed as failed after", unit: "minutes", hint: "A search, a research, a packet or a prep that no session has said a word about for this long is closed as failed, so the next can start." },
  { key: "agent_offline_hours", label: "An agent shows as offline after", unit: "hours", hint: "An agent that has not called the app for this long shows as offline on the Agents page." },
  { key: "agent_stuck_minutes", label: "An agent shows as stuck after", unit: "minutes", hint: "A session that holds a search and has said nothing for this long shows as stuck; one heard from within it shows as live." },
  { key: "usage_limit_retry_minutes", label: "Work asks Claude again after", unit: "minutes", hint: "When Claude's usage limit gives no time it lifts, work waits this long before the app tries Claude again." },
];

const BACKUP_DAYS: NumberSpec = {
  key: "backup_days_kept",
  label: "Days of backups kept",
  unit: "days",
  hint: "Backups in your data folder older than this are deleted after a new one is made. At least 1.",
};

function NumberField({ spec, value, onSave }: { spec: NumberSpec; value: number | null; onSave: (n: number | null) => Promise<void> }) {
  const id = useId();
  const [text, setText] = useState(value === null ? "" : String(value));
  const [problem, setProblem] = useState<string | null>(null);
  const commit = async () => {
    const empty = text.trim() === "";
    const n = Number(text);
    if (empty && spec.optional) {
      setProblem(null);
      if (value !== null) await onSave(null);
      return;
    }
    if (empty || !Number.isInteger(n) || n < 1) {
      setProblem(`${spec.label}: a whole number, at least 1`);
      return;
    }
    setProblem(null);
    if (n !== value) await onSave(n);
  };
  return (
    <div className="fi-field">
      <label htmlFor={id}>{spec.label}</label>{" "}
      <input
        id={id}
        className="fi-input"
        type="number"
        inputMode="numeric"
        min={1}
        step={1}
        value={text}
        placeholder={spec.optional ? "No limit" : undefined}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => void commit()}
        onKeyDown={(e) => e.key === "Enter" && void commit()}
      />{" "}
      {spec.unit}
      <p className="fi-ss-quiet">{spec.hint}</p>
      {problem && (
        <p className="fi-alert" role="alert">
          {problem}
        </p>
      )}
    </div>
  );
}

type Kind = AgentModels["kinds"][number];

function ModelRow({ kind, models, onChoose }: { kind: Kind; models: AgentModels; onChoose: (model: string, effort: string) => void }) {
  return (
    <li className="agent-model-row" data-kind={kind.key}>
      <span className="agent-kind-name">{kind.label}</span>{" "}
      <select className="fi-input" aria-label={`${kind.label} model`} value={kind.model} onChange={(e) => onChoose(e.target.value, kind.effort)}>
        {models.models.map((m) => (
          <option key={m} value={m}>
            {m}
          </option>
        ))}
      </select>{" "}
      <select className="fi-input" aria-label={`${kind.label} effort`} value={kind.effort} onChange={(e) => onChoose(kind.model, e.target.value)}>
        {models.efforts.map((e) => (
          <option key={e} value={e}>
            {e === "none" ? "CLI default" : e}
          </option>
        ))}
      </select>
      {kind.hint && <span className="fi-note"> {kind.hint}</span>}
    </li>
  );
}

export default function AgentLimits() {
  const [state, setState] = useState<Loaded | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const zoneId = useId();

  useEffect(() => {
    let live = true;
    load()
      .then((got) => live && setState(got))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, []);

  if (!state) return null;
  const { profile, models, zone } = state;

  const saveChange = async (change: Partial<ProfileSettings>) => {
    try {
      setState(await save(change));
      setProblem(null);
    } catch (err) {
      setProblem(errorMessage(err, "That was not saved."));
    }
  };

  const choose = (kind: Kind, model: string, effort: string) => {
    const rest = { ...profile.settings.agent_models };
    if (model === kind.default.model && effort === kind.default.effort) delete rest[kind.key];
    else rest[kind.key] = { model, effort };
    return saveChange({ agent_models: rest });
  };

  const rows = (group: Kind["group"]) =>
    models.kinds.filter((k) => k.group === group).map((k) => <ModelRow key={k.key} kind={k} models={models} onChoose={(m, e) => void choose(k, m, e)} />);

  const inForce = profile.settings.timezone || zone;
  return (
    <Block id="agents-limits" title="Models and limits" hint="What each kind of agent runs on, how long a session may run, and the time zone the hours of every schedule and every day count are read in.">
      <h3 className="fi-block-subtitle">Models</h3>
      <ul className="agent-model-rows" aria-label="Models by kind of agent">
        {rows("agents")}
      </ul>
      <h3 className="fi-block-subtitle">The writer, step by step</h3>
      <ul className="agent-model-rows" aria-label="Models by writing step">
        {rows("writing")}
      </ul>
      <h3 className="fi-block-subtitle">Sessions</h3>
      {NUMBERS.map((spec) => (
        <NumberField key={`${spec.key}-${profile.settings[spec.key]}`} spec={spec} value={profile.settings[spec.key]} onSave={(n) => saveChange({ [spec.key]: n })} />
      ))}
      <h3 className="fi-block-subtitle">Small reads</h3>
      <label className="fi-check">
        <input type="checkbox" checked={profile.settings.small_model_reads_facts} onChange={(e) => void saveChange({ small_model_reads_facts: e.target.checked })} /> A small model reads a posting's place, pay and way of working
      </label>
      <p className="fi-ss-quiet">Before anyone analyses a role, a small model reads its header lines for the facts your gates stop a role on. It spends a little usage and can stop a role the code alone would let through; the model is the Title check's, above.</p>
      <Prices settings={profile.settings} models={models} onChange={saveChange} />
      <WorkOrder settings={profile.settings} models={models} onChange={saveChange} />
      <ResearchStages settings={profile.settings} onChange={saveChange} />
      <RankingBands settings={profile.settings} onChange={saveChange} />
      <h3 className="fi-block-subtitle">Backups</h3>
      <label className="fi-check">
        <input type="checkbox" checked={profile.settings.backup_nightly} onChange={(e) => void saveChange({ backup_nightly: e.target.checked })} /> Back up every day
      </label>
      <p className="fi-ss-quiet">At the end of the last ticked block of the day, once nothing is working, a compressed backup of your data is made in your data folder. The backup before an update is made either way.</p>
      <NumberField key={`${BACKUP_DAYS.key}-${profile.settings.backup_days_kept}`} spec={BACKUP_DAYS} value={profile.settings.backup_days_kept} onSave={(n) => (n === null ? Promise.resolve() : saveChange({ backup_days_kept: n }))} />
      <AgentHealth />
      <h3 className="fi-block-subtitle">Time zone</h3>
      <div className="fi-field">
        <label htmlFor={zoneId}>Time zone</label>{" "}
        <select id={zoneId} className="fi-input" value={inForce} onChange={(e) => void saveChange({ timezone: e.target.value })}>
          {zones(inForce).map((z) => (
            <option key={z} value={z}>
              {z}
            </option>
          ))}
        </select>
        <p className="fi-ss-quiet">Where the hours of your schedule and your days are read, and the times shown on every page.</p>
      </div>
      {problem && (
        <p className="fi-alert" role="alert">
          {problem}
        </p>
      )}
    </Block>
  );
}
