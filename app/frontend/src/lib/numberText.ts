// The one reading of a number typed into a settings box: a number of at least `least`, whole or with a fraction, else null
// (the box then goes back to what it held). There is no most.

/** The number a box holds when it is at least `least` (whole unless `whole` is false), else null. */
export function numberFrom(text: string, least: number, whole: boolean): number | null {
  const n = Number(text.trim());
  return text.trim() !== "" && Number.isFinite(n) && n >= least && (!whole || Number.isInteger(n)) ? n : null;
}
