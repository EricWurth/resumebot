// The rows of Prioritization as plain functions (docs/PRD.md 30.6, the owner, 2026-11-17/18: one checklist where each row
// carries a weight toward a role's place in the queue). A row is one sentence with a tick and a weight. This file reads the
// stored document as rows, says each in a sentence, and builds the asks and rows the Add a row forms save. Nothing here saves.

import type { Ask, Group, Profile, ProfileSettings, RequirementsGrade } from "../../api/types/profile";
import { formatCount } from "../../lib/format";
import { newId } from "../../lib/ids";
import { ticked } from "../profile/gateTicks";
import { payWay } from "../profile/payWay";
import { CLASS_WORDS, EMPLOYER_FACTS, GRADE_START, SET_WORDS, factName } from "../profile/profileSpec";
import { ALL_TAB, tabOf } from "../profile/scope";
import { sideOn } from "../profile/scoringTicks";
import { groupsIn, orderKey } from "../profile/setLogic";
import { employerFactSentence } from "./rows";
import { DIALS, dialSays, opFor, reads, type DialSpec } from "./dials";

export type PriorityKind = "fact" | "tiers" | "share" | "required" | "preferred" | "responsibilities" | "any" | "sentence" | "golden" | "stale" | "fresh";

export interface PriorityRow {
  /** What opens in the pane: `required`, `preferred`, `ask:<id>` or `group:<id>`. */
  key: string;
  kind: PriorityKind;
  on: boolean;
  sentence: string;
  /** The weight the row's box edits; none (null) for a row whose weights are several (Tiers, the graded requirements). */
  weight: number | null;
  /** The most the row can earn, for the figure at its start. */
  best: number;
  meta: string;
  ask?: Ask;
  group?: Group;
  dial?: DialSpec;
}

/** The dial a stored ask is, when the page can show it as one: on the dial's fact, with the comparison the page writes, a value
 * the dial holds, and a dial that takes a Prefer. */
export const dialOfAsk = (a: Ask): DialSpec | undefined =>
  a.days != null || a.amount != null || a.from_classes ? undefined : DIALS.find((d) => d.choices.includes("prefer") && a.fact === d.fact && reads(d, a));

const down = (a: Pick<Ask, "above">) => a.above === false || String(a.above) === "false";

/** A posting's age line in words. */
export function ageSentence(a: Pick<Ask, "days" | "above">): string {
  const days = Number(a.days ?? 0);
  return down(a) ? `The posting was posted within the last ${days} ${days === 1 ? "day" : "days"}.` : `The posting is older than ${days} days.`;
}

/** A pay line in words: the likely ask over, under, at least or at most an amount. */
export const paySentence = (a: Pick<Ask, "amount" | "above" | "op">): string =>
  `The likely ask is ${payWay(a)} ${formatCount(Number(a.amount ?? 0))} a year.`;

export function kindOfAsk(a: Ask): PriorityKind {
  if (a.derived === "responsibilities") return "responsibilities";
  if (a.from_classes) return "share";
  if (a.fact != null || a.days != null || a.amount != null) return "fact";
  return "sentence";
}

/** What an ask says as a row: a sentence built from its fields, or, for one only a reader can judge, its own words. */
export function askSentence(a: Ask): string {
  const kind = kindOfAsk(a);
  if (kind === "responsibilities") return "Follows Responsibilities";
  if (kind === "share") {
    const words = CLASS_WORDS[a.from_classes ?? ""] ?? "Counts the required items";
    return `Required items share: ${words[0].toLowerCase()}${words.slice(1)}`;
  }
  const dial = dialOfAsk(a);
  if (dial) return dialSays(dial, typeof a.value === "boolean" ? String(a.value) : (a.value ?? ""));
  if (a.fact != null && a.value !== "" && a.value != null) return employerFactSentence({ fact: a.fact, op: a.op, value: String(a.value) });
  if (a.days != null) return ageSentence(a);
  if (a.amount != null) return paySentence(a);
  return a.says || "A new row";
}

/** The two rows at the top of the list, the queue's age numbers (docs/PRD.md 30.12, the owner, 2026-11-18): a posting found in
 * the first hours gains points, one older than the stale days loses points. Not per role, so every tab shows them; they are
 * always there, so neither is removed. Each ticks on or off, and off counts zero while the numbers stay stored. */
