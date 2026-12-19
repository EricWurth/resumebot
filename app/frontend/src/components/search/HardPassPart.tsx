// Hard pass (docs/PRD.md 30.4, the owner, 2026-11-17/18): one checklist of rows. A role is stopped when it fails any row that
// is ticked, and that row is its reason. The scope (every role, or one target role) is the list head's control; each row is
// one sentence with its tick, how many it stopped and Edit (Remove is in the opened row's pane, the owner, 2026-11-18), and Add a gate opens a menu of the kinds of gate. A tick
// toggles in place; the pane edits the open row, saving as it goes (one change, one save), and a new row is a form whose
// Save is enabled only when it is complete. Everything comes from the search store.

import { Fragment, useEffect, useState } from "react";
import type { Employer } from "../../api/types/employers";
import type { CompMethod, Gate, GateSet, Profile, RoleGates } from "../../api/types/profile";
import { formatCount } from "../../lib/format";
import { routeFor, serializeRoute } from "../../lib/route";
import { useSearch, useSearchStore } from "../../state/searchStore";
import { ListHead, Menu, Pane, PaneHead, Row, Sheet, Switch } from "../focus/parts";
import AskMethod from "../profile/AskMethod";
import { problemsOf } from "../profile/askMethodNumbers";
import { Tick } from "../profile/EditParts";
import { GateLine } from "../profile/GateLine";
import { compOf, gatesOf, scopeView, tidyGates, withScope } from "../profile/gateScopes";
import { ticked } from "../profile/gateTicks";
import { ALL_TAB, roleLabel } from "../profile/scope";
import { WAYS, WayRow } from "../profile/WayRow";
import { Draft, HistorySheet, SaveHead, ScopeControl } from "./common";
import { dialGate } from "./dials";
import { DialValue, NewRowForm, ShareFields, TermsFields, type NewRow } from "./HardRowForms";
import { LIMIT_WARNING } from "./limitWarning";
import { AGAINST, addKinds, hardRows, limitSentence, stageName, shareSentence, type AddKind, type HardRow } from "./rows";
import { AssumedWayField, CurrencyField, PostingGoneSwitch } from "./HardSettings";
import SearchFrom from "./SearchFrom";
import type { PartProps } from "./SearchScreen";

const stoppedWords = (n: number | undefined) => (n ? `Stopped ${formatCount(n)}` : "Stopped none");

