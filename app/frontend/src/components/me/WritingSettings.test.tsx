import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import type { Writing } from "../../api/types/me";
import { json, render, settle, stubFetch } from "../../test-utils";
import { ToastProvider } from "../toast/ToastProvider";
import SectionedRulesTab from "./SectionedRulesTab";
import WritingTab from "./WritingTab";
import { WRITING_SETTINGS } from "./writingSettingsFixture";

// The numbers and the look that were once fixed in code, on Resume Rules, Cover Letter Rules and Document Creation Rules.
// Made up: no one's rules.
const NONE: { id: string; says: string }[] = [];
const WRITING: Writing = {
  voice_rules: NONE, ats_rules: NONE, interview_rules: NONE,
  resume_global: NONE, resume_header: NONE, resume_summary: NONE, resume_competencies: NONE, resume_achievements: NONE,
  resume_experience: NONE, resume_education: NONE, role_rules: {}, page_margin_inches: null, ...WRITING_SETTINGS,
  letter_global: NONE, letter_header: NONE, letter_greeting: NONE, letter_opening: NONE, letter_body: NONE, letter_closing: NONE,
  letter_signoff: NONE, letter_role_rules: {},
  banned: [], legacy_patterns: [], review_steps: NONE, drift_patterns: [], review_flags: NONE, humanizing: NONE,
  style_off: [], credentials: [], notes: [],
};

interface Put {
  body: { data: Writing };
}

function serve() {
  const puts: Put[] = [];
  stubFetch((input: string, init?: RequestInit) => {
    if (init?.method === "PUT") {
      puts.push({ body: JSON.parse(String(init.body)) });
      return json({ saved: true, version: 4 });
    }
    if (input.endsWith("/api/v1/profile")) return json({ criteria: { target_roles: [] } });
    if (input.endsWith("/api/v1/documents/built-in-checks")) return json({ checks: [], style: [] });
    return json({}, 404);
  });
  return puts;
}

const wrap = (node: React.ReactNode) => render(<ToastProvider>{node}</ToastProvider>);
const bar = () => screen.queryByRole("form", { name: "Unsaved changes" });
const saveIt = () => fireEvent.click(within(bar()!).getByRole("button", { name: "Save" }));
const num = (name: string) => screen.getByRole("spinbutton", { name });

describe("Resume Rules: line lengths", () => {
  const show = () => wrap(<SectionedRulesTab saved={WRITING} version={3} onSaved={() => {}} kind="resume" />);

  it("shows the five numbers at what the app always did, each with its plain line", async () => {
    serve();
    show();
    expect(num("Most words in a bullet")).toHaveValue(30);
    expect(num("Most words in an achievement")).toHaveValue(18);
    expect(num("Most words in a scope line")).toHaveValue(35);
    expect(num("Fewest words in a bullet")).toHaveValue(10);
    expect(num("Words in a tailored bullet before it is noted")).toHaveValue(45);
    expect(screen.getByText(/The scope line is the line under a role's title/)).toBeInTheDocument();
    expect(bar()).toBeNull();
    await settle();
  });

  it("saves a changed number with the page's one save, and the other four as they were", async () => {
    const puts = serve();
    show();
    fireEvent.change(num("Most words in a bullet"), { target: { value: "24" } });
    expect(bar()).toHaveTextContent("Unsaved changes to Line lengths and pages");
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.line_lengths).toEqual({ ...WRITING.line_lengths, bullet_most: 24 });
  });

  it("takes a big number (there is no most), and an emptied box changes nothing until a number is typed", async () => {
    const puts = serve();
    show();
    fireEvent.change(num("Most words in a scope line"), { target: { value: "5000" } });
    fireEvent.change(num("Fewest words in a bullet"), { target: { value: "" } });
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.line_lengths).toEqual({ ...WRITING.line_lengths, scope_most: 5000 });
  });

  it("puts a number back with Undo", async () => {
    serve();
    show();
    fireEvent.change(num("Most words in an achievement"), { target: { value: "12" } });
    fireEvent.click(within(bar()!).getByRole("button", { name: "Undo" }));
    expect(num("Most words in an achievement")).toHaveValue(18);
    await settle();
  });
});

