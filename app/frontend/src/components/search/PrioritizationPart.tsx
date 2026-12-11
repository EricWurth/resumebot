// Prioritization (docs/PRD.md 30.6, the owner, 2026-11-17/18): one checklist of rows, each with a tick and a weight toward a
// role's place in the queue. The match line is the list's first item and the pane's first sheet: one slider between what the
// requirements match counts and what the rows below count, saved when let go (it ranks every role again, so the pane says
// Re-ranking until the stream says the new version landed). Each row is one sentence with its tick and Edit; its weight (a whole
// number from 0) and its Remove are in the opened row's pane (the owner, 2026-11-18). Add a row opens a menu of the kinds of row. A tick toggles in place; the
// pane edits the open row, saving as it goes, and a new row is a form whose Save is enabled only when it is complete.
// Everything comes from the search store.

import { useState } from "react";
import type { Ask, Group, Profile, ProfileSettings, Scoring } from "../../api/types/profile";
import { useSearch, useSearchStore } from "../../state/searchStore";
import { ListHead, Menu, Pane, PaneHead, Row, Sheet, Slider } from "../focus/parts";
import AskDecidedBy, { LayoffWindowContext } from "../profile/AskDecidedBy";
import AskVerify from "../profile/AskVerify";
import { AskFacts, Tick } from "../profile/EditParts";
import GradeRequirements from "../profile/GradeRequirements";
import { GRADE_START, MATCH_WEIGHT_START } from "../profile/profileSpec";
import { ALL_TAB, roleLabel, rolesFor } from "../profile/scope";
import { withSide } from "../profile/scoringTicks";
import { AnyOfRow, FirstMatchRow } from "../profile/ScoringSets";
import { idsOf, tidy } from "../profile/setLogic";
import GrowingText from "../primitives/GrowingText";
import { EARNS_NOTHING } from "../../lib/asks";
import { Draft, HistorySheet, SaveHead, ScopeControl } from "./common";
import { dialComplete, dialSays } from "./dials";
import { CommitInput, DialValue } from "./HardRowForms";
import { ADD_KINDS, askSentence, pointWorth, priorityRows, queueRows, worthSays, type AddKind, type PriorityRow } from "./priorityRows";
import { NewPriorityForm, WeightBox } from "./PriorityForms";
import type { PartProps } from "./SearchScreen";

const signed = (n: number) => (n > 0 ? `+${n}` : String(n));

/** A row's best weight at its start: green for a plus, plain for none. A line saved with a weight below 0 earns 0 (docs/PRD.md 30.10). */
function Points({ n }: { n: number }) {
  return (
    <span className={`fi-fit fi-ss-points${n > 0 ? " is-plus" : " is-none"}`} aria-hidden="true">
      {signed(Math.max(0, n))}
    </span>
  );
}

/** A row of the owner's own can be removed; the two requirement rows and the two queue rows cannot. */
const isRemovable = (r: PriorityRow) => r.kind !== "required" && r.kind !== "preferred" && r.kind !== "golden" && r.kind !== "stale" && r.kind !== "fresh";

