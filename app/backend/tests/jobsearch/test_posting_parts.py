"""A posting cut into the outline's text parts by code (docs/PRD.md 30.4, 30.12). Every posting here is made up."""

from app.jobsearch.research import posting_parts as pp
from app.jobsearch.research import requirement_lines as rl

PROSE = """Programs Lead

About the role
We run programs for the public good.

In this role
You will lead a small team and own the yearly plan.
You will also report to the board each quarter.

Requirements:
Seven years of program work.

Preferred Qualifications:
- A master's degree

Compensation and Benefits
Health plan and a retirement match.
The pay range is $90,000 - $115,000 per year.

Why Join Us
Free lunch.
"""


def test_each_part_is_cut_and_description_is_the_whole_text():
    parts = pp.cut(PROSE)
    assert set(parts) == set(pp.PARTS)
    assert parts["description"] == "\n".join(x.strip() for x in PROSE.splitlines() if x.strip())
    assert parts["responsibilities"] == (
        "You will lead a small team and own the yearly plan.\nYou will also report to the board each quarter.")
    assert parts["qualifications"] == "Seven years of program work."
    assert parts["preferred"] == "A master's degree"
    assert parts["compensation"] == "Health plan and a retirement match.\nThe pay range is $90,000 - $115,000 per year."


def test_qualifications_and_preferred_are_the_requirement_lines_cut():
    parts = pp.cut(PROSE)
    split = rl.split(PROSE)
    assert parts["qualifications"] == "\n".join(x.text for x in split if x.part == rl.REQUIRED)
    assert parts["preferred"] == "\n".join(x.text for x in split if x.part == rl.PREFERRED)


def test_responsibilities_take_bullets_and_prose_under_a_duties_heading_and_stop_at_the_next_part():
    text = ("Responsibilities\n- Run the weekly review.\nKeep the roadmap current and talk to users.\n"
            "Qualifications\nA degree.\n")
    assert pp.cut(text)["responsibilities"] == "Run the weekly review.\nKeep the roadmap current and talk to users."


def test_responsibilities_open_at_each_duties_heading_form():
    for heading in ("What you'll do", "Duties", "The role", "In this role", "Key Responsibilities:"):
        assert pp.cut(f"Intro line here.\n{heading}\nOwn the launch plan end to end.\nRequirements\nA degree.\n")[
            "responsibilities"] == "Own the launch plan end to end."


def test_a_duties_heading_with_its_text_after_the_colon_and_a_leading_sentence_keep_their_text():
    assert pp.cut("Duties: lead the team.\nRequirements\nA degree.")["responsibilities"] == "lead the team."
    assert pp.cut("In this role, you will lead the team.\nRequirements\nA degree.")["responsibilities"] == (
        "In this role, you will lead the team.")


def test_an_unknown_group_heading_does_not_end_the_duties():
    text = "Responsibilities\nLeadership\nCoach the team weekly.\nDelivery\nShip each release on time.\n"
    assert pp.cut(text)["responsibilities"] == (
        "Leadership\nCoach the team weekly.\nDelivery\nShip each release on time.")


def test_compensation_is_a_pay_line_wherever_it_stands_and_a_pay_heading_is_no_line():
    text = "About the job\nWe build tools.\nPay range:\n$80,000 - $100,000\nRequirements\nA degree.\n"
    assert pp.cut(text)["compensation"] == "$80,000 - $100,000"


def test_compensation_section_ends_at_the_next_part_and_keeps_the_closing_salary_notice():
    text = ("Benefits\nHealth plan.\nPaid time off.\nQualifications\nA degree.\n"
            "The base salary range for this role is $70,000 - $90,000 per year.\n")
    assert pp.cut(text)["compensation"] == (
        "Health plan.\nPaid time off.\nThe base salary range for this role is $70,000 - $90,000 per year.")


def test_a_part_the_posting_lacks_is_none_and_blank_text_has_no_parts():
    parts = pp.cut("We are a small team. Come and join us to build things that last for a long time.")
    assert parts["responsibilities"] is None and parts["qualifications"] is None
    assert parts["preferred"] is None and parts["compensation"] is None
    assert parts["description"] is not None
    assert pp.cut("  \n ") == dict.fromkeys(pp.PARTS)
    assert pp.cut(None) == dict.fromkeys(pp.PARTS)


def test_the_same_text_gives_the_same_parts():
    assert pp.cut(PROSE) == pp.cut(PROSE)


def _count_splits(monkeypatch) -> list[str | None]:
    calls: list[str | None] = []
    real = rl.split

    def counting(text):
        calls.append(text)
        return real(text)

    monkeypatch.setattr(rl, "split", counting)
    return calls


def test_two_gates_on_one_text_cut_it_once(monkeypatch):
    from types import SimpleNamespace

    from app.jobsearch.gating import posting_terms

    text = PROSE + "\nA line made only for the cut-once test.\n"
    calls = _count_splits(monkeypatch)
    for part in ("responsibilities", "qualifications"):
        gate = SimpleNamespace(id=part, part=part, terms=["plan"], claude_check=False)
        posting_terms.judge(gate, text, None)
    assert len(calls) == 1


def test_the_description_is_answered_without_cutting(monkeypatch):
    from app.jobsearch.gating import posting_terms

    calls = _count_splits(monkeypatch)
    text = PROSE + "\nA line made only for the description test.\n"
    assert posting_terms.part_of(text, "description") == "\n".join(x.strip() for x in text.split("\n") if x.strip())
    assert calls == []
