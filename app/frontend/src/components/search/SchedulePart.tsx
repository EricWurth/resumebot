// Schedule (docs/PRD.md 25.10, the owner, 2026-11-28: "a _schedule_ tab under search settings. And you can create the grid
// for each of them with defaults."): one 7 x 24 grid of hours for each scheduled mission. Nothing the schedule starts
// runs outside the ticked hours of its own grid; what the owner starts himself runs any time. Beside the grids sits
// Claude's peak-hours section (with the box on, those cells are hatched and cannot be ticked), and under them the big
// "Pause search activity" button. The grids are the settings' `run_hours`, each edit saved as the next version of the
// settings like any other field; the missions' names, what needs Claude and whether activity is paused come from the
// missions' own list.

import { useEffect, useState } from "react";
import type { Mission } from "../../api/types/agents";
import type { ProfileSettings } from "../../api/types/profile";
import { useRefreshKey } from "../../lib/appContext";
import { dateTimeInWords, ownerWeekdayHour, ownerZoneLabel } from "../../lib/dates";
import { useAction } from "../../lib/useAction";
import { useSearch, useSearchStore } from "../../state/searchStore";
import { PaneHead, Sheet } from "../focus/parts";
import type { NumberValue } from "../missions/MissionNumbers";
import PeakSection from "../missions/PeakSection";
import ErrorBanner from "../primitives/ErrorBanner";
import Loading from "../primitives/Loading";
import { SaveHead } from "./common";
import ScheduleGrid from "./ScheduleGrid";
import ScheduleMeasures from "./ScheduleMeasures";
import { NO_MASK, normal, peakMask, ticked, type Grid } from "./gridCells";

/** The grids, in the order the owner reads them, with what ticking an hour means for each. */
const GRIDS: { key: string; name: string; means: string; off?: true }[] = [
  { key: "read_boards", name: "Read the employers' boards", means: "The app reads the employers' boards in these hours. A read cut off at the end of a block finishes the board it is on and goes on in the day's next block." },
  { key: "scout_boards", name: "Scout the boards", means: "The scout searches the job boards in these hours." },
  { key: "read_browser", name: "Read in your browser", means: "This runs in your own computer's Claude session, which the app cannot start: the app hands it work only in these hours. It governs the session and browser work only." },
  { key: "followup", name: "Follow up", means: "The app finds and reads the original posting for each role waiting in Followup needed, in these hours, with no Claude session." },
  { key: "research_employers", name: "Research employers", means: "Employers are researched in these hours, after the boards are read." },
  { key: "analyse_finds", name: "Analyse the finds", means: "The finds are analysed in these hours, after the scout has searched." },
  { key: "read_mail", name: "Read the mail", means: "Your mail is read once in each ticked hour." },
  { key: "open_apply_tabs", name: "Open my apply tabs", off: true, means: "Your apply tabs open, and the check before them runs, once in each ticked hour. With nothing ticked they are off." },
];

/** The missions that have a grid on this tab, in the order of the grids (the screens that link to the tab read it from here). */
export const GRID_KEYS: string[] = GRIDS.map((g) => g.key);

