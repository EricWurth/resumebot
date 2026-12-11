"""The settings of My Resume that were once fixed in code (docs/PRD.md 19.5; the owner, 2026-11-19): how long a resume
line may be (Resume Rules), the shape of a cover letter (Cover Letter Rules) and the look of the built resume (Document
Creation Rules). Each starts at what the app always did, so nothing changes until the owner changes it; a changed
setting reaches the code that holds a line to it, the instructions the writer is sent and the built document. Made-up
data only."""

import io

import pytest
from docx import Document
from pydantic import ValidationError
from pypdf import PdfReader

from app import db
from app.jobsearch.profile import store as profile_store
from app.jobsearch.profile.documents import DocumentLook, Documents, LetterShape, LineLengths, Writing
from app.jobsearch.writing import docs_render
from app.jobsearch.writing import library as story_library
from app.jobsearch.writing.doc_layout import apply_look
from tests.builders import ABOUT, FACTS_CLEAN, RESUME, WRITING, compose_reply, library_built, run_seats, save_documents
from tests.jobsearch.test_doc_golden import FULL
from tests.jobsearch.test_packet_checks import ROLE, bullets, packet, run
from tests.jobsearch.test_story_library import LETTERS, LINES
from tests.support import OWNER, load_profile


def _docs(**writing) -> Documents:
    return Documents.model_validate({"resume": RESUME, "about": ABOUT, "writing": {**WRITING, **writing}})


def _hard(docs: Documents, text: str, kind: str = "bullet", role: str | None = "northwind-lead") -> list[str]:
    line = {"id": "x", "kind": kind, "role": role, "text": text, "from": ["b-risk"]}
    return story_library.check_line(line, docs, {"rules": {"protected": [], "approved": [], "roles": {}}})[0]


def words(n: int) -> str:
    return " ".join(["Led"] + ["risk"] * (n - 1))


# --- the defaults are what the app always did ------------------------------------------------------------------------


def test_a_new_install_starts_at_the_numbers_and_the_look_the_app_always_had():
    new = Writing()
    assert new.line_lengths.model_dump() == {
        "bullet_most": 30, "achievement_most": 18, "scope_most": 35, "fewest": 10, "packet_bullet_note": 45}
    assert new.letter_shape.model_dump() == {
        "block_words_fewest": 60, "block_words_most": 110, "blocks_fewest": 2, "blocks_most": 3,
        "words_fewest": 250, "words_most": 330, "competency_rows_fewest": 3, "competency_rows_most": 4}
    assert [s.name for s in new.look.sections] == [
        "Professional Summary", "Core Competencies", "Selected Achievements", "Professional Experience", "Education"]


def test_the_default_look_is_the_layout_files_own_so_the_document_comes_out_the_same():
    layout = docs_render.RESUME_LAYOUT
    assert apply_look(layout, DocumentLook()) == layout
    plain = Document(io.BytesIO(docs_render.resume_docx(FULL)))
    looked = Document(io.BytesIO(docs_render.resume_docx(FULL, look=DocumentLook())))
    assert [p.text for p in looked.paragraphs] == [p.text for p in plain.paragraphs]


# --- line lengths (Resume Rules) -------------------------------------------------------------------------------------


def test_a_library_line_is_held_to_the_standard_by_default():
    docs = _docs()
    assert _hard(docs, words(30)) == []
    assert any("the most is 30" in h for h in _hard(docs, words(31)))
    assert any("the most is 18" in h for h in _hard(docs, words(19), kind="achievement", role=None))
    assert any("a scope line is at most 35" in h for h in _hard(docs, words(36), kind="scope"))
    assert any("too thin" in h for h in _hard(docs, words(9)))


def test_a_changed_line_length_changes_what_a_library_line_may_be():
    docs = _docs(line_lengths={"bullet_most": 40, "achievement_most": 25, "scope_most": 50, "fewest": 5})
    assert _hard(docs, words(40)) == []
    assert any("the most is 40" in h for h in _hard(docs, words(41)))
    assert not any("the most" in h for h in _hard(docs, words(25), kind="achievement", role=None))
    assert any("the most is 25" in h for h in _hard(docs, words(26), kind="achievement", role=None))
    assert not any("scope line is at most" in h for h in _hard(docs, words(50), kind="scope"))
    assert not any("too thin" in h for h in _hard(docs, words(5)))
    assert any("too thin" in h for h in _hard(docs, words(4)))


def test_a_bullet_over_the_packet_note_is_noted_and_the_owner_moves_the_note():
    long = packet(**bullets((words(50), ["b-risk"])))
    assert run(long)["Bullets are short"]["detail"] == f"bullet 1 under {ROLE} is 50 words"
    wide = run(long, _docs(line_lengths={"packet_bullet_note": 60}))["Bullets are short"]
    assert wide["ok"] and wide["detail"] == "no bullet over 60 words"
    assert not run(packet(**bullets((words(46), ["b-risk"]))))["Bullets are short"]["ok"]
    assert run(packet(**bullets((words(45), ["b-risk"]))))["Bullets are short"]["ok"]