export default function PrioritizationPart({ open, onOpen, narrow }: PartProps) {
  const store = useSearchStore();
  const profile = useSearch((s) => s.profile) as Profile;
  const reranking = useSearch((s) => s.reranking);
  const [scope, setScope] = useState(ALL_TAB);

  const scoring = profile.scoring;
  const roles = (profile.criteria?.target_roles ?? []).map((r) => ({ id: r.id, name: r.name ?? "" }));
  const roleIds = new Set(roles.map((r) => r.id));
  const tab = roleIds.has(scope) ? scope : ALL_TAB;
  const asks = scoring.asks;
  const groups = scoring.groups ?? [];
  const weight = scoring.match_weight ?? MATCH_WEIGHT_START;
  const can = Math.round(weight * 100);
  const rows = priorityRows(profile, tab, roleIds);
  const settings = profile.settings as ProfileSettings | undefined;
  const queue = settings ? queueRows(settings) : [];
  const allRows = [...queue, ...rows];

  /** Saves the asks and rows (a line with no sentence dropped, a row left with one statement an ask), and what else changed. */
  const save = (nextAsks: Ask[], nextGroups: Group[], extra: Partial<Scoring> = {}, typed: string | null = null) => {
    const sent = tidy(nextAsks, nextGroups);
    const doc: Scoring = { ...scoring, ...extra, asks: sent.asks };
    if (scoring.groups !== undefined || sent.groups.length > 0) doc.groups = sent.groups;
    return store.edit("scoring", doc, typed);
  };
  const saveAsk = (next: Ask, typed: string | null = null) => save(asks.map((a) => (a.id === next.id ? next : a)), groups, {}, typed);
  const saveGroup = (next: Group) => save(asks, groups.map((g) => (g.id === next.id ? next : g)));
  const saveGrade = (next: NonNullable<Scoring["grade_requirements"]>) => store.edit("scoring", { ...scoring, grade_requirements: next });

  const grade = scoring.grade_requirements ?? GRADE_START;

  const openKey = open ?? (narrow ? null : "weight");
  const adding = openKey?.startsWith("new:") ? (openKey.slice(4) as AddKind) : null;
  const row = allRows.find((r) => r.key === openKey);

  const saveQueue = (change: Partial<ProfileSettings>) => {
    if (settings) void store.edit("settings", { ...settings, ...change });
  };
  const tickRow = (r: PriorityRow, on: boolean) => {
    if (r.kind === "golden") saveQueue({ golden_on: on });
    else if (r.kind === "stale") saveQueue({ stale_on: on });
    else if (r.kind === "required" || r.kind === "preferred") void saveGrade(withSide(grade, r.kind, on));
    else if (r.ask) void saveAsk({ ...r.ask, on });
    else if (r.group) void saveGroup({ ...r.group, on });
  };
  const weighRow = (r: PriorityRow, points: number) => {
    if (r.ask) void saveAsk({ ...r.ask, points });
    else if (r.group) void saveGroup({ ...r.group, points });
  };
  const removeRow = (r: PriorityRow) => {
    if (r.ask) void save(asks.filter((x) => x.id !== r.ask?.id), groups);
    else if (r.group) void save(asks, groups.filter((x) => x.id !== r.group?.id));
    if (openKey === r.key) onOpen(null);
  };

  const label = adding
    ? "Add a row"
    : row
      ? row.sentence
      : openKey === "weight"
        ? "Requirements match"
        : "Prioritization";
  const own = rows.filter((r) => r.ask || r.group).length;

  const perPoint = pointWorth(rows, weight);
  const rowsOf = (list: PriorityRow[]) =>
    list.map((r) => {
        const metaText = [r.meta, worthSays(r, perPoint)].filter(Boolean).join(" · ");
        return (
          <Row
            key={r.key}
            title={r.sentence}
            meta={metaText ? <span className="fi-ss-meta-whole">{metaText}</span> : undefined}
            lead={r.kind === "stale" ? <span className="fi-fit fi-ss-points is-none" aria-hidden="true">{`-${-r.best}`}</span> : <Points n={r.best} />}
            current={openKey === r.key}
            onOpen={() => onOpen(r.key)}
            end={
              <>
                {r.kind !== "fresh" && <Tick label={`On: ${r.sentence}`} checked={r.on} onChange={(on) => tickRow(r, on)} text="" />}
                <button type="button" className="fi-link" aria-label={`Edit ${r.sentence}`} onClick={() => onOpen(r.key)}>
                  Edit
                </button>
              </>
            }
          />
        );
      });

  return (
    <LayoffWindowContext.Provider value={settings?.layoff_window_days}>
      <section className="fi-list" aria-label="Prioritization">
        <ListHead
          title="Prioritization"
          action={<Menu label="Add a row" heading="What kind of row?" items={ADD_KINDS} onPick={(key) => onOpen(`new:${key}`)} />}
        >
          {roles.length > 0 && <ScopeControl roles={roles} scope={tab} onScope={setScope} />}
          <p className="fi-ss-quiet">Roles not yet read are ordered by the first quick rank.</p>
          <p className="fi-ss-quiet">Worth assumes every answer is known; a role with unknown answers weighs its known rows more.</p>
        </ListHead>
        <ul className="fi-rows">
          {rowsOf(queue)}
          <Row
            title={`Requirements match counts ${can}% of a role's place; the rows below count the rest.`}
            lead={<span className="fi-fit" aria-hidden="true">{can}</span>}
            current={openKey === "weight"}
            onOpen={() => onOpen("weight")}
          />
          {rowsOf(rows)}
          <li className="fi-ss-foot">
            <HistorySheet part="scoring" />
          </li>
        </ul>
        {own === 0 && <p className="fi-pane-note">Add your first row.</p>}
      </section>
      {(!narrow || open) && (
        <Pane openKey={`${tab}-${openKey ?? "none"}`} label={label} backLabel="Prioritization" onBack={() => onOpen(null)}>
          <PaneHead
            title={label}
            meta={[!openKey || ["weight", "required", "preferred", "queue:golden", "queue:stale", "queue:fresh"].includes(openKey) ? null : tab === ALL_TAB ? "Every role" : roleLabel(roles.find((r) => r.id === tab)?.name)]}
            aside={
              <>
                {!adding && row && isRemovable(row) && (
                  <button type="button" className="fi-link is-danger" aria-label={`Remove ${row.sentence}`} onClick={() => removeRow(row)}>
                    Remove
                  </button>
                )}
                <SaveHead parts={row?.kind === "golden" || row?.kind === "stale" || row?.kind === "fresh" ? ["settings"] : ["scoring"]} />
              </>
            }
          />
          {openKey === "weight" && (
            <Sheet>
              <Slider
                label="How much the requirements match counts toward a role's place, against the rows below"
                value={can}
                min={0}
                max={100}
                step={5}
                ends={(v) => [`Requirements match ${v}%`, `Rows below ${100 - v}%`]}
                valueText={(v) => `Requirements match ${v}%, the rows below ${100 - v}%`}
                onCommit={(v) => void store.setMatchWeight(v / 100)}
              />
              {reranking && (
                <p className="fi-ss-quiet" role="status">
                  Re-ranking every role…
                </p>
              )}
            </Sheet>
          )}
          {adding && (
            <Sheet>
              <NewPriorityForm
                kind={adding}
                taken={idsOf(asks, groups)}
                roles={rolesFor(tab)}
                onFact={(ask) => {
                  void save([...asks, ask], groups, {}, ask.says);
                  onOpen(`ask:${ask.id}`);
                }}
                onTiers={(group) => {
                  void save(asks, [...groups, group]);
                  onOpen(`group:${group.id}`);
                }}
                onCancel={() => onOpen(null)}
              />
            </Sheet>
          )}
          {!adding && (row?.kind === "required" || row?.kind === "preferred") && (
            <Sheet>
              <Draft value={grade} onSave={saveGrade}>
                {(g, change) => <GradeRequirements grade={g} side={row.kind as "required" | "preferred"} onChange={change} />}
              </Draft>
            </Sheet>
          )}
          {!adding && row?.ask && row.weight !== null && (
            <Sheet>
              <div className="fi-field">
                <span>Weight (a whole number from 0, saved when you leave the box)</span>
                <WeightBox value={row.weight} label={`Weight for ${row.sentence}`} onCommit={(n) => weighRow(row, n)} />
              </div>
            </Sheet>
          )}
          {!adding && row?.ask && row.dial && (
            <Sheet>
              <DialValue
                dial={row.dial}
                value={row.dial.kind === "number" ? Number(row.ask.value) : String(row.ask.value ?? "")}
                except=""
                onChange={(value) => {
                  const dial = row.dial;
                  const ask = row.ask;
                  if (!dial || !ask || !dialComplete(dial, value)) return;
                  void saveAsk({ ...ask, value, says: dialSays(dial, value) });
                }}
              />
            </Sheet>
          )}
          {!adding && row?.ask && !row.dial && (row.kind === "fact" || row.kind === "share") && (
            <Sheet>
              <Draft value={row.ask} onSave={(next) => void saveAsk(row.kind === "fact" ? { ...next, says: askSentence(next) } : next)}>
                {(a, change) => <AskFacts ask={a} name={askSentence(a)} onChange={change} />}
              </Draft>
            </Sheet>
          )}
          {!adding && row?.ask && (row.kind === "sentence" || row.kind === "responsibilities") && (
            <Sheet>
              <Draft value={row.ask} onSave={(next) => void saveAsk(next, next.says)}>
                {(a, change) => <AskEditor ask={a} onChange={change} />}
              </Draft>
            </Sheet>
          )}
          {!adding && row?.group && (
            <Sheet>
              <Draft value={row.group} onSave={saveGroup}>
                {(g, change) => <GroupEditor group={g} taken={idsOf(asks, groups)} onChange={change} />}
              </Draft>
            </Sheet>
          )}
          {!adding && (row?.kind === "golden" || row?.kind === "stale" || row?.kind === "fresh") && settings && (
            <Sheet>
              <QueueSentence kind={row.kind} settings={settings} onChange={saveQueue} />
            </Sheet>
          )}
          {!openKey && <p className="fi-pane-note">Pick a row to see it here.</p>}
        </Pane>
      )}
    </LayoffWindowContext.Provider>
  );
}