export default function SchedulePart() {
  const store = useSearchStore();
  const refreshKey = useRefreshKey();
  const settings = useSearch((s) => s.profile?.settings) as ProfileSettings | undefined;
  const schedule = useSearch((x) => x.schedule);
  const error = useSearch((x) => x.scheduleError);
  // Read when the tab opens and each time the owner clicks the tab again; a save of the peak hours or the pause reads it again.
  useEffect(() => {
    void store.loadSchedule();
  }, [store, refreshKey]);
  const now = useNow();

  const peak = useAction(async (values: Record<string, NumberValue>, why: string) => {
    await store.savePeak(values, why);
    return true;
  }, { fallback: "Couldn't change it." });
  const pause = useAction(async () => store.pauseSearch(), { fallback: "Couldn't pause it." });
  const resume = useAction(async () => store.resumeSearch(), { fallback: "Couldn't resume it." });

  if (!settings) return null;
  if (error && !schedule) return <ErrorBanner>{error}</ErrorBanner>;
  if (!schedule) return <Loading>Loading the schedule&hellip;</Loading>;

  const save = (key: string, grid: Grid) => void store.edit("settings", { ...settings, run_hours: { ...settings.run_hours, [key]: grid } });
  const named = new Map<string, Mission>(schedule.missions.map((m) => [m.key, m]));
  const avoid = schedule.peak.avoid;
  const paused = schedule.paused;

  return (
    <section className="fi-pane" aria-label="Schedule">
      <div className="fi-pane-in is-grid">
        <PaneHead
          title="When it runs"
          meta={[`Hours on your clock (${ownerZoneLabel()}). A shaded hour is one a mission may run in.`]}
          aside={<SaveHead parts={["settings"]} />}
        />
        <p className="fi-body">
          Each mission runs only in the hours ticked on its own grid: press or drag across the hours to tick them, or press a day or an hour to take the whole row or
          column. What you start yourself (Run now, Wake up, Launch) runs at any hour, and so does the work that only touches the app&rsquo;s own data. A site or
          job you add waits for the next ticked hour unless you start it yourself. An hour the clock skips is not run, and one it repeats runs twice. A missed hour
          is not made up.
        </p>
        {GRIDS.map(({ key, name, means, off }) => {
          const m = named.get(key);
          const grid = normal(settings.run_hours?.[key]);
          const masked = m?.needs_claude && avoid ? peakMask(schedule.peakCells, true) : NO_MASK;
          const count = ticked(grid, masked);
          return (
            <Sheet key={key} title={m?.name ?? name}>
              <p className="fi-ss-quiet">{means}</p>
              <ScheduleGrid name={m?.name ?? name} grid={grid} masked={masked} now={now} onChange={(g) => save(key, g)} />
              {count === 0 && (
                <p className="fi-ss-grid-warn" role="status">
                  {off
                    ? "Nothing is ticked, so this stays off until you tick an hour."
                    : "Nothing is ticked, so this never runs by itself. What you start yourself still runs."}
                </p>
              )}
              <ScheduleMeasures mission={m} paused={paused} />
            </Sheet>
          );
        })}
        <p className="fi-ss-quiet">
          The maps and a site&rsquo;s learning follow the hours of the four that search (the boards, the scout, your browser and follow up); the packets, the coach, the facts and the tagging
          follow Analyse the finds.
        </p>
        <PeakSection peak={schedule.peak} busy={peak.busy} onSave={(values, why) => peak.run(values, why)} />
        {peak.error && <ErrorBanner as="p">{peak.error}</ErrorBanner>}
        <Sheet title="Pause search activity">
          {paused ? (
            <p className="fi-ss-grid-warn" role="status">
              Search activity is paused{schedule.since ? ` since ${dateTimeInWords(schedule.since)}` : ""}. Nothing the schedule runs will start until you resume.
            </p>
          ) : (
            <p className="fi-ss-quiet">
              Pauses everything the schedule runs: nothing scheduled starts, and a scheduled run stops after the item it is on. The browser stays open and the app keeps running.
              It lasts until you resume it. Pause all in Agent Settings holds only Claude&rsquo;s sessions, a mission&rsquo;s own Pause holds that mission, and none of them stops
              what you start yourself.
            </p>
          )}
          {paused ? (
            <button type="button" className="fi-btn fi-btn-go fi-ss-pause" disabled={resume.busy} onClick={() => resume.run()}>
              Resume search activity
            </button>
          ) : (
            <button type="button" className="fi-btn fi-btn-go fi-ss-pause" disabled={pause.busy} onClick={() => pause.run()}>
              Pause search activity
            </button>
          )}
          {(pause.error ?? resume.error) && <ErrorBanner as="p">{pause.error ?? resume.error}</ErrorBanner>}
        </Sheet>
      </div>
    </section>
  );
}

/** The cell the owner's clock is in, read again each minute. */
function useNow() {
  const [now, setNow] = useState(() => ownerWeekdayHour());
  useEffect(() => {
    const id = setInterval(() => setNow(ownerWeekdayHour()), 60_000);
    return () => clearInterval(id);
  }, []);
  return now;
}