# --- what is refused: a least only, never a most ----------------------------------------------------------------------


@pytest.mark.parametrize("field", ["bullet_most", "achievement_most", "scope_most", "fewest", "packet_bullet_note"])
def test_a_line_length_below_one_is_refused_and_a_big_one_is_not(field):
    with pytest.raises(ValidationError, match="a number of words must be at least 1"):
        LineLengths(**{field: 0})
    assert getattr(LineLengths(**{field: 100000}), field) == 100000


@pytest.mark.parametrize("field", list(LetterShape.model_fields))
def test_a_letter_number_below_one_is_refused_and_a_big_one_is_not(field):
    with pytest.raises(ValidationError, match="a number must be at least 1"):
        LetterShape(**{field: 0})
    assert getattr(LetterShape(**{field: 5000}), field) == 5000


def test_a_size_must_be_a_point_or_more_and_a_space_may_be_none_but_not_less():
    with pytest.raises(ValidationError, match="a size in points must be at least 1"):
        DocumentLook(size=0)
    with pytest.raises(ValidationError, match="a space in points must be at least 0"):
        DocumentLook(heading_before=-1)
    with pytest.raises(ValidationError, match="the font needs a name"):
        DocumentLook(font="  ")
    assert DocumentLook(size=72, heading_before=0, bullet_after=0).size == 72


def test_the_sections_are_each_named_once_and_each_has_a_name_to_print():
    keys = ["summary", "competencies", "achievements", "roles", "education"]
    with pytest.raises(ValidationError, match="each named once"):
        DocumentLook(sections=[{"key": k, "name": "x"} for k in keys[:4]])
    with pytest.raises(ValidationError, match="each named once"):
        DocumentLook(sections=[{"key": k, "name": "x"} for k in [*keys[:4], "summary"]])
    with pytest.raises(ValidationError, match="needs a name"):
        DocumentLook(sections=[{"key": k, "name": " " if k == "roles" else "x"} for k in keys])


async def test_the_settings_save_with_the_writing_rules_and_read_back_and_refuse_in_words(client):
    ok = {"line_lengths": {"bullet_most": 28}, "letter_shape": {"blocks_most": 4}, "look": {"font": "Arial"}}
    assert (await client.put("/api/v1/profile/writing", json={"data": ok})).status_code == 200
    got = (await client.get("/api/v1/documents")).json()["writing"]
    assert got["line_lengths"]["bullet_most"] == 28 and got["line_lengths"]["achievement_most"] == 18
    assert got["letter_shape"]["blocks_most"] == 4 and got["look"]["font"] == "Arial" and got["look"]["size"] == 10.5
    refused = await client.put("/api/v1/profile/writing", json={"data": {"line_lengths": {"bullet_most": 0}}})
    assert refused.status_code == 422 and "a number of words must be at least 1" in refused.json()["detail"]


# --- the writer is told the numbers ----------------------------------------------------------------------------------


async def _save(writing: dict | None = None) -> None:
    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        for kind, data in {"writing": writing or WRITING, "about": ABOUT, "resume": RESUME}.items():
            await profile_store.save(session, OWNER, kind, data, by="test")
        await session.commit()


async def _lines_and_letters_prompts() -> dict[str, str]:
    seen: dict[str, str] = {}

    def keep(name, reply):
        def take(system):
            seen[name] = system
            return reply
        return take

    await run_seats({"Write_lines": keep("lines", LINES), "Write_letters": keep("letters", LETTERS),
                     "Check_1": {"failures": [], "dismissed": []}, "Fix": {"lines": []},
                     "Check_2": {"failures": []}})
    return seen


async def test_the_library_writers_are_sent_the_default_numbers_in_words(js):
    await _save()
    seen = await _lines_and_letters_prompts()
    assert "a bullet is at most 30 words and an achievement fits one printed line (18 words)" in seen["lines"]
    assert "is 2 to 3 of these blocks" in seen["letters"] and "in about 60 to 110 words" in seen["letters"]
    assert "{{" not in seen["lines"] and "{{" not in seen["letters"]


async def test_a_changed_setting_reaches_the_library_writers_instructions(js):
    await _save({**WRITING, "line_lengths": {"bullet_most": 26, "achievement_most": 15},
                 "letter_shape": {"block_words_fewest": 80, "block_words_most": 140, "blocks_fewest": 3,
                                 "blocks_most": 5}})
    seen = await _lines_and_letters_prompts()
    assert "a bullet is at most 26 words and an achievement fits one printed line (15 words)" in seen["lines"]
    assert "is 3 to 5 of these blocks" in seen["letters"] and "in about 80 to 140 words" in seen["letters"]


