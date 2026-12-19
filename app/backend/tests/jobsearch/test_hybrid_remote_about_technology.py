"""A posting whose only hybrid or remote word is about technology or method states no way of working (the owner,
2026-12-14: "the word hybrid or remote about technology is not a way of working"; docs/PRD.md 30.2)."""
import pytest

from app.jobsearch.gating import check as gating
from app.jobsearch.measures.pay_place import text_states_a_way


@pytest.mark.parametrize("text", [
    "You will design hybrid cloud and on-premises platforms.",
    "Experience with agile, waterfall, or hybrid delivery methodologies.",
    "Lead hybrid technical delivery teams across the enterprise.",
    "Experience with agile or hybrid project management.",
    "Manage cloud and hybrid identity environments.",
    "Strong hybrid infrastructure and hybrid network architecture skills.",
    "Experience across cloud, on-premises, hybrid and multi-cloud estates.",
    "Built for cloud-native, hybrid and OT environments.",
    "Support secure remote access and remote monitoring for sites.",
    "Maintain remote desktop tooling and remote patient monitoring devices.",
    "Experience in remote sensing and remote diagnostics.",
    "Manage remote state and remote servers.",
    "Improve connectivity in remote and urban locations.",
])
def test_technology_words_state_no_way(text):
    assert text_states_a_way(text) is False


@pytest.mark.parametrize("text", [
    "This is a hybrid role.", "We follow a hybrid work model.", "#LI-Hybrid", "Remote position.",
    "You may work remotely.", "Lead a remote team of analysts.", "We offer a hybrid working model.",
    "Location-based hybrid policy: currently three days on site.",
    "Hybrid cloud experience required. This is a hybrid role, two days on site.",
    "Support remote access for staff; the job is fully remote.",
    "Remote work is available.", "Remote location: Country", "Location: Remote Interview: Teams",
    "Looking for remote management experience.", "A hybrid banking and treasury rotation.",
])
def test_a_way_of_working_is_still_stated(text):
    assert text_states_a_way(text) is True


@pytest.mark.parametrize("text", [
    "We take a hybrid approach to work, with three days in the office.",
    "Our hybrid approach: three days a week in the office",
    "We operate a hybrid system: two days at home.",
    "A flexible, hybrid approach to working.",
    "An agile, hybrid approach to how our people work.",
    "We offer an agile, hybrid working environment.",
    "Embed agile or hybrid ways of working across the studio.",
    "The ability to collaborate in hybrid environments.",
    "Thrive in an agile, hybrid environment.",
    "We keep cloud and hybrid work environments.",
    "Our hybrid solutions for staff include two days at home.",
    "Hybrid deployment, three days a week with the client.",
])
def test_a_hybrid_way_of_working_in_plain_words_is_still_stated(text):
    assert text_states_a_way(text) is True


@pytest.mark.parametrize("text", [
    "Workplace: Hybrid\nTechnology",
    "Hybrid\nCloud Infrastructure",
    "Remote\nSupport the finance team.",
    "Hybrid - Technology",
    "Remote - Data Engineering",
    "Hybrid – Delivery",
    "Platform: Cloud\nHybrid, 3 days a week",
    "Agile, waterfall\nHybrid",
])
def test_a_tag_is_not_joined_to_the_next_line_or_field(text):
    assert text_states_a_way(text) is True


@pytest.mark.parametrize("text", [
    "This position is hybrid and cloud experience is a plus.",
    "This job is remote support for our clinics.",
    "Remote Support Engineer",
    "This is a remote support role.",
    "Your main focus will be providing remote support to our clients.",
    "Remote data entry position",
    "Remote Data Analyst wanted",
    "Remote Site Reliability Engineer",
    "Remote patient access representative",
    "Hybrid technical program manager role",
    "This is a hybrid technical and commercial role.",
    "Hybrid Cloud Engineer",
    "Hybrid project manager",
    "We are a remote and distributed team across the country.",
    "Success in a fully remote or distributed team.",
])
def test_the_words_said_of_the_job_or_before_a_job_title_still_state_a_way(text):
    assert text_states_a_way(text) is True


@pytest.mark.parametrize("text", [
    "Experience with Agile, Waterfall, and hybrid approaches.",
    "Keep cloud, hybrid, and on-premises environments healthy.",
    "Operate hybrid environments across public cloud and data centers.",
    "Run AWS, Azure, and hybrid environments.",
    "Build hybrid retrieval and hybrid search pipelines.",
    "Design hybrid AWS and on-premises solutions.",
    "Know the methods (Agile, Waterfall, Hybrid).",
    "Travel to remote sites and support remote communities.",
    "Experience with remote support tools and imaging software.",
])
def test_more_technology_words_state_no_way(text):
    assert text_states_a_way(text) is False


@pytest.mark.parametrize(("title", "assumed"), [
    ("Test Lead - Hybrid", False), ("Programs Lead (Remote)", False), ("Programs Lead", True),
    ("Planner, Hybrid Cloud Platforms", True),
])
def test_a_way_the_title_states_is_not_replaced_by_the_assumption(title, assumed):
    """The text says hybrid of technology alone, so only the title holds the way: the gate must not assume on-site."""
    subject = gating.Subject(company="Firm", location="Riverton, OH", work_mode=None, comp=None, comp_min=None,
                             comp_max=None, posted=None, found=None, title=title, way_read=True)
    assert gating.way_assumed(subject) is assumed
