"""The writing settings that were once hidden in code or in the settings file, now fields of the writing rules on My
Resume (docs/PRD.md 19.5, 33.5, 33.6, 10.5; the owner, 2026-11-21: "make variables user interactable fields"): the most
pages and the letter's words (Limits), the "I" check's two numbers, the pattern a saved file and a role's folder are
named by, the formats and the folder a packet is saved to (PacketFiles), the words behind each style rule, and a switch
for each of the four built-in checks. For each: the default is the value the code used before, a changed value reaches
the code that reads it, a stored bad value reads as the default, and the screen's edit saves the next version. Made-up
data only."""

import copy
from types import SimpleNamespace

import pytest

from app.jobsearch.profile import never_write, style_rules
from app.jobsearch.profile.documents import Documents, Limits, PacketFiles, Writing, rules_for
from app.jobsearch.writing import library as story_library
from app.jobsearch.writing import packet_files, packet_writer, packets, seats
from tests.builders import ABOUT, RESUME, WRITING, packet_setup
from tests.jobsearch.test_packet_files import FOLDER, _files, _packet

DATA = {"rules": {"protected": [], "approved": [], "roles": {}}}
OLD_CONCEDING = [
    "although I lack", "although I don't have", "although I do not have", "despite not having", "despite lacking",
    "while I don't have", "while I do not have", "I may not have", "even though I have not", "even though I don't have"]
OLD_WEAK = ["responsible for", "helped with", "worked on", "various", "multiple", "successfully", "spearheaded",
            "leveraged", "synergy"]


def _docs(**writing) -> Documents:
    return Documents.model_validate({"resume": RESUME, "about": ABOUT, "writing": {**WRITING, **writing}})


# --- the defaults are what the code held before -----------------------------------------------------------------------


def test_the_defaults_are_the_values_the_code_held_before():
    new = Writing()
    assert new.limits.model_dump() == {
        "resume_pages_most": None, "letter_words_fewest": None, "letter_words_most": None, "i_in_a_row": 2,
        "i_share_percent": 50}
    assert new.files.model_dump() == {
        "folder": "", "file_pattern": "{name}_{kind}",
        "file_pattern_unnamed": "resume_{company_together}_{kind}_v{version}",
        "folder_pattern": "{company}_{role}", "part_most": 60, "formats": ["pdf", "docx"]}
    assert new.style_words == {"no-pre-conceding": OLD_CONCEDING, "no-weak-words": OLD_WEAK}
    assert new.built_in_off == []


def test_a_version_stored_without_the_fields_loads_with_the_defaults():
    older = Writing.model_validate({"voice_rules": [{"id": "plain", "says": "Plain."}]})
    assert older.limits == Limits() and older.files == PacketFiles() and older.style_words == Writing().style_words


@pytest.mark.parametrize("bad", ["junk", 5, [], {"i_in_a_row": "two", "i_share_percent": 0, "resume_pages_most": "x"}])
def test_a_stored_bad_value_reads_as_the_default_and_never_fails_the_load(bad):
    w = Writing.model_validate({"limits": bad, "files": bad, "style_words": bad, "built_in_off": bad})
    assert w.limits.i_in_a_row == 2 and w.limits.i_share_percent == 50 and w.limits.resume_pages_most is None
    assert w.files == PacketFiles() and w.style_words == Writing().style_words and w.built_in_off == []


@pytest.mark.parametrize("value", [0, -3, 2.5, "3", True, float("nan")])
def test_a_number_that_is_not_a_whole_one_or_more_reads_as_the_default(value):
    limits = Limits.model_validate({"resume_pages_most": value, "letter_words_most": value, "i_in_a_row": value})
    assert limits.resume_pages_most is None and limits.letter_words_most is None and limits.i_in_a_row == 2
    assert PacketFiles.model_validate({"part_most": value}).part_most == 60


def test_a_number_has_a_least_of_one_and_no_most():
    limits = Limits(resume_pages_most=1, letter_words_fewest=1, letter_words_most=100000, i_in_a_row=1,
                    i_share_percent=100000)
    assert (limits.resume_pages_most, limits.letter_words_most, limits.i_in_a_row) == (1, 100000, 1)
    assert PacketFiles(part_most=500000).part_most == 500000


# --- pages and words (44): the fields, not the owner's sentences ------------------------------------------------------


def test_a_page_limit_the_owner_set_reaches_the_code_that_cuts_to_it():
    assert packet_writer.resume_page_limit(_docs(limits={"resume_pages_most": 1})) == 1
    assert packet_writer.resume_page_limit(_docs()) is None


