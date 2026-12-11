import { useState } from "react";
import type { DocumentLook, LetterShape, LineLengths, Limits, PacketFiles, Writing } from "../../api/types/me";
import { Check, Field, Text } from "../primitives/fields";

/** Words that were once fixed in code, now the owner's (docs/PRD.md 19.5). Each starts at what the app always did. */

const textOf = (n: number | null) => (n === null ? "" : String(n));

/** One number, kept as typed while editing ("0." is not yet a number): an emptied box is `null` when the setting may be
 * empty, and otherwise changes nothing until a number is typed. The least is the server's to refuse, in words, in the
 * save bar; there is no most. */
export function NumberField({ label, hint, value, onChange, step = 1, empty }: {
  label: string;
  hint: string;
  value: number | null;
  onChange: (next: number | null) => void;
  step?: number;
  /** What the box shows while it is empty and the setting may be empty (the app's own value). */
  empty?: string;
}) {
  const [text, setText] = useState(textOf(value));
  // Changed from outside (put back by Undo): show it, unless what is typed already says it.
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    if ((text === "" ? null : Number(text)) !== value) setText(textOf(value));
  }
  return (
    <Field label={label} hint={hint}>
      {({ id, describedBy }) => (
        <input
          id={id}
          aria-describedby={describedBy}
          type="number"
          inputMode="decimal"
          step={step}
          placeholder={empty}
          className="fi-input fi-me-number"
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            if (e.target.value === "") {
              if (empty !== undefined) onChange(null);
              return;
            }
            const n = Number(e.target.value);
            if (Number.isFinite(n)) onChange(n);
          }}
          onBlur={() => setText(textOf(value))}
        />
      )}
    </Field>
  );
}

/** Resume Rules: how long a line of the resume may be, in words. */
export function LineLengthsFields({ value, onChange }: { value: LineLengths; onChange: (next: LineLengths) => void }) {
  const set = (patch: Partial<LineLengths>) => onChange({ ...value, ...patch });
  return (
    <div className="fi-me-settings">
      <NumberField label="Most words in a bullet" hint="A library bullet longer than this is sent back to the writer." value={value.bullet_most} onChange={(n) => n !== null && set({ bullet_most: n })} />
      <NumberField label="Most words in an achievement" hint="An achievement prints as one line, so this is how long that line may be." value={value.achievement_most} onChange={(n) => n !== null && set({ achievement_most: n })} />
      <NumberField label="Most words in a scope line" hint="The scope line is the line under a role's title." value={value.scope_most} onChange={(n) => n !== null && set({ scope_most: n })} />
      <NumberField label="Fewest words in a bullet" hint="A bullet shorter than this is too thin to print, unless it is a wording you approved." value={value.fewest} onChange={(n) => n !== null && set({ fewest: n })} />
      <NumberField label="Words in a tailored bullet before it is noted" hint="A bullet in a finished resume longer than this is noted in its checks. It is never refused." value={value.packet_bullet_note} onChange={(n) => n !== null && set({ packet_bullet_note: n })} />
    </div>
  );
}

/** Resume Rules: the most pages the resume may run (empty: no limit). */
export function PagesField({ value, onChange }: { value: Limits; onChange: (next: Limits) => void }) {
  return (
    <div className="fi-me-settings">
      <NumberField
        label="Most pages in a resume"
        hint="Pages. The writer is told it, and the packet check refuses a resume that runs over. Leave empty for no limit."
        empty="no limit"
        value={value.resume_pages_most}
        onChange={(resume_pages_most) => onChange({ ...value, resume_pages_most })}
      />
    </div>
  );
}