export default function HardPassPart({ open, onOpen, narrow }: PartProps) {
  const store = useSearchStore();
  const profile = useSearch((s) => s.profile) as Profile;
  const stopped = useSearch((s) => s.stopped);
  const [scope, setScope] = useState(ALL_TAB);
  // The warning before the limit on open applications is turned off.
  const [warning, setWarning] = useState(false);

  const roles = (profile.criteria?.target_roles ?? []).map((r) => ({ id: r.id, name: r.name ?? "" }));
  const roleIds = new Set(roles.map((r) => r.id));
  const tab = roleIds.has(scope) ? scope : ALL_TAB;
  const gates = gatesOf(profile);
  const view = scopeView(gates, tab);
  const rows = hardRows(profile, gates, tab, roleIds);
  const save = (next: GateSet, typed: string | null = null) => store.edit("gates", tidyGates(next, roleIds), typed);
  const setOwn = (patch: Partial<RoleGates>) => save(withScope(gates, tab, patch));
  const saveGate = (next: Gate, typed: string | null = null) => save({ ...gates, other: gates.other.map((x) => (x.id === next.id ? next : x)) }, typed);

  const openKey = open ?? (narrow ? null : (rows[0]?.key ?? null));
  const adding = openKey?.startsWith("new:") ? (openKey.slice(4) as AddKind) : null;
  const row = rows.find((r) => r.key === openKey);
  const gate = row?.gate;

  const tickRow = (r: HardRow, on: boolean) => {
    if (r.kind === "place") void setOwn({ location: { ...view.location, on } });
    else if (r.kind === "pay") void setOwn({ compensation: { ...view.compensation, on } });
    else if (r.kind === "employers") void save({ ...gates, employers_on: on });
    else if (r.kind === "limit") {
      if (on) {
        setWarning(false);
        void save({ ...gates, employer_limit: true });
      } else {
        onOpen("limit");
        setWarning(true);
      }
    } else if (r.gate) void saveGate({ ...r.gate, on });
  };

  const removeRow = (r: HardRow) => {
    if (r.kind === "place") {
      const off = (w: { on: boolean; locations: string[] }) => ({ ...w, on: false });
      void setOwn({ location: { ...view.location, remote: off(view.location.remote), hybrid: off(view.location.hybrid), in_person: off(view.location.in_person) } });
    } else if (r.kind === "pay") void setOwn({ compensation: { ...view.compensation, amount: null } });
    else if (r.gate) void save({ ...gates, other: gates.other.filter((x) => x.id !== r.gate?.id) });
    if (openKey === r.key) onOpen(null);
  };

  const addRow = (made: NewRow) => {
    if (made.kind === "place") {
      void setOwn({ location: made.location });
      onOpen("place");
    } else if (made.kind === "pay") {
      void setOwn({ compensation: made.compensation });
      onOpen("pay");
    } else {
      void save({ ...gates, other: [...gates.other, made.gate] }, made.gate.text || null);
      onOpen(`gate:${made.gate.id}`);
    }
  };

  const paneLabel = adding
    ? "Add a gate"
    : row
      ? row.kind === "place"
        ? "Work location"
        : row.kind === "pay"
          ? "Lowest pay"
          : row.kind === "employers"
            ? "Employers you pass"
            : row.kind === "limit"
              ? "Open applications"
              : row.sentence
      : openKey === "place"
        ? "Work location"
        : openKey === "pay"
          ? "Lowest pay"
          : "Hard pass";

  return (
    <>
      <section className="fi-list" aria-label="Hard pass">
        <ListHead
          title="Hard pass"
          action={
            <Menu
              label="Add a gate"
              heading="What kind of gate?"
              items={addKinds(view)}
              onPick={(key) => onOpen(`new:${key}`)}
            />
          }
        >
          {roles.length > 0 && <ScopeControl roles={roles} scope={tab} onScope={setScope} />}
          <p className="fi-ss-quiet">
            A role is stopped when it fails any row that is ticked. The count on a row is the roles and the postings it stopped, each once,
            that are open now.
          </p>
        </ListHead>
        {rows.length === 0 && <p className="fi-pane-note">Add your first row.</p>}
        <ul className="fi-rows">
            {rows.map((r, i) => (
              <Fragment key={r.key}>
                {(i === 0 || rows[i - 1].stage !== r.stage) && (
                  <li className="fi-ss-group">
                    <span role="heading" aria-level={3}>
                      {stageName(r.stage)}
                    </span>
                  </li>
                )}
                <Row
                  title={r.sentence}
                  meta={<span>{r.stopId ? stoppedWords(stopped[r.stopId]) : r.on ? "Ticked" : "Not ticked"}</span>}
                  lead={r.stopId ? <Stopped n={stopped[r.stopId]} /> : undefined}
                  current={openKey === r.key}
                  onOpen={() => onOpen(r.key)}
                  end={
                    <>
                      <Tick label={`On: ${r.sentence}`} checked={r.on} onChange={(on) => tickRow(r, on)} text="" />
                      <button type="button" className="fi-link" aria-label={`Edit ${r.sentence}`} onClick={() => onOpen(r.key)}>
                        Edit
                      </button>
                    </>
                  }
                />
              </Fragment>
            ))}
            {tab === ALL_TAB && <PostingGoneSwitch gates={gates} save={save} />}
            <li className="fi-ss-foot">
              <HistorySheet part="gates" />
            </li>
          </ul>
      </section>
      {(!narrow || open) && (
        <Pane openKey={`${tab}-${openKey ?? "none"}`} label={paneLabel} backLabel="Hard pass" onBack={() => onOpen(null)}>
          <PaneHead
            title={paneLabel}
            meta={[tab === ALL_TAB ? "Every role" : roleLabel(roles.find((r) => r.id === tab)?.name), row?.stopId ? stoppedWords(stopped[row.stopId]) : null]}
            aside={
              <>
                {!adding && row?.removable && (
                  <button type="button" className="fi-link is-danger" aria-label={`Remove ${row.sentence}`} onClick={() => removeRow(row)}>
                    Remove
                  </button>
                )}
                <SaveHead parts={["gates", "settings"]} />
              </>
            }
          />
          {adding && (
            <Sheet>
              <NewRowForm kind={adding} tab={tab} gates={gates} roleIds={roleIds} view={view} onSave={addRow} onCancel={() => onOpen(null)} />
            </Sheet>
          )}
          {!adding && (openKey === "place" || row?.kind === "place") && (
            <Sheet>
              <Draft value={view.location} onSave={(location) => void setOwn({ location })}>
                {(loc, change) => (
                  <div className="fi-ss-ways">
                    {WAYS.map(({ key, name, field }) => (
                      <WayRow key={key} name={name} field={field} way={loc[key]} onChange={(next) => change({ ...loc, [key]: next })} />
                    ))}
                  </div>
                )}
              </Draft>
              {tab === ALL_TAB && <AssumedWayField gates={gates} save={save} />}
              {tab === ALL_TAB && <SearchFrom settings={profile.settings} save={(change) => void store.edit("settings", { ...profile.settings, ...change })} />}
            </Sheet>
          )}
          {!adding && (openKey === "pay" || row?.kind === "pay") && (
            <>
              <Sheet>
                <Draft value={view.compensation} onSave={(compensation) => void setOwn({ compensation })}>
                  {(pay, change) => (
                    <div className="fi-ss-fields fi-ss-pair">
                      <div className="fi-field">
                        <label htmlFor="fi-ss-pay">At least (a year)</label>
                        <input
                          id="fi-ss-pay"
                          className="fi-input"
                          type="number"
                          min={0}
                          value={pay.amount ?? ""}
                          onChange={(e) => change({ ...pay, amount: e.target.value === "" ? null : Number(e.target.value) })}
                        />
                      </div>
                      <div className="fi-field">
                        <label htmlFor="fi-ss-against">Compared with</label>
                        <select id="fi-ss-against" className="fi-input" value={pay.against} onChange={(e) => change({ ...pay, against: e.target.value as typeof pay.against })}>
                          {AGAINST.map(([v, l]) => (
                            <option key={v} value={v}>
                              {l}
                            </option>
                          ))}
                        </select>
                      </div>
                    </div>
                  )}
                </Draft>
                {tab === ALL_TAB && <CurrencyField gates={gates} save={save} />}
              </Sheet>
              {tab === ALL_TAB && (
                <Sheet title="How the ask is worked out">
                  <Draft value={compOf(profile.settings)} onSave={(comp: CompMethod) => Object.keys(problemsOf(comp)).length === 0 && void store.edit("settings", { ...profile.settings, ...comp })}>
                    {(comp, change) => <AskMethod value={comp} onChange={change} example={store.compExample} />}
                  </Draft>
                </Sheet>
              )}
            </>
          )}
          {!adding && row?.kind === "employers" && <GatedEmployers />}
          {!adding && row?.kind === "limit" && (
            <Sheet>
              <div className="fi-ss-fields">
                <p className="fi-ss-quiet">
                  When an employer has that many open applications (Applied or Active Discussion), every other role there is held back, in Gated out with the reason. When an application ends, the held roles come back into the list.
                </p>
                <div className="fi-ss-group">
                  <Draft value={gates.employer_limit_count} onSave={(n) => void save({ ...gates, employer_limit_count: n })}>
                    {(count, change) => (
                      <span>
                        Work at most{" "}
                        <input
                          className="fi-input"
                          type="number"
                          min={1}
                          step={1}
                          aria-label="Open applications allowed at one employer"
                          value={count}
                          onChange={(e) => {
                            const n = Number(e.target.value);
                            if (e.target.value !== "" && Number.isInteger(n) && n >= 1) change(n);
                          }}
                        />{" "}
                        open applications at one employer.
                      </span>
                    )}
                  </Draft>
                  <Switch
                    checked={gates.employer_limit}
                    label={limitSentence(gates.employer_limit_count)}
                    onChange={(next) => {
                      if (next) {
                        setWarning(false);
                        void save({ ...gates, employer_limit: true });
                      } else setWarning(true);
                    }}
                  />
                </div>
                {warning && gates.employer_limit && (
                  <div role="group" aria-label="Before you turn this off" className="fi-ss-quiet">
                    <p>{LIMIT_WARNING.intro}</p>
                    <p>
                      <strong>{LIMIT_WARNING.heading}</strong>
                    </p>
                    <ul>
                      {LIMIT_WARNING.points.map(([lead, rest]) => (
                        <li key={lead}>
                          <strong>{lead}:</strong> {rest}
                        </li>
                      ))}
                    </ul>
                    <button
                      type="button"
                      className="fi-link"
                      onClick={() => {
                        setWarning(false);
                        void save({ ...gates, employer_limit: false });
                      }}
                    >
                      Turn it off
                    </button>{" "}
                    <button type="button" className="fi-link" onClick={() => setWarning(false)}>
                      Keep it on
                    </button>
                  </div>
                )}
              </div>
            </Sheet>
          )}
          {!adding && gate && row?.dial && (
            <Sheet>
              <DialValue
                dial={row.dial}
                value={row.dial.kind === "number" ? Number(gate.value) : String(gate.value ?? "")}
                except={gate.except_words ?? ""}
                onChange={(value, except) => {
                  if (!row.dial || !(row.dial.kind === "flag" || (row.dial.kind === "number" ? value !== "" && Number.isFinite(Number(value)) && Number(value) >= 0 : String(value).trim() !== ""))) return;
                  void saveGate({ ...dialGate(row.dial, value, except, gate.roles ?? [], gate.id, ticked(gate)), section: gate.section });
                }}
              />
            </Sheet>
          )}
          {!adding && gate && row?.kind === "terms" && (
            <Sheet>
              <TermsFields
                part={gate.part ?? "description"}
                terms={gate.terms ?? []}
                claudeCheck={!!gate.claude_check}
                always={!!gate.fact}
                onChange={(c) => {
                  const next = { ...gate, ...c };
                  // A terms gate sits in the part it searches, so its section follows its part.
                  void saveGate({ ...next, section: next.part ?? "description" }, null);
                }}
              />
            </Sheet>
          )}
          {!adding && gate && row?.kind === "share" && (
            <Sheet>
              <ShareFields
                from={gate.from_classes ?? ""}
                share={gate.share ?? ""}
                onChange={(from, share) => {
                  if (!from || share === "" || share < 1 || share > 100) return;
                  // Its sentence follows the two boxes only while it is the one the page built from them; the owner's words stay.
                  const text = gate.text === shareSentence(gate) ? shareSentence({ from_classes: from, share }) : gate.text;
                  void saveGate({ ...gate, from_classes: from, share, text });
                }}
              />
            </Sheet>
          )}
          {!adding && gate && !row?.dial && row?.kind !== "share" && row?.kind !== "terms" && (
            <Sheet>
              <Draft value={gate} onSave={(next) => void saveGate(next, next.text || null)}>
                {(g, change) => (
                  <ul className="fi-ss-gate">
                    <GateLine gate={g} says={profile.says.gates.other[g.id] ?? ""} focus={false} onChange={change} />
                  </ul>
                )}
              </Draft>
            </Sheet>
          )}
          {!adding && !row && !["place", "pay"].includes(openKey ?? "") && <p className="fi-pane-note">Pick a row to see it here.</p>}
        </Pane>
      )}
    </>
  );
}

