// The rows of Hard pass as plain functions (docs/PRD.md 30.4, the owner, 2026-11-17/18: "a role is stopped when any ticked
// row fails"). A row is one sentence built from a field, a condition and a value, with a tick. This file reads the stored
// document as rows, says each in a sentence, and builds the lines the Add a gate and Add a row forms save. Nothing here saves.

import type { Gate, GateSet, PayAgainst, Profile, RoleGates } from "../../api/types/profile";
import { formatCount } from "../../lib/format";
import { ticked } from "../profile/gateTicks";
import { linesIn, scopeView } from "../profile/gateScopes";
import { CLASS_NAMES, EMPLOYER_FACTS, FACT_OPS, factName, locationSays } from "../profile/profileSpec";
import { ALL_TAB } from "../profile/scope";
import { dialOfGate, dialSays, type DialSpec } from "./dials";

export type RowKind = "place" | "pay" | "employers" | "limit" | "employer_fact" | "job_fact" | "share" | "sentence" | "age" | "terms";

export interface HardRow {
  /** What opens in the pane: `place`, `pay`, `employers`, `limit` or `gate:<id>`. */
  key: string;
  kind: RowKind;
  on: boolean;
  sentence: string;
  /** The id a stop keeps for the row, which the counts are keyed by; none: the row has no count. */
  stopId: string | null;
  /** Whether the row can be removed (the Employers and limit rows are ticked, never removed). */
  removable: boolean;
  /** When the app checks the row (`STAGES`), which the list is grouped by. */
  stage: StageId;
  gate?: Gate;
  /** The dial the line is, when the page edits it with the dial's own value box. */
  dial?: DialSpec;
}

/** The id a stop keeps for a structured line: All's own, or a role's with the role after a colon. */
export const lineId = (line: "location" | "compensation", scope: string) => (scope === ALL_TAB ? line : `${line}:${scope}`);

export const AGAINST: [PayAgainst, string][] = [
  ["minimum", "the posted minimum"],
  ["maximum", "the posted maximum"],
  ["ask", "the estimated ask"],
];

/** The Required items share row in words: the class and the percent it fails at. */
export function shareSentence(g: Pick<Gate, "from_classes" | "share">): string {
  if (!g.from_classes || !g.share) return "";
  if (g.from_classes === "PT") return `Fails when fewer than ${g.share}% of the required items in the posting are ${CLASS_NAMES.PT}.`;
  return `Fails when ${g.share}% or more of the required items in the posting are ${CLASS_NAMES[g.from_classes] ?? g.from_classes}.`;
}

const opWords = (op: string | null | undefined) => FACT_OPS.find(([v]) => v === op)?.[1] ?? op ?? "is";

/** An employer fact line in words: "The employer's ownership is not pe." */
export function employerFactSentence(g: Pick<Gate, "fact" | "op" | "value">): string {
  const name = factName(EMPLOYER_FACTS.find(([v]) => v === g.fact)?.[1] ?? g.fact ?? "fact").toLowerCase();
  return `The employer's ${name} ${opWords(g.op)} ${String(g.value ?? "")}`.trim() + ".";
}

const PART_WORDS: Record<string, string> = {
  description: "posting", responsibilities: "responsibilities", qualifications: "qualifications", preferred: "preferred qualifications",
  compensation: "benefits and compensation",
};

/** A terms gate in words, as the server says it, for the moment before the server has (a new row not yet saved back). */
export function termsSentence(g: Pick<Gate, "part" | "terms" | "claude_check">): string {
  const name = PART_WORDS[g.part ?? "description"] ?? "posting";
  const terms = g.terms ?? [];
  if (terms.length === 0) return `Search the ${name}: no terms listed yet.`;
  return `Stop when the ${name} has any of: ${terms.join(", ")}.${g.claude_check ? " A Claude check reads the matching sentences first." : ""}`;
}

/** The line a row of `other` says: what the owner wrote, or what the page builds from its fields. */
export function gateSentence(g: Gate, says: string): string {
  const dial = dialOfGate(g);
  if (dial) return dialSays(dial, typeof g.value === "boolean" ? String(g.value) : (g.value ?? ""), g.except_words ?? "");
  if (g.kind === "posting_terms") return says || termsSentence(g);
  if (g.kind === "rule") return g.from_classes && g.share ? shareSentence(g) : g.text || "A new sentence";
  if (g.kind === "employer_fact") return g.fact && g.value !== "" && g.value != null ? employerFactSentence(g) : says || g.text || "A new employer fact";
  return says || g.text || "A row";
}

const kindOf = (g: Gate): RowKind =>
  g.kind === "posting_terms" ? "terms" : g.kind === "posting_age" ? "age" : g.kind === "job_fact" ? "job_fact" : g.kind === "employer_fact" ? "employer_fact" : g.from_classes && g.share ? "share" : "sentence";

/** The limit row's sentence, with the owner's number. */
export const limitSentence = (count: number) => `At most ${count} open application${count === 1 ? "" : "s"} at one employer`;

/** Whether a tab's work location is a row: some way of working is accepted. */
export const hasPlace = (view: RoleGates) => view.location.remote.on || view.location.hybrid.on || view.location.in_person.on;

/** Whether a tab's lowest pay is a row: an amount is set. */
export const hasPay = (view: RoleGates) => view.compensation.amount !== null && view.compensation.amount !== undefined;

/** The four stages Hard pass is grouped by, in the order the app checks a row (docs/PRD.md 30.12; the server's
 * `gate_words.STAGES`): the reason a role shows follows them, then the row. */