/** Cover Letter Rules: how long the letter may run (empty: no limit) and how often it may open with "I". */
export function LetterLimitsFields({ value, onChange }: { value: Limits; onChange: (next: Limits) => void }) {
  const set = (patch: Partial<Limits>) => onChange({ ...value, ...patch });
  return (
    <div className="fi-me-settings">
      <NumberField
        label="Fewest words the letter may have"
        hint="Words in the body. A letter shorter than this fails the packet check. Leave empty for no limit."
        empty="no limit"
        value={value.letter_words_fewest}
        onChange={(letter_words_fewest) => set({ letter_words_fewest })}
      />
      <NumberField
        label="Most words the letter may have"
        hint="Words in the body. A letter longer than this fails the packet check. Leave empty for no limit."
        empty="no limit"
        value={value.letter_words_most}
        onChange={(letter_words_most) => set({ letter_words_most })}
      />
      <NumberField
        label="Sentences in a row that may open with I"
        hint={'Sentences. A letter block fails when this many in a row open with "I".'}
        value={value.i_in_a_row}
        onChange={(n) => n !== null && set({ i_in_a_row: n })}
      />
      <NumberField
        label="Share of sentences that may open with I"
        hint={'Percent. A letter block of more than one sentence fails when at least this share of them open with "I".'}
        value={value.i_share_percent}
        onChange={(n) => n !== null && set({ i_share_percent: n })}
      />
    </div>
  );
}

/** Cover Letter Rules: the shape of a letter and of the story blocks it is made from. */
export function LetterShapeFields({ value, onChange }: { value: LetterShape; onChange: (next: LetterShape) => void }) {
  const set = (patch: Partial<LetterShape>) => onChange({ ...value, ...patch });
  const field = (key: keyof LetterShape, label: string, hint: string) => (
    <NumberField key={key} label={label} hint={hint} value={value[key]} onChange={(n) => n !== null && set({ [key]: n })} />
  );
  return (
    <div className="fi-me-settings">
      {field("block_words_fewest", "Fewest words in a story block", "A story block is one paragraph of a letter, told as the situation, what you did and what changed.")}
      {field("block_words_most", "Most words in a story block", "The library writer aims at blocks between these two lengths.")}
      {field("blocks_fewest", "Fewest blocks in a letter", "A letter is made of this many story blocks at least, with an opening, links and a close.")}
      {field("blocks_most", "Most blocks in a letter", "The composer picks no more than this many, at most one per story.")}
      {field("words_fewest", "Fewest words in a letter", "Where none of your rules sets a length, the body of the letter runs from this many words.")}
      {field("words_most", "Most words in a letter", "Where none of your rules sets a length, the body of the letter runs up to this many words.")}
      {field("competency_rows_fewest", "Fewest rows of Core Competencies", "Each row is one labelled area of the resume's Core Competencies.")}
      {field("competency_rows_most", "Most rows of Core Competencies", "The composer writes no more rows than this.")}
    </div>
  );
}

/** The formats a packet can be saved in: the extension the server holds, and the name it goes by on the page. */
const FORMATS: [string, string][] = [["pdf", "PDF"], ["docx", "Word"]];

/** Document Creation Rules: where finished packets are saved and what the files are called. */
export function FilesFields({ value, onChange }: { value: PacketFiles; onChange: (next: PacketFiles) => void }) {
  const set = (patch: Partial<PacketFiles>) => onChange({ ...value, ...patch });
  const toggle = (format: string, on: boolean) => {
    const next = FORMATS.map(([f]) => f).filter((f) => (f === format ? on : value.formats.includes(f)));
    if (next.length > 0) set({ formats: next });
  };
  return (
    <div className="fi-me-settings">
      <Text label="Folder for finished packets" oneLine value={value.folder} onChange={(folder) => set({ folder })} hint="A folder on this computer. Each finished packet's resume and letter are saved there, one folder to a role. Leave empty to save nothing." />
      <Text label="Name of a role's folder" oneLine value={value.folder_pattern} onChange={(folder_pattern) => set({ folder_pattern })} hint="Parts you may use, in braces: {company}, {role}, {name}. Each is written with underscores for spaces." />
      <Text label="Name of a file" oneLine value={value.file_pattern} onChange={(file_pattern) => set({ file_pattern })} hint="Without the ending. It must hold {kind} (Resume or CoverLetter). Other parts: {name}, {company}, {role}, {version}. Anything that is not a name this page knows is put back to the app's own." />
      <Text label="Name of a file when your master has no name" oneLine value={value.file_pattern_unnamed} onChange={(file_pattern_unnamed) => set({ file_pattern_unnamed })} hint="The same parts, and {company_together}: the company with no separators." />
      <NumberField label="Longest part of a name (characters)" hint="A company, a role or a name is cut to this many characters, so a long title cannot push a path past what Windows allows." value={value.part_most} onChange={(n) => n !== null && set({ part_most: n })} />
      <fieldset className="fi-me-formats">
        <legend className="fi-me-label">Formats</legend>
        <p className="fi-me-field-hint">Each finished packet is saved in these. At least one stays on.</p>
        {FORMATS.map(([format, name]) => (
          <Check key={format} label={name} checked={value.formats.includes(format)} onChange={(on) => toggle(format, on)} />
        ))}
      </fieldset>
    </div>
  );
}