/** How many a row stopped, at the row's start: faint at none. */
function Stopped({ n }: { n: number | undefined }) {
  return (
    <span className={`fi-fit${n ? "" : " is-none"}`} aria-hidden="true">
      {n ? (n > 999 ? `${Math.floor(n / 1000)}k` : n) : 0}
    </span>
  );
}

/** The employers on the hard pass list, with the reason: each is put on it from its own page in Employers. */
function GatedEmployers() {
  const store = useSearchStore();
  const [list, setList] = useState<Employer[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    store.gatedEmployers().then(
      (e) => live && setList(e),
      () => live && setFailed(true),
    );
    return () => {
      live = false;
    };
  }, [store]);
  return (
    <>
    <p className="fi-ss-quiet">
      The list is set on the Employers page, from each employer&rsquo;s own page.{" "}
      <a href={serializeRoute(routeFor("employers", { employerId: null }))}>Open Employers</a>
    </p>
    <Sheet title="On the list" count={list?.length}>
      {failed ? (
        <p className="fi-alert">Couldn&rsquo;t load the employers.</p>
      ) : !list ? (
        <p className="fi-ss-quiet">Loading…</p>
      ) : list.length === 0 ? (
        <p className="fi-ss-quiet">No employer is on it. One is put on it from its page in Employers.</p>
      ) : (
        <ul className="fi-ss-lines">
          {list.map((e) => (
            <li key={e.id} className="fi-ss-role">
              <div>
                <a className="fi-ss-role-title" href={serializeRoute(routeFor("employers", { employerId: e.id }))}>
                  {e.name}
                </a>
                {e.gated_reason && <div className="fi-ss-quiet">{e.gated_reason}</div>}
              </div>
            </li>
          ))}
        </ul>
      )}
    </Sheet>
    </>
  );
}