export const STAGES = [
  ["found", "When the job is found"],
  ["read", "When the posting is read"],
  ["researched", "After the employer is researched or the role analysed"],
  ["always", "All the time"],
] as const;
export type StageId = (typeof STAGES)[number][0];
export const stageName = (id: StageId) => STAGES.find(([v]) => v === id)?.[1] ?? id;

/** The facts of a posting a job dial reads that arrive with the job itself; every other job fact is read from the text. */
const FOUND_JOB_FACTS = new Set(["title", "employer_named", "distance_miles", "posted_days", "pay_top", "work_mode"]);

/** The stage an owner's row is checked in, by what it is: a posting's age and the job facts that arrive with the job when
 * it is found; a terms gate, the other job facts and a sentence when the posting is read; an employer fact and the share of
 * required items after research. (A sentence the analyst answers is stopped after research; the page cannot know which, so
 * it lists a sentence with the reader's.) */
const stageOfGate = (g: Gate): StageId =>
  g.kind === "posting_age" ? "found"
  : g.kind === "job_fact" ? (FOUND_JOB_FACTS.has(g.fact ?? "") ? "found" : "read")
  : g.kind === "employer_fact" || (g.kind === "rule" && g.from_classes && g.share) ? "researched"
  : "read";

/** The five text parts a terms gate can search, with the words the form and the pane say them in: Description is the whole
 * posting. */
export type TermsPart = NonNullable<Gate["part"]>;
export const TERMS_PARTS: [TermsPart, string][] = [
  ["description", "Description (the whole posting)"],
  ["responsibilities", "Responsibilities"],
  ["qualifications", "Qualifications"],
  ["preferred", "Preferred"],
  ["compensation", "Benefits / Compensation"],
];

/** The rows of one tab, grouped by when the app checks them (`STAGES`), and in a stage in the order they are tried: Employers you
 * pass, then the work location, then the lowest pay, then the owner's lines as they are listed; the open-applications limit
 * (All only) is alone in All the time. */
export function hardRows(profile: Profile, gates: GateSet, tab: string, roleIds: ReadonlySet<string>): HardRow[] {
  const view = scopeView(gates, tab);
  const rows: HardRow[] = [];
  if (tab === ALL_TAB) {
    rows.push({ key: "employers", kind: "employers", on: gates.employers_on !== false, sentence: "Employers you pass are stopped", stopId: "employer", removable: false, stage: "found" });
    rows.push({ key: "limit", kind: "limit", on: gates.employer_limit, sentence: limitSentence(gates.employer_limit_count), stopId: null, removable: false, stage: "always" });
  }
  if (hasPlace(view)) rows.push({ key: "place", kind: "place", on: ticked(view.location), sentence: locationSays(view.location), stopId: lineId("location", tab), removable: true, stage: "found" });
  if (hasPay(view)) {
    const against = AGAINST.find(([v]) => v === view.compensation.against)?.[1] ?? "";
    rows.push({
      key: "pay", kind: "pay", on: ticked(view.compensation),
      sentence: `Pay at least ${formatCount(view.compensation.amount ?? 0)} a year${against ? `, by ${against}` : ""}`,
      stopId: lineId("compensation", tab), removable: true, stage: "found",
    });
  }
  for (const g of linesIn(gates, tab, roleIds)) {
    rows.push({
      key: `gate:${g.id}`, kind: kindOf(g), on: ticked(g), sentence: gateSentence(g, profile.says.gates.other[g.id] ?? ""),
      stopId: g.id, removable: true, stage: stageOfGate(g), gate: g, dial: dialOfGate(g),
    });
  }
  // Grouped by stage in the order the app checks, which is the order a role's reason follows (the app's own rows first in a
  // stage, then the owner's as they are listed). The sort is stable.
  const order = STAGES.map(([id]) => id);
  return rows.sort((a, b) => order.indexOf(a.stage) - order.indexOf(b.stage));
}

/** The kinds of row the Add a row menu offers on a tab, and in what words. A kind the tab has already (a work location, a
 * lowest pay: each is one row) is not offered. The Employers and limit rows are always there, so they are never offered. */
export type AddKind = "place" | "pay" | "employer_fact" | "job_fact" | "share" | "terms";
export function addKinds(view: RoleGates): { key: AddKind; label: string }[] {
  const kinds: { key: AddKind; label: string }[] = [];
  if (!hasPlace(view)) kinds.push({ key: "place", label: "Place: where the work happens" });
  if (!hasPay(view)) kinds.push({ key: "pay", label: "Pay: the lowest you accept" });
  kinds.push({ key: "employer_fact", label: "Employer fact" }, { key: "job_fact", label: "Job fact" }, { key: "share", label: "Required items share" }, { key: "terms", label: "Terms in a part of the posting" });
  return kinds;
}

/** What a new Required items share line says about itself (its stored text, a sentence built from its two fields). */
export function shareGate(id: string, from: NonNullable<Gate["from_classes"]>, share: number, roles: string[]): Gate {
  return { id, kind: "rule", section: "qualifications", text: shareSentence({ from_classes: from, share }), from_classes: from, share, roles, on: true };
}

/** A new terms gate: it stops a role when the part of its posting has any of the terms; its section is the part. */
export function termsGate(id: string, part: TermsPart, terms: string[], claudeCheck: boolean, roles: string[]): Gate {
  return { id, kind: "posting_terms", section: part, text: "", part, terms, claude_check: claudeCheck, roles, on: true };
}

/** The terms a box holds: the words between commas, each once. */
export const termsOf = (text: string): string[] => [...new Set(text.split(",").map((t) => t.trim()).filter(Boolean))];