export function queueRows(settings: ProfileSettings): PriorityRow[] {
  return [
    { key: "queue:golden", kind: "golden", on: settings.golden_on !== false, weight: settings.golden_bonus, best: settings.golden_bonus,
      sentence: `A posting found in the last ${settings.golden_hours} ${settings.golden_hours === 1 ? "hour" : "hours"}`, meta: "" },
    { key: "queue:stale", kind: "stale", on: settings.stale_on !== false, weight: settings.stale_penalty, best: -settings.stale_penalty,
      sentence: `A posting older than ${settings.stale_days} ${settings.stale_days === 1 ? "day" : "days"}`, meta: "" },
    // The fresh bonus of the fit order (the owner, 2026-11-21): percent of fit, not points; no tick (0 percent is off).
    { key: "queue:fresh", kind: "fresh", on: true, weight: settings.fresh_bonus, best: settings.fresh_bonus,
      sentence: `A posting no older than ${settings.fresh_days} ${settings.fresh_days === 1 ? "day" : "days"}`, meta: "" },
  ];
}

const gradeOf = (profile: Profile): RequirementsGrade => profile.scoring.grade_requirements ?? GRADE_START;

const grades = (n: number) => (n > 0 ? `+${n}` : String(Math.max(0, n)));

/** The rows of one tab: the two of the Requirements match (All only), then every ask and row, the heaviest first by its saved
 * weight so a row does not move while it is edited. */
export function priorityRows(profile: Profile, tab: string, roleIds: ReadonlySet<string>): PriorityRow[] {
  const scoring = profile.scoring;
  const rows: PriorityRow[] = [];
  if (tab === ALL_TAB) {
    const g = gradeOf(profile);
    rows.push({
      key: "required", kind: "required", on: sideOn(g, "required"), weight: null, best: Math.max(0, g.required_proven, g.required_transferable, g.required_unproven),
      sentence: "Required items are graded", meta: `Proven ${grades(g.required_proven)}, transferable ${grades(g.required_transferable)}, unproven ${grades(g.required_unproven)}`,
    });
    rows.push({
      key: "preferred", kind: "preferred", on: sideOn(g, "preferred"), weight: null, best: Math.max(0, g.preferred_proven_or_transferable, g.preferred_unproven),
      sentence: "Preferred items are graded", meta: `Proven or transferable ${grades(g.preferred_proven_or_transferable)}, unproven ${grades(g.preferred_unproven)}`,
    });
  }
  const items: { key: number; row: PriorityRow }[] = [];
  for (const a of scoring.asks.filter((x) => tabOf(x, roleIds) === tab)) {
    const kind = kindOfAsk(a);
    items.push({
      key: orderKey(a),
      row: {
        key: `ask:${a.id}`, kind, on: ticked(a), sentence: askSentence(a), weight: a.points, best: Math.max(0, a.points),
        meta: [a.points < 0 ? "Earns nothing" : "", a.checked_by === "app" && kind === "sentence" ? "Automatic" : ""].filter(Boolean).join(" · "),
        ask: a, dial: dialOfAsk(a),
      },
    });
  }
  for (const g of groupsIn(scoring.groups ?? [], tab, roleIds)) {
    const first = g.members.find((m) => m.says.trim())?.says ?? SET_WORDS[g.kind].blank;
    const best = g.kind === "best" ? Math.max(0, ...g.members.map((m) => m.points)) : Math.max(0, g.points ?? 0);
    items.push({
      key: orderKey(g),
      row: {
        key: `group:${g.id}`, kind: g.kind === "best" ? "tiers" : "any", on: ticked(g), group: g, best,
        sentence: g.kind === "best" ? tiersSentence(g, first) : `Any of these: ${first}`,
        weight: g.kind === "any" ? (g.points ?? 0) : null,
        meta: `${g.members.length} ${g.kind === "best" ? "levels" : "statements"}${g.kind === "any" && (g.points ?? 0) < 0 ? " · Earns nothing" : ""}`,
      },
    });
  }
  return [...rows, ...items.sort((x, y) => y.key - x.key).map((x) => x.row)];
}

/** What a Tiers row is about: the fact its levels are measured on when they all are one, else its first sentence. */
function tiersSentence(g: Group, first: string): string {
  const facts = new Set(g.members.map((m) => m.fact ?? null));
  const fact = [...facts][0];
  if (facts.size === 1 && fact) {
    const dial = DIALS.find((d) => d.fact === fact && g.members.every((m) => reads(d, m)));
    const name = dial ? dial.label : factName(EMPLOYER_FACTS.find(([v]) => v === fact)?.[1] ?? fact);
    return `Tiers: ${name.toLowerCase()}, the best level met counts once`;
  }
  return `Tiers: ${first}`;
}

