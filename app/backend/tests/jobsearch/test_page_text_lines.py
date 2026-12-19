"""A posting read from its opened page keeps its lines (docs/PRD.md 39.29, audit class 13): an embedded description with
no markup is one line, so the page's own description element is taken when it holds the same words with their lines."""

import html
import json

from app.jobsearch.browser import code as browser_code

_SENTENCES = [f"Sentence number {i} says what the work involves in plain words for readers." for i in range(26)]
_FLAT = " ".join(_SENTENCES)  # over 1,500 characters, one line


def _page(description: str, element: str | None, cls: str = "job-description") -> str:
    ld = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "JobPosting",
            "title": "Analyst",
            "description": description,
            "hiringOrganization": {"@type": "Organization", "name": "Example Corp"},
        }
    )
    body = f'<div class="{cls}">{element}</div>' if element is not None else ""
    return (
        f'<html><head><script type="application/ld+json">{ld}</script></head>'
        f"<body><main><h1>Analyst</h1>{body}</main></body></html>"
    )


def _paragraphs(sentences: list[str]) -> str:
    return "".join(f"<p>{html.escape(s)}</p>" for s in sentences)


def test_a_long_one_line_embedded_description_gives_way_to_the_description_element_with_its_lines():
    assert len(_FLAT) > 1500 and "\n" not in _FLAT
    out = browser_code.digest(_page(_FLAT, _paragraphs(_SENTENCES)), "https://careers.example.test/job/1")
    assert out["text"].count("\n") >= 20
    assert out["text_from"] == "description"
    assert " ".join(out["text"].split()) == _FLAT


def test_listing_text_takes_the_same_lines():
    got = browser_code.listing_text(_page(_FLAT, _paragraphs(_SENTENCES)))
    assert got is not None and got.count("\n") >= 20


def test_a_description_element_that_holds_only_a_small_part_is_never_taken():
    out = browser_code.digest(_page(_FLAT, _paragraphs(_SENTENCES[:8])), "https://careers.example.test/job/1")
    assert out["text"] == _FLAT and out["text_from"] == "job_posting"


def test_an_embedded_description_that_has_its_lines_is_kept_as_it_is():
    lined = "\n".join(_SENTENCES)
    out = browser_code.digest(_page(lined, _paragraphs(_SENTENCES)), "https://careers.example.test/job/1")
    assert out["text"] == lined and out["text_from"] == "job_posting"


def test_a_short_one_line_description_is_kept_as_it_is():
    short = " ".join(_SENTENCES[:10])
    out = browser_code.digest(_page(short, _paragraphs(_SENTENCES[:10])), "https://careers.example.test/job/1")
    assert out["text"] == short and out["text_from"] == "job_posting"


def test_an_element_with_other_words_is_not_the_same_posting():
    other = [f"Another paragraph {i} about something else entirely, not in the embedded text." for i in range(30)]
    out = browser_code.digest(_page(_FLAT, _paragraphs(other)), "https://careers.example.test/job/1")
    assert out["text"] == _FLAT


def _job() -> browser_code.Job:
    link = "https://careers.example.test/job/1"
    return browser_code.Job(item_id="i1", kind="read", link=link, domain="example.test", title="Analyst", named=False)


def test_the_opened_page_read_takes_the_same_lines():
    """`_from_page` is the read whose text is stored."""
    got = browser_code._from_page(_page(_FLAT, _paragraphs(_SENTENCES)), _job())
    assert got is not None and got["text"].splitlines() == _SENTENCES


def test_words_the_page_embeds_after_the_element_s_are_kept_behind_its_lines():
    """A page can embed the company's own block behind the description and show it outside the element."""
    about = "About Example Corp: the company says the same few things about itself under every posting."
    got = browser_code._from_page(_page(f"{_FLAT} {about}", _paragraphs(_SENTENCES)), _job())
    assert got is not None and got["text"].splitlines() == [*_SENTENCES, about]


def test_an_element_split_into_other_words_by_its_markup_is_still_the_same_text():
    """A tag inside a word ("1<sup>st</sup>") is a space in some embedded descriptions: the letters are the same."""
    said = [s.replace("Sentence number", "The 1 st sentence number") for s in _SENTENCES]
    shown = "".join(f"<p>{s.replace('1 st', '1<sup>st</sup>')}</p>" for s in said)
    got = browser_code._from_page(_page(" ".join(said), shown), _job())
    assert got is not None and got["text"].count("\n") == len(said) - 1


def test_an_element_that_lacks_words_inside_the_description_is_never_taken():
    got = browser_code._from_page(_page(_FLAT, _paragraphs(_SENTENCES[:12] + _SENTENCES[14:])), _job())
    assert got is not None and got["text"] == _FLAT
