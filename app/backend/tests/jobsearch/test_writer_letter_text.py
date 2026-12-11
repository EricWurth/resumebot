"""The composer and facts instruction texts: the letter is in the candidate's own words (docs/PRD.md 43).
Reads the two files from disk; no model call, no database. Synthetic."""

import re
from pathlib import Path

INSTRUCTIONS = Path(__file__).resolve().parents[3] / "instructions"
COMPOSER = (INSTRUCTIONS / "jobsearch.composer.instructions.md").read_text(encoding="utf-8")
FACTS = (INSTRUCTIONS / "jobsearch.facts.instructions.md").read_text(encoding="utf-8")

PLACEHOLDERS = {
    "competency_rows_fewest",
    "competency_rows_most",
    "blocks_fewest",
    "blocks_most",
    "letter_words_fewest",
    "letter_words_most",
}


def flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_composer_keeps_exactly_its_six_placeholders():
    assert set(re.findall(r"\{\{([^}]*)\}\}", COMPOSER)) == PLACEHOLDERS


def test_composer_keeps_the_scope_guard():
    text = flat(COMPOSER)
    assert "Never widen a line's scope, scale, audience or ownership" in text


def test_composer_tells_the_letter_never_to_quote_or_attribute_the_posting():
    text = flat(COMPOSER)
    assert "Never attribute a sentence to the posting and never quote it" in text
    assert "no run of four or more" in text


def test_close_carries_no_measure_of_success():
    text = flat(COMPOSER)
    assert "says nothing about how the work would be measured or judged" in text
    assert "and how success would be measured" not in text


def test_facts_checks_employer_sentences_against_posting_and_research():
    text = flat(FACTS)
    assert "whether or not it names its source" in text
    assert "check it against the posting and the research, never against the master" in text
    assert "traced only for its candidate half" in text