describe("Cover Letter Rules: letter shape", () => {
  const show = () => wrap(<SectionedRulesTab saved={WRITING} version={3} onSaved={() => {}} kind="letter" />);

  it("shows the eight numbers at what the app always did", async () => {
    serve();
    show();
    expect(num("Fewest words in a story block")).toHaveValue(60);
    expect(num("Most words in a story block")).toHaveValue(110);
    expect(num("Fewest blocks in a letter")).toHaveValue(2);
    expect(num("Most blocks in a letter")).toHaveValue(3);
    expect(num("Fewest words in a letter")).toHaveValue(250);
    expect(num("Most words in a letter")).toHaveValue(330);
    expect(num("Fewest rows of Core Competencies")).toHaveValue(3);
    expect(num("Most rows of Core Competencies")).toHaveValue(4);
    expect(screen.queryByRole("spinbutton", { name: "Page margins (inches)" })).toBeNull();
    await settle();
  });

  it("saves a changed number under the letter shape", async () => {
    const puts = serve();
    show();
    fireEvent.change(num("Most blocks in a letter"), { target: { value: "4" } });
    expect(bar()).toHaveTextContent("Unsaved changes to Letter shape");
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.letter_shape).toEqual({ ...WRITING.letter_shape, blocks_most: 4 });
  });
});

describe("Document Creation Rules: how the resume looks", () => {
  const show = () => {
    wrap(<WritingTab saved={WRITING} version={3} onSaved={() => {}} page="document-rules" />);
    fireEvent.click(within(screen.getByRole("heading", { level: 2, name: "How the resume looks" })).getByRole("button"));
  };

  it("starts folded with a line of what it holds, then shows the template's own values", async () => {
    serve();
    wrap(<WritingTab saved={WRITING} version={3} onSaved={() => {}} page="document-rules" />);
    expect(screen.getByText("Calibri, 10.5 points. Default margins.")).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Font" })).toBeNull();
    fireEvent.click(within(screen.getByRole("heading", { level: 2, name: "How the resume looks" })).getByRole("button"));
    expect(screen.getByRole("textbox", { name: "Font" })).toHaveValue("Calibri");
    expect(num("Text size (points)")).toHaveValue(10.5);
    expect(num("Name size (points)")).toHaveValue(16);
    expect(num("Contact line size (points)")).toHaveValue(9.5);
    expect(num("Headline size (points)")).toHaveValue(11.5);
    expect(num("Section heading size (points)")).toHaveValue(11);
    expect(num("Space above a heading (points)")).toHaveValue(8);
    expect(num("Space under a heading (points)")).toHaveValue(2);
    expect(num("Space under a line (points)")).toHaveValue(2);
    expect(num("Space under a bullet (points)")).toHaveValue(1);
    expect([1, 2, 3, 4, 5].map((n) => (screen.getByRole("textbox", { name: `Name of section ${n}` }) as HTMLTextAreaElement).value)).toEqual([
      "Professional Summary", "Core Competencies", "Selected Achievements", "Professional Experience", "Education",
    ]);
    await settle();
  });

  it("saves a changed font and size in the look, leaving the rest of it as it was", async () => {
    const puts = serve();
    show();
    fireEvent.change(screen.getByRole("textbox", { name: "Font" }), { target: { value: "Georgia" } });
    fireEvent.change(num("Text size (points)"), { target: { value: "11" } });
    expect(bar()).toHaveTextContent("Unsaved changes to How the resume looks");
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.look).toEqual({ ...WRITING.look, font: "Georgia", size: 11 });
  });

  it("names a section and moves it, and saves the sections in that order", async () => {
    const puts = serve();
    show();
    fireEvent.change(screen.getByRole("textbox", { name: "Name of section 4" }), { target: { value: "Work History" } });
    fireEvent.click(screen.getByRole("button", { name: "Move Work History up" }));
    fireEvent.click(screen.getByRole("button", { name: "Move Work History up" }));
    expect(screen.getByRole("button", { name: "Move Professional Summary up" })).toBeDisabled();
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.look.sections).toEqual([
      { key: "summary", name: "Professional Summary" },
      { key: "roles", name: "Work History" },
      { key: "competencies", name: "Core Competencies" },
      { key: "achievements", name: "Selected Achievements" },
      { key: "education", name: "Education" },
    ]);
  });
});