def test_the_letter_words_the_owner_set_reach_the_check():
    set_ = _docs(limits={"letter_words_fewest": 120, "letter_words_most": 380}).writing
    assert packets.letter_word_limits(set_) == (120, 380)
    said = _docs(letter_global=[{"id": "r", "says": "Never more than 350 words."}]).writing
    assert packets.letter_word_limits(said) == (None, None), "a sentence's number is no limit"


# --- the "I" check (45) -----------------------------------------------------------------------------------------------

I_, W_ = "I led the review.", "The team shipped the plan."


def _block(*sentences: str) -> dict:
    return {"id": "blk", "sentences": [{"text": s, "from": ["b-risk"]} for s in sentences]}


def _i_check(docs: Documents, *sentences: str) -> list[str]:
    return [h for h in story_library.check_block(_block(*sentences), docs, DATA)[0] if "open with 'I'" in h]


def test_the_i_check_holds_two_in_a_row_and_half_by_default():
    docs = _docs()
    assert _i_check(docs, I_, I_, W_, W_, W_), "two in a row"
    assert _i_check(docs, I_, W_, I_, W_), "two of four is half"
    assert not _i_check(docs, I_, W_, I_, W_, W_), "two of five, never two in a row"
    assert not _i_check(docs, I_), "one sentence is never a share"


def test_a_changed_run_reaches_the_i_check():
    docs = _docs(limits={"i_in_a_row": 3})
    assert not _i_check(docs, I_, I_, W_, W_, W_)
    assert _i_check(docs, I_, I_, I_, W_, W_, W_)


def test_a_changed_share_reaches_the_i_check():
    docs = _docs(limits={"i_share_percent": 75, "i_in_a_row": 99})
    assert not _i_check(docs, I_, W_, I_, W_), "half is under 75 percent"
    assert _i_check(docs, I_, I_, I_, W_), "three of four"
    assert _i_check(_docs(limits={"i_in_a_row": 99}), I_, W_, I_, W_), "the share's default is half"


def test_the_i_number_is_filled_into_the_writers_instructions():
    numbers = seats.writing_numbers(_docs(limits={"i_in_a_row": 4, "i_share_percent": 60}).writing)
    assert numbers["i_in_a_row"] == 4 and numbers["i_share_percent"] == 60
    assert seats.writing_numbers(Writing())["i_in_a_row"] == 2


# --- file names, folder names and formats (46) ------------------------------------------------------------------------

PACKET = SimpleNamespace(resume={"name": "Mary Ann O'Neil"}, version=3)
ROLE = SimpleNamespace(company="Globex Inc.", title="Programs Lead")


def test_the_default_names_are_the_ones_the_app_always_gave():
    assert packet_files.file_name(PACKET, ROLE, "Resume") == "Mary_Ann_ONeil_Resume.docx"
    assert packet_files.file_name(PACKET, ROLE, "CoverLetter", "pdf") == "Mary_Ann_ONeil_CoverLetter.pdf"
    assert packet_files.role_folder_name(ROLE) == "Globex_Inc_Programs_Lead"
    nameless = SimpleNamespace(resume={"name": ""}, version=3)
    assert packet_files.file_name(nameless, ROLE, "Resume") == "resume_GlobexInc_Resume_v3.docx"


def test_a_file_pattern_the_owner_set_names_the_file_from_the_parts_it_uses():
    files = PacketFiles(file_pattern="{kind}-{name}-{company}-{role}-v{version}")
    assert packet_files.file_name(PACKET, ROLE, "Resume", "pdf", files) == (
        "Resume-Mary_Ann_ONeil-Globex_Inc-Programs_Lead-v3.pdf")
    nameless = SimpleNamespace(resume={}, version=3)
    other = PacketFiles(file_pattern_unnamed="{company_together}_{kind}")
    assert packet_files.file_name(nameless, ROLE, "Resume", "docx", other) == "GlobexInc_Resume.docx"


def test_a_folder_pattern_and_a_part_length_the_owner_set_name_the_folder():
    assert packet_files.role_folder_name(ROLE, PacketFiles(folder_pattern="{role}")) == "Programs_Lead"
    assert packet_files.role_folder_name(ROLE, PacketFiles(folder_pattern="{name}_{role}"), "Pat Example") == (
        "Pat_Example_Programs_Lead")
    assert packet_files.role_folder_name(ROLE, PacketFiles(part_most=5)) == "Globe_Progr"
    assert packet_files.role_folder_name(None, PacketFiles()) == "role"