/** One row only a reader can judge: its sentence, its Verify line and who decides it. Its weight is the first sheet of the pane. */
function AskEditor({ ask, onChange }: { ask: Ask; onChange: (next: Ask) => void }) {
  const name = ask.says || "a new row";
  return (
    <div className="fi-ss-ask">
      <GrowingText
        className="fi-input"
        aria-label="The row, one sentence about a posting"
        placeholder="For example: The role manages a team"
        oneLine
        value={ask.says}
        onText={(says) => onChange({ ...ask, says })}
      />
      {ask.points < 0 && <p className="fi-ss-quiet" role="note">{EARNS_NOTHING}</p>}
      <AskVerify ask={ask} name={name} onChange={onChange} />
      <AskDecidedBy ask={ask} name={name} onChange={onChange} />
      <AskFacts ask={ask} name={name} onChange={onChange} />
    </div>
  );
}

/** A Tiers or an Any of row, edited whole. */
function GroupEditor({ group, taken, onChange }: { group: Group; taken: { id: string }[]; onChange: (next: Group) => void }) {
  const Editor = group.kind === "best" ? FirstMatchRow : AnyOfRow;
  return (
    <ul className="fi-ss-gate">
      <li>
        <Editor group={group} focus={null} taken={taken} onChange={onChange} />
      </li>
    </ul>
  );
}