async def _composer_prompt(client, writing: dict) -> str:
    """The composer's system prompt for a packet written under `writing`."""
    from app.jobsearch.models import Opportunity
    from app.timeutil import owner_today
    from tests.builders import RESEARCH

    async with db.session_factory()() as session:
        await load_profile(session, OWNER)
        await save_documents(session)
        await profile_store.save(session, OWNER, "writing", writing, by="test")
        await library_built(session)  # the rules changed: the library is built again, not by seats
        role = Opportunity(owner=OWNER, slug="globex", company="Globex", title="Programs Lead", fit=6, origin="scout",
                           match_key="globex|programs lead", found=owner_today(), status="second_impression",
                           url="https://jobs.example.test/1", analysis=RESEARCH)
        session.add(role)
        await session.commit()
        role_id = role.id
    await client.post(f"/api/v1/roles/{role_id}/packet", json={})
    seen: list[str] = []

    def compose(system):
        seen.append(system)
        return compose_reply()

    await run_seats({"Compose": compose, "Facts_1": FACTS_CLEAN})
    return seen[0]


async def test_the_composer_is_sent_the_letter_shape_in_its_instructions_and_reply_shape(client):
    default = await _composer_prompt(client, WRITING)
    assert "2 to 3 blocks, at most" in default and "3 to 4 labelled rows" in default
    assert "about 250 to 330 words" in default and "# 3 to 4 labelled rows" in default
    assert "# 2 to 3, at most one per story" in default


async def test_a_changed_letter_shape_reaches_the_composer(client):
    shape = {"blocks_fewest": 1, "blocks_most": 2, "words_fewest": 200, "words_most": 260,
             "competency_rows_fewest": 4, "competency_rows_most": 6}
    changed = await _composer_prompt(client, {**WRITING, "letter_shape": shape})
    assert "1 to 2 blocks, at most" in changed and "4 to 6 labelled rows" in changed
    assert "about 200 to 260 words" in changed and "# 1 to 2, at most one per story" in changed
    assert "250 to 330" not in changed


# --- the look reaches the built document -----------------------------------------------------------------------------


def _docx(look: dict | None = None):
    made = DocumentLook(**look) if look else None
    return Document(io.BytesIO(docs_render.resume_docx(FULL, look=made)))


def test_a_changed_font_and_sizes_reach_the_word_file():
    doc = _docx({"font": "Georgia", "size": 11, "name_size": 20, "heading_size": 12, "heading_before": 14})
    assert doc.styles["Normal"].font.name == "Georgia" and doc.styles["Normal"].font.size.pt == 11
    assert doc.paragraphs[0].runs[0].font.size.pt == 20
    heading = next(p for p in doc.paragraphs if p.text == "PROFESSIONAL SUMMARY")
    assert heading.runs[0].font.size.pt == 12 and heading.paragraph_format.space_before.pt == 14


def test_sections_named_and_put_in_the_owners_order_print_so_in_the_word_file_and_the_pdf():
    keys = ["roles", "summary", "education", "competencies", "achievements"]
    names = {"roles": "Work History", "summary": "Profile", "education": "Training", "competencies": "Skills",
             "achievements": "Wins"}
    look = DocumentLook(sections=[{"key": k, "name": names[k]} for k in keys])
    doc = Document(io.BytesIO(docs_render.resume_docx(FULL, look=look)))
    headings = [p.text for p in doc.paragraphs if p.text in {n.upper() for n in names.values()}]
    assert headings == ["WORK HISTORY", "PROFILE", "TRAINING", "SKILLS", "WINS"]
    pdf = "".join(p.extract_text() for p in PdfReader(io.BytesIO(docs_render.resume_pdf(FULL, look=look))).pages)
    assert pdf.index("WORK HISTORY") < pdf.index("PROFILE") < pdf.index("TRAINING") < pdf.index("SKILLS")


async def test_the_downloads_follow_the_look_saved_in_the_writing_rules(client):
    from tests.builders import written_packet

    packet_id = await written_packet(client)
    saved = (await client.get("/api/v1/documents")).json()["writing"]
    look = {**saved["look"], "font": "Georgia", "size": 12}
    assert (await client.put("/api/v1/profile/writing", json={"data": {**saved, "look": look}})).status_code == 200
    got = await client.get(f"/api/v1/packets/{packet_id}/resume.docx")
    doc = Document(io.BytesIO(got.content))
    assert doc.styles["Normal"].font.name == "Georgia" and doc.styles["Normal"].font.size.pt == 12
    letter = await client.get(f"/api/v1/packets/{packet_id}/letter.docx")
    assert Document(io.BytesIO(letter.content)).styles["Normal"].font.name != "Georgia"  # the letter keeps its own


def test_every_number_a_writers_file_names_is_one_the_settings_fill_and_the_fix_gets_all_four_line_numbers():
    from app.harness import instructions as files
    from app.jobsearch.work import session_kinds
    from app.jobsearch.writing import seats

    numbers = seats.writing_numbers(Writing(line_lengths={"bullet_most": 31, "achievement_most": 17,
                                                          "scope_most": 36, "fewest": 9}))
    writer = next(k for k in session_kinds.AGENT_KINDS if k.key == session_kinds.WRITER)
    for kind, name in writer.files:
        assert files.placeholders(files.read(kind, name)) <= set(numbers), name
    fix = files.render(files.read("instructions", "jobsearch.library.fix"), numbers)
    assert "at most 31 words (an achievement 17, a scope line 36), and at least 9 unless" in fix