describe("Resume Rules: the most pages", () => {
  const show = () => wrap(<SectionedRulesTab saved={WRITING} version={3} onSaved={() => {}} kind="resume" />);

  it("starts empty, with its unit and what empty means, and saves a number with the page's one save", async () => {
    const puts = serve();
    show();
    expect(num("Most pages in a resume")).toHaveValue(null);
    expect(num("Most pages in a resume")).toHaveAttribute("placeholder", "no limit");
    expect(screen.getByText(/Pages\. The writer is told it/)).toBeInTheDocument();
    fireEvent.change(num("Most pages in a resume"), { target: { value: "2" } });
    expect(bar()).toHaveTextContent("Unsaved changes to Line lengths and pages");
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.limits).toEqual({ ...WRITING.limits, resume_pages_most: 2 });
  });

  it("empties again to no limit", async () => {
    const puts = serve();
    wrap(<SectionedRulesTab saved={{ ...WRITING, limits: { ...WRITING.limits, resume_pages_most: 2 } }} version={3} onSaved={() => {}} kind="resume" />);
    fireEvent.change(num("Most pages in a resume"), { target: { value: "" } });
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.limits.resume_pages_most).toBeNull();
  });
});

describe("Cover Letter Rules: the letter's words and the I check", () => {
  const show = () => wrap(<SectionedRulesTab saved={WRITING} version={3} onSaved={() => {}} kind="letter" />);

  it("shows the two words limits empty and the I check at two in a row and half", async () => {
    serve();
    show();
    expect(num("Fewest words the letter may have")).toHaveValue(null);
    expect(num("Most words the letter may have")).toHaveValue(null);
    expect(num("Sentences in a row that may open with I")).toHaveValue(2);
    expect(num("Share of sentences that may open with I")).toHaveValue(50);
    expect(screen.getByText(/A letter block fails when this many in a row open with "I"\./)).toBeInTheDocument();
    await settle();
  });

  it("saves the changed numbers under the same limits, the others as they were", async () => {
    const puts = serve();
    show();
    fireEvent.change(num("Most words the letter may have"), { target: { value: "400" } });
    fireEvent.change(num("Sentences in a row that may open with I"), { target: { value: "3" } });
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.limits).toEqual({ ...WRITING.limits, letter_words_most: 400, i_in_a_row: 3 });
  });
});

describe("Document Creation Rules: where packets are saved", () => {
  const show = () => {
    wrap(<WritingTab saved={WRITING} version={3} onSaved={() => {}} page="document-rules" />);
    fireEvent.click(within(screen.getByRole("heading", { level: 2, name: "Where packets are saved" })).getByRole("button"));
  };

  it("starts folded with a line, then shows the folder empty and the names at what the app always gave", async () => {
    serve();
    wrap(<WritingTab saved={WRITING} version={3} onSaved={() => {}} page="document-rules" />);
    expect(screen.getByText("Not saved to a folder.")).toBeInTheDocument();
    fireEvent.click(within(screen.getByRole("heading", { level: 2, name: "Where packets are saved" })).getByRole("button"));
    expect(screen.getByRole("textbox", { name: "Folder for finished packets" })).toHaveValue("");
    expect(screen.getByRole("textbox", { name: "Name of a role's folder" })).toHaveValue("{company}_{role}");
    expect(screen.getByRole("textbox", { name: "Name of a file" })).toHaveValue("{name}_{kind}");
    expect(screen.getByRole("textbox", { name: "Name of a file when your master has no name" })).toHaveValue("resume_{company_together}_{kind}_v{version}");
    expect(num("Longest part of a name (characters)")).toHaveValue(60);
    expect(screen.getByRole("checkbox", { name: "PDF" })).toBeChecked();
    expect(screen.getByRole("checkbox", { name: "Word" })).toBeChecked();
    await settle();
  });

  it("saves a folder, a pattern, a length and a format with the next version", async () => {
    const puts = serve();
    show();
    fireEvent.change(screen.getByRole("textbox", { name: "Folder for finished packets" }), { target: { value: "D:/Packets" } });
    fireEvent.change(screen.getByRole("textbox", { name: "Name of a file" }), { target: { value: "{kind}_{name}" } });
    fireEvent.change(num("Longest part of a name (characters)"), { target: { value: "30" } });
    fireEvent.click(screen.getByRole("checkbox", { name: "PDF" }));
    expect(bar()).toHaveTextContent("Unsaved changes to Where packets are saved");
    saveIt();
    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0].body.data.files).toEqual({ ...WRITING.files, folder: "D:/Packets", file_pattern: "{kind}_{name}", part_most: 30, formats: ["docx"] });
  });

  it("keeps at least one format on", async () => {
    serve();
    show();
    fireEvent.click(screen.getByRole("checkbox", { name: "PDF" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Word" }));
    expect(screen.getByRole("checkbox", { name: "Word" })).toBeChecked();
    await settle();
  });
});