/** The kinds of row the Add a row menu offers. The Requirements match rows are always there, and an existing Any of, Required
 * items share and Follows Responsibilities row stays editable; none of those is offered on add. */
export type AddKind = "fact" | "tiers";
export const ADD_KINDS: { key: AddKind; label: string }[] = [
  { key: "fact", label: "Fact: about the employer, the job, its age or its pay" },
  { key: "tiers", label: "Tiers: levels of one fact, the best level met counts once" },
];

/** What a Fact row can be about: the dials that take a Prefer, the employer facts a row can name, a posting's age and the likely
 * ask's pay. */
export const PREFER_DIALS = DIALS.filter((d) => d.choices.includes("prefer"));
export interface FactField {
  key: string;
  label: string;
}
export const FACT_FIELDS: FactField[] = [
  ...PREFER_DIALS.filter((d) => d.side === "employer").map((d) => ({ key: `dial:${d.id}`, label: `${d.label} (pick list)` })),
  ...EMPLOYER_FACTS.map(([v, l]) => ({ key: `emp:${v}`, label: `The employer's ${factName(l).toLowerCase()}` })),
  ...PREFER_DIALS.filter((d) => d.side === "job").map((d) => ({ key: `dial:${d.id}`, label: d.label })),
  { key: "age", label: "The posting's age" },
  { key: "pay", label: "The likely ask (pay)" },
];

export interface NewFact {
  field: string;
  /** A dial's value (a number, or the picks joined with commas), an employer fact's value, a posting's age in days or a pay amount. */
  value: string | number;
  op: string;
  /** The way an age or a pay goes: older than and over (true), or within the last and under (false). */
  above: boolean;
  weight: number | "";
}

/** Whether a new Fact row says enough to be stored: a field, a value and a whole weight from 1. */
export function factComplete(f: NewFact): boolean {
  if (!f.field || f.weight === "" || !Number.isInteger(f.weight) || f.weight < 1) return false;
  if (f.field.startsWith("dial:")) {
    const dial = DIALS.find((d) => d.id === f.field.slice(5));
    if (!dial) return false;
    return dial.kind === "number" ? f.value !== "" && Number.isFinite(Number(f.value)) && Number(f.value) >= 0 : String(f.value).split(",").some((v) => v.trim());
  }
  if (f.field.startsWith("emp:")) return String(f.value).trim() !== "";
  if (f.field === "age") return f.value !== "" && Number.isInteger(Number(f.value)) && Number(f.value) >= (f.above ? 0 : 1);
  return f.field === "pay" && f.value !== "" && Number.isFinite(Number(f.value)) && Number(f.value) >= 0;
}

/** The ask a complete Fact row saves: decided by the app, from the row's fields, ticked. */
export function factAsk(f: NewFact, taken: readonly { id: string }[], roles: string[]): Ask {
  const roleName = roles.length ? `-${roles[0]}` : "";
  const points = Number(f.weight);
  if (f.field.startsWith("dial:")) {
    const dial = DIALS.find((d) => d.id === f.field.slice(5)) as DialSpec;
    const value = dial.kind === "number" ? Number(f.value) : String(f.value);
    return {
      id: newId({ name: `dial-${dial.id}${roleName}` }, taken), section: dial.side === "job" ? "posting" : "company", says: dialSays(dial, value),
      points, checked_by: "app", fact: dial.fact, op: opFor(dial), value, roles, on: true,
    };
  }
  if (f.field.startsWith("emp:")) {
    const fact = f.field.slice(4);
    const value = String(f.value).trim();
    return {
      id: newId({ name: `employer-${fact}${roleName}` }, taken), section: "company", says: employerFactSentence({ fact, op: f.op, value }),
      points, checked_by: "app", fact, op: f.op, value, roles, on: true,
    };
  }
  if (f.field === "age") {
    const ask: Ask = { id: newId({ name: `posting-age${roleName}` }, taken), section: "posting", says: "", points, checked_by: "app", days: Number(f.value), above: f.above, roles, on: true };
    return { ...ask, says: ageSentence(ask) };
  }
  const ask: Ask = { id: newId({ name: `likely-ask${roleName}` }, taken), section: "compensation", says: "", points, checked_by: "app", amount: Number(f.value), above: f.above, roles, on: true };
  return { ...ask, says: paySentence(ask) };
}

export interface Level {
  threshold: string | number;
  weight: number | "";
}

