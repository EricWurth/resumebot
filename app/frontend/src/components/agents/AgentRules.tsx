// The rest of Agent Settings (docs/PRD.md 16.6, the owner, 2026-11-21: "make variables user interactable fields"): the price
// table behind the dollar figures, the order the kinds of work are given out in, which stages get employer research and the
// bands of the ranking scale. Each is a field of the profile's Settings, saved as its next version when it is left or
// changed; a number is at least 0 or 1 as said, and has no most.

import { useId, useState } from "react";
import type { AgentModels } from "../../api/client";
import type { ModelPrice, ProfileSettings } from "../../api/types/profile";

type Change = (change: Partial<ProfileSettings>) => Promise<void>;

const STAGE_WORDS: { key: string; label: string }[] = [
  { key: "second_impression", label: "Second Impression" },
  { key: "ready_to_launch", label: "Ready to Launch" },
  { key: "applied", label: "Applied" },
  { key: "active_discussion", label: "Active Discussion" },
];

const PRICE_PARTS: { key: keyof ModelPrice; label: string }[] = [
  { key: "input", label: "fresh input" },
  { key: "cache_read", label: "cache read" },
  { key: "write_5m", label: "cache write (5 minutes)" },
  { key: "write_1h", label: "cache write (1 hour)" },
  { key: "output", label: "output" },
];

/** A number of at least `least` (0 for a price, 0 for a band's score), a fraction allowed unless `whole`, else null. */
function amountFrom(text: string, least: number, whole: boolean): number | null {
  const n = Number(text.trim());
  return text.trim() !== "" && Number.isFinite(n) && n >= least && (!whole || Number.isInteger(n)) ? n : null;
}

interface AmountProps {
  label: string;
  value: number;
  least: number;
  whole?: boolean;
  onSave: (n: number) => void;
}

/** One number typed into a box, saved when the box is left; one that is not a number of at least `least` puts the old one back and says so. */
function Amount({ label, value, least, whole = false, onSave }: AmountProps) {
  const id = useId();
  const [text, setText] = useState(String(value));
  const [seen, setSeen] = useState(value);
  const [problem, setProblem] = useState(false);
  if (value !== seen) {
    setSeen(value);
    setText(String(value));
  }
  const commit = () => {
    const n = amountFrom(text, least, whole);
    if (n === null) {
      setProblem(true);
      setText(String(value));
      return;
    }
    setProblem(false);
    if (n !== value) onSave(n);
  };
  return (
    <span className="agent-amount">
      <label htmlFor={id}>{label}</label>{" "}
      <input
        id={id}
        className="fi-input"
        type="number"
        inputMode="decimal"
        min={least}
        step={whole ? 1 : "any"}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => e.key === "Enter" && commit()}
      />
      {problem && (
        <span className="fi-alert" role="alert">
          {` ${label}: a ${whole ? "whole " : ""}number, at least ${least}`}
        </span>
      )}
    </span>
  );
}

function modelWord(id: string): string {
  return id.replace(/^claude-/, "").replace(/-\d+(-\d+)*$/, "");
}

export function Prices({ settings, models, onChange }: { settings: ProfileSettings; models: AgentModels; onChange: Change }) {
  const setPrice = (model: string, part: keyof ModelPrice, n: number) => onChange({ prices: { ...settings.prices, [model]: { ...settings.prices[model], [part]: n } } });
  return (
    <>
      <h3 className="fi-block-subtitle">Prices behind the dollar figures</h3>
      <p className="fi-ss-quiet">Dollars for a million tokens of each model. The Agents page's daily costs and the daily budget are worked out from them. A price is at least 0.</p>
      <ul className="agent-model-rows" aria-label="Prices by model">
        {models.models.map((m) => (
          <li key={m} className="agent-model-row" data-model={m}>
            <span className="agent-kind-name">{modelWord(m)}</span>{" "}
            {PRICE_PARTS.map((p) => (
              <Amount key={p.key} label={`${modelWord(m)} ${p.label}`} value={settings.prices[m]?.[p.key] ?? 0} least={0} onSave={(n) => void setPrice(m, p.key, n)} />
            ))}
          </li>
        ))}
      </ul>
      <div className="fi-field">
        <Amount label="One web search costs" value={settings.web_search_usd} least={0} onSave={(n) => void onChange({ web_search_usd: n })} /> dollars
        <p className="fi-ss-quiet">Added to a session's cost for each web search it made.</p>
      </div>
      <div className="fi-field">
        <Amount label="A session that reported no cost: input" value={settings.fallback_input_usd} least={0} onSave={(n) => void onChange({ fallback_input_usd: n })} />{" "}
        <Amount label="A session that reported no cost: output" value={settings.fallback_output_usd} least={0} onSave={(n) => void onChange({ fallback_output_usd: n })} /> dollars for a million tokens
        <p className="fi-ss-quiet">What the daily budget guesses a session cost when it did not say, from its tokens.</p>
      </div>
    </>
  );
}

