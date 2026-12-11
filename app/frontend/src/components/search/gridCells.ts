// The "When it runs" grids as plain functions (docs/PRD.md 25.10, the owner, 2026-11-28): one grid for each scheduled
// mission, seven weekdays of 24 hour cells, each cell an hour on the owner's own clock. Nothing here draws or calls the
// API: the grid component and the Schedule tab are written over it, and the tests of the painting, the toggles and
// the peak mask read it directly.

export const GRID_DAYS: [string, string][] = [
  ["mon", "Monday"],
  ["tue", "Tuesday"],
  ["wed", "Wednesday"],
  ["thu", "Thursday"],
  ["fri", "Friday"],
  ["sat", "Saturday"],
  ["sun", "Sunday"],
];
export const HOURS = Array.from({ length: 24 }, (_, h) => h);

/** One mission's grid as the settings hold it: each weekday's short name to the hours ticked in it. */
export type Grid = Record<string, number[]>;

export interface Cell {
  day: string;
  hour: number;
}

/** What the grid rules out: a cell that cannot be ticked or painted (Claude's peak hours while the box is on). */
export type Masked = (cell: Cell) => boolean;

export const NO_MASK: Masked = () => false;

/** The mask of a mission that needs Claude while "Avoid Claude's peak hours" is on: the peak cells. A mission that
 * needs none, or the box off, has no mask. */
export function peakMask(peakCells: Grid | null | undefined, on: boolean): Masked {
  if (!on || !peakCells) return NO_MASK;
  return ({ day, hour }) => (peakCells[day] ?? []).includes(hour);
}

export function emptyGrid(): Grid {
  return Object.fromEntries(GRID_DAYS.map(([d]) => [d, []]));
}

/** The grid as it is stored: every weekday present, its hours once, in order. */
export function normal(grid: Grid | undefined): Grid {
  return Object.fromEntries(GRID_DAYS.map(([d]) => [d, [...new Set(grid?.[d] ?? [])].sort((a, b) => a - b)]));
}

export function isOn(grid: Grid, { day, hour }: Cell): boolean {
  return (grid[day] ?? []).includes(hour);
}

/** The grid with cells set on or off. A masked cell is never changed: a tick the owner made there stays stored, and
 * runs again when the box is unchecked. */
export function paint(grid: Grid, cells: Cell[], on: boolean, masked: Masked = NO_MASK): Grid {
  const next = normal(grid);
  for (const cell of cells) {
    if (masked(cell)) continue;
    const kept = next[cell.day].filter((h) => h !== cell.hour);
    next[cell.day] = on ? [...kept, cell.hour].sort((a, b) => a - b) : kept;
  }
  return next;
}

const cellsOfDay = (day: string): Cell[] => HOURS.map((hour) => ({ day, hour }));
const cellsOfHour = (hour: number): Cell[] => GRID_DAYS.map(([day]) => ({ day, hour }));

/** Whether every cell that can be ticked in these is ticked (and there is one to tick). */
function allOn(grid: Grid, cells: Cell[], masked: Masked): boolean {
  const free = cells.filter((c) => !masked(c));
  return free.length > 0 && free.every((c) => isOn(grid, c));
}

/** A day's name was pressed: every free hour of it is ticked, or cleared when they all were. */
export function toggleDay(grid: Grid, day: string, masked: Masked = NO_MASK): Grid {
  const cells = cellsOfDay(day);
  return paint(grid, cells, !allOn(grid, cells, masked), masked);
}

/** An hour's name was pressed: that hour of every day, the same way. */
export function toggleHour(grid: Grid, hour: number, masked: Masked = NO_MASK): Grid {
  const cells = cellsOfHour(hour);
  return paint(grid, cells, !allOn(grid, cells, masked), masked);
}

export function dayIsOn(grid: Grid, day: string, masked: Masked = NO_MASK): boolean {
  return allOn(grid, cellsOfDay(day), masked);
}

export function hourIsOn(grid: Grid, hour: number, masked: Masked = NO_MASK): boolean {
  return allOn(grid, cellsOfHour(hour), masked);
}

/** The cells of the straight run between where a drag began and where it is: one row or the rectangle, so a drag
 * across several days paints them all. */
export function rectangle(a: Cell, b: Cell): Cell[] {
  const days = GRID_DAYS.map(([d]) => d);
  const [d0, d1] = [days.indexOf(a.day), days.indexOf(b.day)].sort((x, y) => x - y);
  const [h0, h1] = [a.hour, b.hour].sort((x, y) => x - y);
  const out: Cell[] = [];
  for (let d = d0; d <= d1; d++) for (let h = h0; h <= h1; h++) out.push({ day: days[d], hour: h });
  return out;
}

/** How many cells are ticked and run (a masked cell does not). */
export function ticked(grid: Grid, masked: Masked = NO_MASK): number {
  return GRID_DAYS.reduce((n, [day]) => n + (grid[day] ?? []).filter((hour) => !masked({ day, hour })).length, 0);
}

export function hourWords(hour: number): string {
  const h = hour % 24;
  return `${h % 12 === 0 ? 12 : h % 12} ${h < 12 ? "AM" : "PM"}`;
}

/** One day's hours as the owner reads them: "1 AM to 7 AM", "5 AM and 5 PM", "none". A run of hours is one block that
 * ends where its last hour does; a lone hour is just that hour. */
export function dayWords(hours: number[], masked: (hour: number) => boolean = () => false): string {
  const live = [...new Set(hours)].filter((h) => !masked(h)).sort((a, b) => a - b);
  if (live.length === 0) return "none";
  if (live.length === 24) return "all day";
  const blocks: [number, number][] = [];
  for (const h of live) {
    const last = blocks[blocks.length - 1];
    if (last && last[1] === h - 1) last[1] = h;
    else blocks.push([h, h]);
  }
  const words = blocks.map(([a, b]) => (a === b ? hourWords(a) : `${hourWords(a)} to ${b === 23 ? "midnight" : hourWords(b + 1)}`));
  return words.length === 1 ? words[0] : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}
