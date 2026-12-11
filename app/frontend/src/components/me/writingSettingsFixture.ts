// The settings of the writing rules that were once fixed in code, at the values a new install starts with (the same
// as the backend's `LineLengths`, `LetterShape` and `DocumentLook`). For the tests' made-up writing documents.

import type { DocumentLook, LetterShape, LineLengths, Limits, PacketFiles } from "../../api/types/me";

export const LINE_LENGTHS: LineLengths = { bullet_most: 30, achievement_most: 18, scope_most: 35, fewest: 10, packet_bullet_note: 45 };

export const LETTER_SHAPE: LetterShape = {
  block_words_fewest: 60,
  block_words_most: 110,
  blocks_fewest: 2,
  blocks_most: 3,
  words_fewest: 250,
  words_most: 330,
  competency_rows_fewest: 3,
  competency_rows_most: 4,
};

export const LOOK: DocumentLook = {
  font: "Calibri",
  size: 10.5,
  name_size: 16,
  contact_size: 9.5,
  headline_size: 11.5,
  heading_size: 11,
  heading_before: 8,
  heading_after: 2,
  line_after: 2,
  bullet_after: 1,
  sections: [
    { key: "summary", name: "Professional Summary" },
    { key: "competencies", name: "Core Competencies" },
    { key: "achievements", name: "Selected Achievements" },
    { key: "roles", name: "Professional Experience" },
    { key: "education", name: "Education" },
  ],
};

export const LIMITS: Limits = { resume_pages_most: null, letter_words_fewest: null, letter_words_most: null, i_in_a_row: 2, i_share_percent: 50 };

export const FILES: PacketFiles = {
  folder: "",
  file_pattern: "{name}_{kind}",
  file_pattern_unnamed: "resume_{company_together}_{kind}_v{version}",
  folder_pattern: "{company}_{role}",
  part_most: 60,
  formats: ["pdf", "docx"],
};

/** The words behind the two style rules that are lists of phrases, as a new install has them. */
export const STYLE_WORDS: Record<string, string[]> = {
  "no-pre-conceding": ["although I lack", "despite lacking"],
  "no-weak-words": ["responsible for", "various"],
};

/** The settings together, to spread into a made-up `Writing`. */
export const WRITING_SETTINGS = {
  line_lengths: LINE_LENGTHS, letter_shape: LETTER_SHAPE, look: LOOK, limits: LIMITS, files: FILES, style_words: STYLE_WORDS, built_in_off: [] as string[],
};