export function WorkOrder({ settings, models, onChange }: { settings: ProfileSettings; models: AgentModels; onChange: Change }) {
  const order = settings.work_order;
  const known = new Map(models.work.map((w) => [w.key, w]));
  const left = models.work.filter((w) => !order.includes(w.key));
  const move = (at: number, to: number) => {
    const next = [...order];
    const [one] = next.splice(at, 1);
    next.splice(to, 0, one);
    return onChange({ work_order: next });
  };
  const addId = useId();
  const [adding, setAdding] = useState("");
  return (
    <>
      <h3 className="fi-block-subtitle">The order of work</h3>
      <p className="fi-ss-quiet">The kinds of work the agents are given, the first one first. A kind left out is not given out; add it back below.</p>
      <ol className="agent-model-rows" aria-label="The order of work">
        {order.map((key, at) => {
          const name = known.get(key)?.label ?? key;
          return (
            <li key={key} className="agent-model-row" data-work={key}>
              <span className="agent-kind-name">{name}</span>
              <span className="fi-note"> {known.get(key)?.hint}</span>{" "}
              <button type="button" className="fi-btn fi-btn-quiet" disabled={at === 0} aria-label={`Move ${name} up`} onClick={() => void move(at, at - 1)}>
                Up
              </button>{" "}
              <button type="button" className="fi-btn fi-btn-quiet" disabled={at === order.length - 1} aria-label={`Move ${name} down`} onClick={() => void move(at, at + 1)}>
                Down
              </button>{" "}
              <button type="button" className="fi-btn fi-btn-quiet" aria-label={`Remove ${name}`} onClick={() => void onChange({ work_order: order.filter((k) => k !== key) })}>
                Remove
              </button>
            </li>
          );
        })}
      </ol>
      {left.length > 0 && (
        <div className="fi-field">
          <label htmlFor={addId}>Add a kind of work</label>{" "}
          <select id={addId} className="fi-input" value={adding} onChange={(e) => setAdding(e.target.value)}>
            <option value="">Choose one</option>
            {left.map((w) => (
              <option key={w.key} value={w.key}>
                {w.label}
              </option>
            ))}
          </select>{" "}
          <button
            type="button"
            className="fi-btn"
            aria-label="Add the kind of work"
            disabled={!adding}
            onClick={() => {
              void onChange({ work_order: [...order, adding] });
              setAdding("");
            }}
          >
            Add
          </button>
        </div>
      )}
    </>
  );
}

export function ResearchStages({ settings, onChange }: { settings: ProfileSettings; onChange: Change }) {
  const chosen = settings.research_stages;
  return (
    <>
      <h3 className="fi-block-subtitle">Employer research</h3>
      <fieldset className="fi-field">
        <legend>Research the employer of a role in</legend>
        {STAGE_WORDS.map((s) => (
          <label key={s.key} className="fi-check">
            <input
              type="checkbox"
              checked={chosen.includes(s.key)}
              onChange={(e) => void onChange({ research_stages: STAGE_WORDS.map((w) => w.key).filter((k) => (k === s.key ? e.target.checked : chosen.includes(k))) })}
            />{" "}
            {s.label}
          </label>
        ))}
        <p className="fi-ss-quiet">The researcher reads an employer's public pages when it has a role in one of the stages ticked here. Untick all to research none.</p>
      </fieldset>
    </>
  );
}

function BandWords({ label, value, onSave }: { label: string; value: string; onSave: (text: string) => void }) {
  const id = useId();
  const [text, setText] = useState(value);
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    setText(value);
  }
  return (
    <span className="agent-amount">
      <label htmlFor={id}>{label}</label>{" "}
      <input id={id} className="fi-input" value={text} onChange={(e) => setText(e.target.value)} onBlur={() => (text.trim() && text.trim() !== value ? onSave(text.trim()) : setText(value))} />
    </span>
  );
}

export function RankingBands({ settings, onChange }: { settings: ProfileSettings; onChange: Change }) {
  const bands = settings.ranking_bands;
  const [least, setLeast] = useState("");
  const [meaning, setMeaning] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const leastId = useId();
  const meaningId = useId();
  const setBand = (at: number, change: Partial<(typeof bands)[number]>) => onChange({ ranking_bands: bands.map((b, i) => (i === at ? { ...b, ...change } : b)) });
  const add = () => {
    const n = amountFrom(least, 0, true);
    if (n === null || !meaning.trim()) {
      setProblem("A band needs a whole score of at least 0 and what it means.");
      return;
    }
    if (bands.some((b) => b.least === n)) {
      setProblem(`There is a band from ${n} already.`);
      return;
    }
    setProblem(null);
    setLeast("");
    setMeaning("");
    void onChange({ ranking_bands: [...bands, { least: n, meaning: meaning.trim() }] });
  };
  return (
    <>
      <h3 className="fi-block-subtitle">The ranking scale</h3>
      <p className="fi-ss-quiet">How a ranker scores a posting from 0 to 100. A band runs from its score up to the band above it, and what it means is told to the ranker. Keep at least one band.</p>
      <ul className="agent-model-rows" aria-label="Ranking bands">
        {bands.map((b, at) => (
          <li key={b.least} className="agent-model-row" data-band={b.least}>
            <Amount label={`Band ${at + 1} from`} value={b.least} least={0} whole onSave={(n) => void setBand(at, { least: n })} />{" "}
            <BandWords label={`Band ${at + 1} means`} value={b.meaning} onSave={(text) => void setBand(at, { meaning: text })} />{" "}
            {bands.length > 1 && (
              <button type="button" className="fi-btn fi-btn-quiet" aria-label={`Remove band ${at + 1}`} onClick={() => void onChange({ ranking_bands: bands.filter((_, i) => i !== at) })}>
                Remove
              </button>
            )}
          </li>
        ))}
      </ul>
      <div className="fi-field">
        <label htmlFor={leastId}>New band from</label>{" "}
        <input id={leastId} className="fi-input" type="number" min={0} step={1} value={least} onChange={(e) => setLeast(e.target.value)} />{" "}
        <label htmlFor={meaningId}>New band means</label>{" "}
        <input id={meaningId} className="fi-input" value={meaning} onChange={(e) => setMeaning(e.target.value)} />{" "}
        <button type="button" className="fi-btn" aria-label="Add the band" onClick={add}>
          Add
        </button>
        {problem && (
          <p className="fi-alert" role="alert">
            {problem}
          </p>
        )}
      </div>
    </>
  );
}