/** The Edit of a queue row: its one sentence with its two numbers, each saved as the box is left (one save for an edit). */
function QueueSentence({ kind, settings, onChange }: { kind: "golden" | "stale" | "fresh"; settings: ProfileSettings; onChange: (change: Partial<ProfileSettings>) => void }) {
  const golden = kind === "golden";
  if (kind === "fresh") return <FreshSentence settings={settings} onChange={onChange} />;
  const span = golden
    ? { name: "golden_hours" as const, label: "Hours a posting is new", low: 0, high: 8760, unit: "hours" }
    : { name: "stale_days" as const, label: "Days before a posting is stale", low: 1, high: 3650, unit: "days" };
  const points = golden
    ? { name: "golden_bonus" as const, label: "Points a new posting gains", verb: "gains" }
    : { name: "stale_penalty" as const, label: "Points a stale posting loses", verb: "loses" };
  const box = (name: "golden_hours" | "stale_days" | "golden_bonus" | "stale_penalty", label: string, low: number, high: number) => (
    <CommitInput
      type="number"
      min={low}
      max={high}
      className="fi-input fi-ss-pts"
      aria-label={label}
      value={settings[name]}
      onCommit={(text) => {
        const v = Math.trunc(Number(text));
        if (text !== "" && Number.isFinite(v) && v >= low && v <= high && v !== settings[name]) onChange({ [name]: v });
      }}
    />
  );
  return (
    <div className="fi-field">
      <span>
        {golden ? "A posting is new for" : "A posting is stale after"} {box(span.name, span.label, span.low, span.high)} {span.unit} and {points.verb}{" "}
        {box(points.name, points.label, 0, 100)}
      </span>
      <p className="fi-note">
        {golden
          ? "A new posting also wears the gold edge on its card. 0 hours turns the boost off."
          : "Counted from when the posting was posted, else from when the app found it. A fresher role within that many points sorts above it."}
      </p>
    </div>
  );
}

/** The Edit of the fresh row: how many days a posting counts as fresh and the percent of fit it gains, saved as each box is left. */
function FreshSentence({ settings, onChange }: { settings: ProfileSettings; onChange: (change: Partial<ProfileSettings>) => void }) {
  const box = (name: "fresh_days" | "fresh_bonus", label: string, low: number) => (
    <CommitInput
      type="number"
      min={low}
      className="fi-input fi-ss-pts"
      aria-label={label}
      value={settings[name]}
      onCommit={(text) => {
        const v = Math.trunc(Number(text));
        if (text !== "" && Number.isFinite(v) && v >= low && v !== settings[name]) onChange({ [name]: v });
      }}
    />
  );
  return (
    <div className="fi-field">
      <span>
        A posting is fresh for {box("fresh_days", "Days a posting is fresh", 1)} days and gains {box("fresh_bonus", "Percent a fresh posting gains", 0)} percent
      </span>
      <p className="fi-note">
        Added to a role&apos;s fit percent when the queue is ordered, so a fresh role can outrank a stale one a few percent higher. Counted from when the posting was posted, else from when the app found it. 0 percent turns the boost off.
      </p>
    </div>
  );
}