/** The sections of the resume as the owner sees them, in the order they print: a name to print for each, and Move up and Move down. */
function SectionList({ items, onChange }: { items: DocumentLook["sections"]; onChange: (next: DocumentLook["sections"]) => void }) {
  const move = (i: number, by: -1 | 1) => {
    const next = [...items];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    onChange(next);
  };
  return (
    <ol className="fi-me-sections">
      {items.map((s, i) => (
        <li key={s.key}>
          <Text label={`Name of section ${i + 1}`} oneLine value={s.name} onChange={(name) => onChange(items.map((x, n) => (n === i ? { ...x, name } : x)))} />
          <span className="fi-me-section-moves">
            <button type="button" className="fi-btn" disabled={i === 0} aria-label={`Move ${s.name || `section ${i + 1}`} up`} onClick={() => move(i, -1)}>
              Up
            </button>
            <button type="button" className="fi-btn" disabled={i === items.length - 1} aria-label={`Move ${s.name || `section ${i + 1}`} down`} onClick={() => move(i, 1)}>
              Down
            </button>
          </span>
        </li>
      ))}
    </ol>
  );
}

/** Document Creation Rules: how the built resume looks, and the page margin of the Word resume and cover letter. */
export function LookFields({ w, onChange }: { w: Writing; onChange: (patch: Partial<Writing>) => void }) {
  const look = w.look;
  const set = (patch: Partial<DocumentLook>) => onChange({ look: { ...look, ...patch } });
  const num = (key: Exclude<keyof DocumentLook, "font" | "sections">, label: string, hint: string) => (
    <NumberField key={key} label={label} step={0.5} hint={hint} value={look[key]} onChange={(n) => n !== null && set({ [key]: n })} />
  );
  return (
    <div className="fi-me-settings">
      <Text label="Font" oneLine value={look.font} onChange={(font) => set({ font })} hint="The font of the Word resume. The PDF is set in the font that travels with the app." />
      {num("size", "Text size (points)", "The size of the body of the resume.")}
      {num("name_size", "Name size (points)", "Your name at the top.")}
      {num("contact_size", "Contact line size (points)", "The line under your name.")}
      {num("headline_size", "Headline size (points)", "Your headline, under the contact line.")}
      {num("heading_size", "Section heading size (points)", "The size of each section's heading.")}
      {num("heading_before", "Space above a heading (points)", "The gap between the end of one section and the next heading.")}
      {num("heading_after", "Space under a heading (points)", "The gap between a heading and its first line.")}
      {num("line_after", "Space under a line (points)", "The gap after each line of text.")}
      {num("bullet_after", "Space under a bullet (points)", "The gap after each bullet.")}
      <NumberField
        label="Page margins (inches)"
        hint="At least 0.25, on all four sides of the Word resume and cover letter. Leave empty for 0.7 on the sides and 0.6 at the top and bottom."
        step={0.05}
        empty="0.7 and 0.6"
        value={w.page_margin_inches}
        onChange={(page_margin_inches) => onChange({ page_margin_inches })}
      />
      <h3 className="fi-me-list-name">Sections, in the order they print</h3>
      <p className="fi-me-hint">Name each one as it should print, and move it up or down. Your name, contact line and headline stay on top.</p>
      <SectionList items={look.sections} onChange={(sections) => set({ sections })} />
    </div>
  );
}