@pytest.mark.parametrize("pattern", ["", "  ", "{name}", "{nope}_{kind}", "{kind", "a/b_{kind}", 'x:"{kind}', 7, None])
def test_a_file_pattern_that_cannot_name_a_file_reads_as_the_default(pattern):
    assert PacketFiles.model_validate({"file_pattern": pattern}).file_pattern == "{name}_{kind}"


@pytest.mark.parametrize("pattern", ["", "{kind}", "{nope}", "a\\b", None])
def test_a_folder_pattern_that_cannot_name_a_folder_reads_as_the_default(pattern):
    assert PacketFiles.model_validate({"folder_pattern": pattern}).folder_pattern == "{company}_{role}"


def test_the_formats_are_a_choice_of_the_two_in_the_apps_order_and_none_reads_as_both():
    assert PacketFiles(formats=["docx"]).formats == ["docx"]
    assert PacketFiles(formats=["docx", "pdf", "pdf"]).formats == ["pdf", "docx"]
    for bad in ([], ["odt"], "pdf", None):
        assert PacketFiles.model_validate({"formats": bad}).formats == ["pdf", "docx"]


async def test_the_owners_folder_pattern_file_pattern_and_formats_reach_the_saved_files(js, monkeypatch, tmp_path):
    monkeypatch.setitem(WRITING, "files", {"folder": str(tmp_path), "file_pattern": "{kind}_{name}",
                                           "folder_pattern": "{role}", "formats": ["docx"]})
    result = await _packet(await packet_setup(), letter=True)
    assert result["status"] == "ready"
    assert {p.name for p in (tmp_path / "Programs_Lead").iterdir()} == {
        "Resume_Pat_Example.docx", "CoverLetter_Pat_Example.docx"}
    assert FOLDER not in {p.name for p in tmp_path.iterdir()}


async def test_the_default_formats_save_both_and_the_folder_is_the_fields(js, monkeypatch, tmp_path):
    monkeypatch.setitem(WRITING, "files", {"folder": str(tmp_path)})
    await _packet(await packet_setup(), letter=True)
    assert len(_files(tmp_path)) == 4


# --- the folder (47) --------------------------------------------------------------------------------------------------


def test_the_packet_folder_is_a_field_of_the_writing_rules_and_no_setting_of_the_install():
    from app.settings import settings

    assert not hasattr(settings, "packet_dir")
    assert Writing().files.folder == ""
    assert PacketFiles(folder="  D:/Packets  ").folder == "D:/Packets"


async def test_a_folder_the_owner_names_turns_saving_on(js, tmp_path):
    from app import db
    from app.jobsearch.profile import store as profile_store
    from tests.support import OWNER

    await packet_setup()
    async with db.session_factory()() as session:
        assert not await packet_files.enabled(session, OWNER)
    async with db.session_factory()() as session:
        await profile_store.save(session, OWNER, "writing", {**WRITING, "files": {"folder": str(tmp_path)}}, by="test")
        await session.commit()
    async with db.session_factory()() as session:
        assert await packet_files.enabled(session, OWNER)


# --- the words behind each style rule (49) ----------------------------------------------------------------------------

LEAD = ("t", "Leveraged synergy, and circle back on the plan")


def _found(writing: Writing, text: str = LEAD[1]) -> list[str]:
    return [m.snippet for m in style_rules.find_matches(writing, [("t", text)])]


def test_a_changed_word_list_is_the_list_the_style_rule_reads():
    assert _found(Writing(), "Leveraged synergy, and circle back") == ["Leveraged", "synergy"]
    mine = Writing(style_words={"no-weak-words": ["circle back"]})
    assert _found(mine, "Leveraged synergy, and circle back") == ["circle back"]
    assert style_rules.words(style_rules.STYLE_RULES[4], mine) == ("circle back",)


def test_an_emptied_list_finds_nothing_and_the_rule_stays_on():
    empty = Writing(style_words={"no-weak-words": []})
    assert _found(empty) == [] and "no-weak-words" in [r.id for r in style_rules.on(empty)]
    assert "Every phrase the check reads" not in style_rules.told(style_rules.STYLE_RULES[4], empty)


