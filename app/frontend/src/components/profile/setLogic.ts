// "First match" and "Any of" rows of asks on Prioritization, as plain functions (the prioritization groups spec).
// The page keeps them as drafts beside the flat list of asks and sends them with it; nothing here regroups or removes an ask
// by itself. The words on the screens never say "group". (The file is not named for ScoringSets.tsx: the two names would differ
// only in case, which a case-insensitive disk cannot tell apart.)

import type { Ask, Group, GroupKind, SectionId } from "../../api/types/profile";
import { tabOf } from "./scope";

/** The kinds of row the page has: "first match" (`best`) and "any of" (`any`). An "all of" row was dropped, so a group of any
 * other kind is kept exactly as it came and is neither shown nor counted. */
export const SET_KINDS: readonly GroupKind[] = ["best", "any"];

export const isSet = (g: Group): boolean => SET_KINDS.includes(g.kind);

/** What an item sorts by within a part, highest first, kept from the last save so a row stays put while its numbers are
 * typed: an ask by its points; a first match row by its best statement; an "any of" row by the row's points. A row of
 * penalties sorts with the penalties, as an ask does. */
export function orderKey(item: Ask | Group): number {
  if (!("members" in item)) return item.points;
  if (item.kind === "any") return item.points ?? 0;
  return item.members.length > 0 ? Math.max(...item.members.map((m) => m.points)) : 0;
}

/** Whether a statement lower down earns more than the one above it. It is allowed (the first true one from the top still
 * counts), and the page says so in a quiet line. Only a statement that adds points counts: penalties are put worst first
 * because the first true statement counts, so a row of them rises on purpose. */
export function worthMoreBelow(statements: readonly Pick<Ask, "points">[]): boolean {
  return statements.some((s, i) => i > 0 && s.points > 0 && s.points > statements[i - 1].points);
}

/** Every id the document uses, in one list: ids are one namespace across asks, rows and statements. */
export function idsOf(asks: readonly Ask[], groups: readonly Group[]): { id: string }[] {
  return [...asks, ...groups.flatMap((g) => [g, ...g.members])].map(({ id }) => ({ id }));
}

/** The rows on a tab (and in one part of it, when `section` is given) that the page has. A row on no tab (it names a role that
 * is gone) is in none. */
export const groupsIn = (groups: readonly Group[], scope: string, roleIds: ReadonlySet<string>, section?: SectionId): Group[] =>
  groups.filter((g) => isSet(g) && tabOf(g, roleIds) === scope && (section === undefined || g.section === section));

/** The asks and groups as they are saved. An ask or statement with no sentence is dropped. A row left with two or more
 * statements is saved as it is; one left with a single sentence is saved as a plain ask (that sentence's own id and words, in
 * the row's part and tab, worth the statement's points or the row's), and one left with none is dropped. A group of a kind the
 * page does not have goes back as it came. */
export function tidy(asks: readonly Ask[], groups: readonly Group[]): { asks: Ask[]; groups: Group[] } {
  const kept = asks.filter((a) => a.says.trim() !== "");
  const out: Group[] = [];
  const single: Ask[] = [];
  for (const g of groups) {
    if (!isSet(g)) {
      out.push(g);
      continue;
    }
    const members = g.members.filter((m) => m.says.trim() !== "");
    if (members.length >= 2) out.push(members.length === g.members.length ? g : { ...g, members });
    else if (members.length === 1) {
      const [only] = members;
      single.push({ ...only, section: g.section, roles: [...(g.roles ?? [])], points: g.kind === "any" ? (g.points ?? 0) : only.points });
    }
  }
  return { asks: [...kept, ...single], groups: out };
}
