// One mission's "When it runs" grid (docs/PRD.md 25.10, the owner, 2026-11-28): seven weekdays of 24 hour cells, each cell
// an hour on the owner's own clock. A tick is a shaded cell; drag across cells to paint them (the first cell pressed
// says whether the drag ticks or clears), press a day's name or an hour's number to toggle the whole row or column, and the
// cell the clock is in now carries a mark. A cell that is Claude's peak hour while the box is on is hatched and cannot
// be touched: a tick that was there stays stored. A keyboard reaches every cell; Space or Enter toggles it.

import { useEffect, useRef, useState } from "react";
import {
  dayIsOn, dayWords, GRID_DAYS, hourIsOn, hourWords, HOURS, isOn, normal, paint, rectangle, ticked, toggleDay, toggleHour,
  type Cell, type Grid, type Masked,
} from "./gridCells";

export interface ScheduleGridProps {
  /** The mission's name: what the grid and its parts are called to a reader. */
  name: string;
  grid: Grid;
  /** Cells that cannot be ticked or painted (Claude's peak hours, for a mission that needs Claude, while they are avoided). */
  masked: Masked;
  /** The cell the clock is in now, to mark. */
  now: Cell | null;
  /** What the grid is after a drag, a toggle or a key: one call for each. */
  onChange: (grid: Grid) => void;
}

/** The short label over an hour's column: every third hour, so 24 columns stay readable. */
const hourLabel = (h: number): string => (h % 3 === 0 ? `${h % 12 === 0 ? 12 : h % 12}${h < 12 ? "a" : "p"}` : "");

export default function ScheduleGrid({ name, grid, masked, now, onChange }: ScheduleGridProps) {
  const stored = normal(grid);
  // A drag in progress: where it began, whether it ticks or clears, the grid before it, and the grid it makes so far.
  const drag = useRef<{ start: Cell; on: boolean; base: Grid; made: Grid } | null>(null);
  const [draft, setDraft] = useState<Grid | null>(null);
  const onChangeRef = useRef(onChange);
  useEffect(() => {
    onChangeRef.current = onChange;
  });
  const shown = draft ?? stored;

  // The drag ends wherever the button is let go, even outside the grid.
  useEffect(() => {
    const finish = (commit: boolean) => {
      const d = drag.current;
      if (!d) return;
      drag.current = null;
      setDraft(null);
      if (commit) onChangeRef.current(d.made);
    };
    const up = () => finish(true);
    const cancel = () => finish(false);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", cancel);
    return () => {
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
    };
  }, []);

  const begin = (cell: Cell, e: { button?: number }) => {
    if (masked(cell) || (e.button ?? 0) !== 0) return;
    const on = !isOn(stored, cell);
    const made = paint(stored, [cell], on, masked);
    drag.current = { start: cell, on, base: stored, made };
    setDraft(made);
  };
  const over = (cell: Cell) => {
    const d = drag.current;
    if (!d) return;
    d.made = paint(d.base, rectangle(d.start, cell), d.on, masked);
    setDraft(d.made);
  };

  const dayMasked = (day: string) => (hour: number) => masked({ day, hour });
  return (
    <div className="fi-ss-grid-wrap">
      <div className="fi-ss-grid" role="group" aria-label={`${name}: hours it runs`}>
        <span className="fi-ss-grid-corner" aria-hidden="true" />
        {HOURS.map((h) => (
          <button
            key={h}
            type="button"
            className="fi-ss-grid-head"
            aria-pressed={hourIsOn(shown, h, masked)}
            aria-label={`Every ${hourWords(h)}`}
            onClick={() => onChange(toggleHour(stored, h, masked))}
          >
            {hourLabel(h)}
          </button>
        ))}
        {GRID_DAYS.map(([day, full]) => (
          <div key={day} className="fi-ss-grid-row" role="presentation">
            <button
              type="button"
              className="fi-ss-grid-day"
              aria-pressed={dayIsOn(shown, day, masked)}
              aria-label={`Every hour of ${full}`}
              onClick={() => onChange(toggleDay(stored, day, masked))}
            >
              {full.slice(0, 3)}
            </button>
            {HOURS.map((hour) => {
              const cell = { day, hour };
              const peak = masked(cell);
              const on = isOn(shown, cell);
              const here = now?.day === day && now.hour === hour;
              return (
                <button
                  key={hour}
                  type="button"
                  className={`fi-ss-grid-cell${on ? " is-on" : ""}${peak ? " is-peak" : ""}${here ? " is-now" : ""}`}
                  aria-pressed={on}
                  aria-label={`${full} ${hourWords(hour)}${peak ? ", Claude's peak hours" : ""}`}
                  aria-current={here ? "time" : undefined}
                  disabled={peak}
                  onPointerDown={(e) => begin(cell, e)}
                  onPointerEnter={() => over(cell)}
                  // A key press is a click with no pointer (detail 0); a mouse press was already taken on pointer down.
                  onClick={(e) => {
                    if (e.detail === 0) onChange(paint(stored, [cell], !on, masked));
                  }}
                />
              );
            })}
          </div>
        ))}
      </div>
      <ul className="fi-ss-grid-sum" aria-label={`${name}: the hours, day by day`}>
        {GRID_DAYS.map(([day, full]) => {
          const hours = shown[day] ?? [];
          const count = ticked({ [day]: hours }, masked);
          return (
            <li key={day}>
              <span className="fi-ss-grid-sum-day">{full}</span> {dayWords(hours, dayMasked(day))}
              {count > 0 && count < 24 && <span className="fi-ss-grid-sum-n"> ({count} {count === 1 ? "hour" : "hours"})</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