def test_a_list_that_is_no_list_of_words_reads_as_the_apps_and_a_rule_without_words_gets_none():
    w = Writing.model_validate({"style_words": {"no-weak-words": "synergy", "no-pre-conceding": [1, 2],
                                                "no-em-dash": ["x"], "no-such-rule": ["y"]}})
    assert w.style_words == Writing().style_words
    blanks = Writing.model_validate({"style_words": {"no-weak-words": [" synergy ", "", "synergy", "  "]}})
    assert blanks.style_words["no-weak-words"] == ["synergy"]


def test_the_writer_is_handed_the_owners_words():
    mine = _docs(style_words={"no-weak-words": ["circle back", "touch base"]})
    qa = rules_for(mine.writing, "review")["Settings for QA of documentation"]
    said = {r["name"]: r["rule"] for r in qa["Style rules on"]}
    assert "circle back, touch base" in said["No weak or inflated words"]
    assert "synergy" not in said["No weak or inflated words"]


def test_a_phrase_the_owner_already_bans_is_still_left_to_their_never_write():
    banned = [{"id": "cb", "phrase": "circle back", "why": "x"}]
    mine = Writing(style_words={"no-weak-words": ["circle back"]}, banned=banned)
    assert _found(mine) == []


# --- a switch for each built-in check (50) ----------------------------------------------------------------------------

YEARS = "Led a team for 12 years of experience with zero incidents"


def _hits(writing: Writing) -> list[str]:
    return never_write.find_hits(writing, [("t", YEARS)])


def test_the_four_built_in_checks_are_all_on_by_default():
    assert len(never_write.BUILT_IN) == 4
    assert [c.id for c in never_write.built_in_on(Writing())] == [c.id for c in never_write.BUILT_IN]
    assert len(_hits(Writing())) == 2


def test_a_check_switched_off_stops_looking_and_the_others_go_on():
    off = Writing(built_in_off=["years-of-experience"])
    assert [c.id for c in never_write.built_in_on(off)] == [
        "headcount-flex", "outcome-absolutes", "counts-of-things-built"]
    [only] = _hits(off)
    assert "zero incidents" in only and "years" not in only
    assert _hits(Writing(built_in_off=[c.id for c in never_write.BUILT_IN])) == []


def test_an_id_the_app_does_not_know_switches_nothing_off_and_is_kept():
    w = Writing(built_in_off=["from-a-newer-app"])
    assert len(never_write.built_in_on(w)) == 4 and w.built_in_off == ["from-a-newer-app"]


def test_the_writer_is_told_only_the_built_in_checks_that_are_on():
    given = rules_for(Writing(built_in_off=["years-of-experience"]), "review")["Settings for QA of documentation"]
    assert [c["name"] for c in given["Checked automatically"]] == [
        c.name for c in never_write.BUILT_IN if c.id != "years-of-experience"]


def test_the_switch_does_not_touch_the_spoken_answer_check_that_leaves_them_all_out():
    assert never_write.find_hits(Writing(), [("t", YEARS)], built_in=False) == []


# --- the screen's edit saves the next version -------------------------------------------------------------------------


async def test_the_screens_edit_of_each_setting_is_the_next_version_and_reads_back(client):
    full = {"limits": {"resume_pages_most": 2, "letter_words_fewest": 200, "letter_words_most": 400, "i_in_a_row": 3,
                       "i_share_percent": 60},
            "files": {"folder": "D:/Packets", "file_pattern": "{kind}_{name}",
                      "file_pattern_unnamed": "{kind}_{version}", "folder_pattern": "{role}", "part_most": 30,
                      "formats": ["docx"]},
            "style_words": {"no-weak-words": ["circle back"], "no-pre-conceding": ["even if I lack"]},
            "built_in_off": ["headcount-flex"]}
    assert (await client.put("/api/v1/profile/writing", json={"data": {}})).json()["version"] == 1
    saved = await client.put("/api/v1/profile/writing", json={"data": copy.deepcopy(full)})
    assert saved.status_code == 200 and saved.json()["version"] == 2
    got = (await client.get("/api/v1/documents")).json()["writing"]
    assert {k: got[k] for k in full} == full
    versions = (await client.get("/api/v1/profile/writing/history")).json()["versions"]
    assert {"changed limits", "changed files", "changed style words"} <= set(versions[0]["changed"])
    assert any(x.startswith("set ") and x.endswith(" off") for x in versions[0]["changed"])
    back = await client.put("/api/v1/profile/writing", json={"data": {"limits": {"resume_pages_most": None}}})
    assert back.json()["version"] == 3
    got = (await client.get("/api/v1/documents")).json()["writing"]
    assert got["limits"]["resume_pages_most"] is None and got["files"] == Writing().files.model_dump()
