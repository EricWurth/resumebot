// The three settings of Hard pass that sit on the screen instead of in code (docs/PRD.md 30.4, the owner, 2026-11-19): what a
// posting that does not say how it is worked is taken as, the currency pay is read in, and whether a role is closed when the
// employer takes its posting down. Each is part of the gates document, saved with it; a document stored without one loads
// with today's value.

import type { GateSet } from "../../api/types/profile";
import { Switch } from "../focus/parts";
import { Draft } from "./common";

export type AssumedWay = GateSet["assumed_way"];

export const ASSUMED_WAYS: [AssumedWay, string][] = [
  ["onsite", "On-site"],
  ["hybrid", "Hybrid"],
  ["remote", "Remote"],
  ["unknown", "Unknown: hold it, with a note to check"],
];

/** The currencies pay can be read in (the server's `CURRENCIES`). */
export const CURRENCIES: [string, string][] = [
  ["USD", "US dollars ($)"],
  ["CAD", "Canadian dollars (C$)"],
  ["AUD", "Australian dollars (A$)"],
  ["NZD", "New Zealand dollars (NZ$)"],
  ["SGD", "Singapore dollars (S$)"],
  ["EUR", "Euros (€)"],
  ["GBP", "British pounds (£)"],
  ["CHF", "Swiss francs (CHF)"],
];

export const assumedWayOf = (g: GateSet): AssumedWay => g.assumed_way ?? "onsite";
export const currencyOf = (g: GateSet): string => g.pay_currency ?? "USD";
export const closesWhenGone = (g: GateSet): boolean => g.close_when_posting_gone ?? true;

const withSetting = (g: GateSet, patch: Partial<Pick<GateSet, "assumed_way" | "pay_currency" | "close_when_posting_gone">>): GateSet => ({ ...g, ...patch });

export function AssumedWayField({ gates, save }: { gates: GateSet; save: (next: GateSet) => void }) {
  return (
    <Draft value={assumedWayOf(gates)} onSave={(assumed_way) => save(withSetting(gates, { assumed_way }))}>
      {(way, change) => (
        <div className="fi-field">
          <label htmlFor="fi-ss-assumed-way">When a posting doesn&apos;t say how it is worked, treat it as</label>
          <select id="fi-ss-assumed-way" className="fi-input" value={way} onChange={(e) => change(e.target.value as AssumedWay)}>
            {ASSUMED_WAYS.map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
          <p className="fi-ss-quiet">The work location is judged as this way until a posting says otherwise. Unknown never passes or fails it: the role is kept with a note to check the place.</p>
        </div>
      )}
    </Draft>
  );
}

export function CurrencyField({ gates, save }: { gates: GateSet; save: (next: GateSet) => void }) {
  return (
    <Draft value={currencyOf(gates)} onSave={(pay_currency) => save(withSetting(gates, { pay_currency }))}>
      {(code, change) => (
        <div className="fi-field">
          <label htmlFor="fi-ss-currency">Pay is in</label>
          <select id="fi-ss-currency" className="fi-input" value={code} onChange={(e) => change(e.target.value)}>
            {CURRENCIES.map(([v, l]) => (
              <option key={v} value={v}>
                {l}
              </option>
            ))}
          </select>
          <p className="fi-ss-quiet">Pay posted in this currency is read and held to the amount above. Pay in another currency stays as it was posted and is not judged.</p>
        </div>
      )}
    </Draft>
  );
}

export function PostingGoneSwitch({ gates, save }: { gates: GateSet; save: (next: GateSet) => void }) {
  return (
    <li className="fi-ss-foot">
      <Switch
        checked={closesWhenGone(gates)}
        label="Close a role when the employer takes the posting down"
        shown="Close a role when the employer takes the posting down"
        onChange={(on) => save(withSetting(gates, { close_when_posting_gone: on }))}
      />
      <p className="fi-ss-quiet">Off: the role stays where it is, with a note that its posting is gone.</p>
    </li>
  );
}