/** The facts a Tiers row can be measured on: the numbers an employer record holds, and the dials that take a Prefer and are a number. */
export const TIER_FIELDS: FactField[] = [
  ...["employees", "years_since_founded", "years_since_layoff"].map((v) => ({ key: `emp:${v}`, label: `The employer's ${factName(EMPLOYER_FACTS.find(([x]) => x === v)?.[1] ?? v).toLowerCase()}` })),
  ...PREFER_DIALS.filter((d) => d.kind === "number").map((d) => ({ key: `dial:${d.id}`, label: d.label })),
];

/** A level's comparison: more is better for an employer's number, and each number dial reads toward what the owner wants. */
const tierOp = (field: string) => (field.startsWith("dial:") ? opFor(DIALS.find((d) => d.id === field.slice(5)) as DialSpec) : ">=");

/** Whether a new Tiers row says enough to be stored: a fact and two or more levels, each with a number and a whole weight from 1. */
export const tiersComplete = (field: string, levels: Level[]): boolean =>
  field !== "" &&
  levels.length >= 2 &&
  levels.every((l) => l.threshold !== "" && Number.isFinite(Number(l.threshold)) && Number(l.threshold) >= 0 && l.weight !== "" && Number.isInteger(l.weight) && l.weight >= 1);

/** The row a complete Tiers form saves: one level per statement, the best first (the highest number of an employer's, the
 * tightest of a dial's), each decided by the app and worth its own weight. */
export function tiersGroup(field: string, levels: Level[], taken: readonly { id: string }[], roles: string[]): Group {
  const op = tierOp(field);
  const roleName = roles.length ? `-${roles[0]}` : "";
  const dial = field.startsWith("dial:") ? (DIALS.find((d) => d.id === field.slice(5)) as DialSpec) : undefined;
  const fact = dial ? dial.fact : field.slice(4);
  const section = dial?.side === "job" ? "posting" : "company";
  const ordered = [...levels].sort((a, b) => (op === ">=" ? Number(b.threshold) - Number(a.threshold) : Number(a.threshold) - Number(b.threshold)));
  const id = newId({ name: `tiers-${dial ? dial.id : fact}${roleName}` }, taken);
  const used: { id: string }[] = [...taken, { id }];
  const members: Ask[] = ordered.map((l, i) => {
    const value = Number(l.threshold);
    const mid = newId({ name: `${id}-${i + 1}` }, used);
    used.push({ id: mid });
    return {
      id: mid, section, says: dial ? dialSays(dial, value) : employerFactSentence({ fact, op, value: String(value) }), points: Number(l.weight),
      checked_by: "app", fact, op, value, roles, on: true,
    };
  });
  return { id, kind: "best", section, roles, points: 0, members, on: true };
}

/** What one point of a row's weight is worth in queue points when every answer is known (docs/PRD.md 30.12): the rows share
 * (1 - w) of the 100, and R, the most the tab's ticked rows can earn together (a tier group counting its best level), is that
 * share's whole. The graded requirements rows and the two age rows are not in R. Null when no ticked row can earn anything. */
export function pointWorth(rows: readonly PriorityRow[], matchWeight: number): number | null {
  const most = rows.filter((r) => r.on && (r.ask || r.group)).reduce((sum, r) => sum + Math.max(0, r.best), 0);
  return most > 0 ? (100 * (1 - matchWeight)) / most : null;
}

/** A worth in queue points: whole numbers from 10 up, one decimal below 10 (a whole one without its ".0"). */
export function worthNumber(n: number): string {
  if (n >= 10) return String(Math.round(n));
  const t = n.toFixed(1);
  return t.endsWith(".0") ? t.slice(0, -2) : t;
}

/** The part of a row's meta line that says what it is worth: its weight and its rough queue worth, a tier group its best
 * level's, the graded requirements rows that they count in the fit. Empty for the age rows, an unticked row and a row that
 * earns nothing. */
export function worthSays(r: PriorityRow, perPoint: number | null): string {
  if (r.kind === "required" || r.kind === "preferred") return "counts in the fit, not the queue order";
  if (!r.on || (!r.ask && !r.group) || perPoint === null || r.best <= 0) return "";
  const worth = `about ${worthNumber(r.best * perPoint)} of 100`;
  return r.kind === "tiers" ? `best level ${signedWeight(r.best)} · ${worth}` : `${signedWeight(r.best)} · ${worth}`;
}

const signedWeight = (n: number) => (n > 0 ? `+${n}` : String(n));
