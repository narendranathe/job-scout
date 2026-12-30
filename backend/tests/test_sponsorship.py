"""The sponsorship detector (core/sponsorship.py).

-1 the posting says visa sponsorship is not provided, 1 it says it is offered,
0 it says nothing or the answer is unclear. A posting that would be hidden by
mistake costs more than one that stays visible, so anything hedged, conditional
or partial must not be -1.
"""
import json
from pathlib import Path

import pytest

from core.sponsorship import NOT_PROVIDED, OFFERED, UNCLEAR, detect_sponsorship
from scrapers.utils import html_to_text

# --- says not provided ------------------------------------------------------

NOT_PROVIDED_CASES = [
    "We are unable to sponsor work visas for this position.",
    "Please note we will not sponsor visas now or in the future.",
    "This role has no visa sponsorship.",
    "The company cannot sponsor employment visas.",
    "<p>Note: we are unable to sponsor visas.</p>",
    "No problem if you are remote. We are unable to sponsor visas.",
    "We do not discriminate. We are unable to sponsor visas.",
    "Visa sponsorship is not available.",
    "Sponsorship: Not available",
    "No sponsorship.",
    "We don't offer visa sponsorship.",
    "This role does not offer visa sponsorship.",
    "Applicants must be authorized to work in the U.S. without the need for current or "
    "future sponsorship.",
    "You must be authorized to work in the US without sponsorship.",
    "Candidates must not require sponsorship now or in the future.",
    "We are not able to provide immigration sponsorship.",
    "This position is not eligible for employment visa sponsorship.",
    "This position is not eligible for visa sponsorship.",
    "We won't be sponsoring visas for this opening.",
    "Unfortunately, we aren\u2019t able to sponsor visas at this time.",
    "No H-1B sponsorship.",
    "Visa sponsorship will not be offered.",
    "Employment sponsorship is not provided for this role.",
    "We do not provide sponsorship.",
    "We are unable to sponsor at this time.",
    # wording seen in real postings, with made-up employer names
    "This role is not eligible for visa sponsorship, including H-1B transfers.",
    "Authorized to work in the USA (visas sponsorship not available)",
    "Please note we cannot provide sponsorship for this position",
    "We are unable to sponsor or take over sponsorship of an employment visa for this role, "
    "at this time.",
    "Acme will not sponsor applicants for work visas for this role.",
    "This role is not visa eligible.",
    "This role is not eligible for visa",
    "Please note that this specific role is not currently eligible for visa sponsorship.",
    "Please note that immigration sponsorship is not offered for this specific opening.",
    "You must work lawfully in the United States, as Acme does not engage in immigration "
    "sponsorship at this time",
    "We cannot support sponsorship or relocation to the UK for this role",
    "Work authorization that does not require company sponsorship now or in the future.",
    "No visa and no relocation support",
    "Work authorization is required (CPT/OPT is accepted) - visa sponsorship and relocation "
    "is unavailable",
    "Relocation assistance or visa sponsorship will not be provided for this role.",
    "This role does not include employment sponsorship or relocation assistance.",
    "Applicants must have the legal right to work in the country where the position is based, "
    "without the need for visa sponsorship.",
    "We are unable to offer sponsorship.",
    # further forms
    "Visa sponsorship cannot be offered for this role.",
    "Visa sponsorship won't be provided.",
    "Sponsorship for this position isn't available.",
    "We do not offer a visa sponsorship program.",
    "We don't currently sponsor work visas.",
    "We do not sponsor visas or work permits.",
    "We cannot sponsor you for a work visa.",
    "Applicants requiring visa sponsorship will not be considered.",
    "We cannot consider candidates who require sponsorship.",
    "Candidates cannot require visa sponsorship now or in the future.",
    "If you require sponsorship, you are not eligible for this role.",
    "If you require visa sponsorship, we will not be able to consider you.",
    "We are unable to sponsor visas, so only apply if you already have the right to work.",
    "Visa Sponsorship: No",
    "Visa sponsorship available: No",
    "<p><strong>Visa Sponsorship:</strong></p><p>No</p>",
    "<h3>Visa Sponsorship</h3><p>Not available</p>",
    "Is visa sponsorship available? No.",
    "We do not offer visa or tuition sponsorship.",
    "We cannot sponsor visas. Security clearance is required.",
    "Do not apply if you require sponsorship.",
    "Only candidates who do not require sponsorship will be considered.",
    "We are unable to support visa applications.",
    "We are unable to sponsor visas or green cards.",
    "This role does not qualify for visa sponsorship.",
    "At this time we are not offering visa sponsorship.",
    "We are not a visa sponsor.",
    "We are unable to sponsor visas for this role in the U.S. If you have questions, ask us.",
    "We do not sponsor employment-based visas.",
    "We will not be sponsoring H1B visas.",
    "Applicants must be authorized to work without requiring sponsorship.",
    "This role is not sponsorship eligible.",
    "We do not currently have the ability to sponsor visas.",
]


@pytest.mark.parametrize("text", NOT_PROVIDED_CASES)
def test_says_sponsorship_is_not_provided(text):
    assert detect_sponsorship(html_to_text(text)) == NOT_PROVIDED


# --- must stay visible ------------------------------------------------------

STAYS_VISIBLE_CASES = [
    # double negation, restrictions lifted
    "We have never been unable to sponsor strong candidates.",
    "We are not unable to sponsor visas for the right candidate.",
    "There are no visa sponsorship restrictions for this role.",
    "We have no restrictions on visa sponsorship.",
    "No need to worry about visa sponsorship, we have it covered.",
    "We are not only able to sponsor visas, we also cover fees.",
    "You don't need to worry: we sponsor work visas.",
    # offered
    "Visa sponsorship is available for qualified candidates.",
    "Visa sponsorship: We do sponsor visas!",
    "Visa sponsorship is available, but relocation is not provided.",
    "Visa sponsorship is available, relocation is not offered.",
    "We can sponsor visas but cannot cover relocation.",
    "We provide visa sponsorship and relocation is not provided.",
    # not every role, hedged, conditional
    "However, we aren't able to successfully sponsor visas for every role and every candidate.",
    "Visa sponsorship is not available for all roles.",
    "Visa sponsorship is not available for every position.",
    "We are unable to sponsor visas for some roles.",
    "We may not be able to sponsor visas.",
    "We may be unable to sponsor visas for some locations.",
    "Visa sponsorship might not be available.",
    "We cannot guarantee sponsorship.",
    "Sponsorship is not guaranteed.",
    "We generally do not sponsor visas, but exceptions are made.",
    "We are typically unable to sponsor visas for this level.",
    "We are unable to sponsor visas unless you already hold an eligible status.",
    "We cannot sponsor visas except for senior hires.",
    "If the role is performed remotely, we cannot sponsor a visa.",
    "Visa sponsorship is assessed case by case and is not offered automatically.",
    "Whether or not you require sponsorship, we want to hear from you.",
    "We welcome applicants who can work with or without sponsorship.",
    "If you are eligible to work without sponsorship, we encourage you to apply.",
    "If you are currently residing abroad or are eligible to work without sponsorship, we "
    "encourage you to apply and inform us of your status.",
    "Please note the company may not be able to employ candidates who have work "
    "authorization related to certain visa categories, or support future sponsorship.",
    "Acme may but is not obligated to sponsor foreign national employees requiring company "
    "sponsorship.",
    # visa transfers supported
    "The company can support visa transfers but will not sponsor individuals for H-1B cap "
    "applications.",
    "We support H-1B transfers but will not sponsor new H-1B petitions.",
    "H-1B transfers are welcome. We cannot sponsor new visas.",
    # questions
    "Will you now or in the future require sponsorship?",
    "If you require sponsorship, please let us know.",
    "Do you require visa sponsorship? No agencies, please.",
    # export licence, clearance, citizenship: not part of the rule
    "We are unable to sponsor security clearances.",
    "We do not offer security clearance sponsorship.",
    "Clearance sponsorship is not provided.",
    "This position requires a clearance and is not eligible for clearance sponsorship.",
    "Your offer may require authorization to receive technology controlled under US export "
    "laws without sponsorship for an export license.",
    "Candidates must be able to access controlled technology without sponsorship for an "
    "export licence.",
    "You must be authorized to work in the United States.",
    "US citizenship is required.",
    "US citizen only.",
    "Must be a U.S. Person due to export controlled information.",
    "Active TS/SCI clearance required.",
    "Permanent residents and citizens are preferred.",
    # sponsorship of something else
    "We do not sponsor events.",
    "We do not sponsor work events.",
    "We do not offer event sponsorship at this time.",
    "We cannot sponsor conferences or meetups at this time.",
    "We are unable to provide tuition sponsorship.",
    "Tuition sponsorship is not available to contractors.",
    "No conference sponsorship.",
    "You will serve as an executive sponsor, not an individual contributor.",
    "This role does not include sponsorship strategy or booth logistics.",
    "Manage sponsorships without a large budget.",
    "You will run our sponsorship program; no agency support is provided.",
    "No two days are the same for our sponsorship team.",
    "We do not require sponsorship experience.",
    "No sponsorship experience is needed.",
    "Sponsorship packages are not offered to vendors.",
    "Work with Visa, Mastercard and other card networks; no sponsor bank experience needed.",
    "We do not provide sponsorship for conferences.",
    "Sponsorship is not available for this event.",
    # only some kinds of visa, or only some people
    "We do not offer green card sponsorship.",
    "Sponsorship for permanent residency is not available.",
    "H-1B sponsorship is not available, but we can support TN and E-3 visas.",
    "We cannot sponsor visas for interns.",
    "We do not sponsor visas for contract roles.",
    "We are not able to sponsor visas in every country.",
    "We cannot sponsor visas in some countries.",
    "You will manage vendors without sponsorship from leadership.",
    "Candidates who require sponsorship will not be disadvantaged.",
    "No visa? No problem, we offer sponsorship.",
    "",
]


@pytest.mark.parametrize("text", STAYS_VISIBLE_CASES)
def test_anything_else_is_not_reported_as_a_refusal(text):
    assert detect_sponsorship(text) != NOT_PROVIDED


# --- says offered -----------------------------------------------------------

OFFERED_CASES = [
    "Visa sponsorship available.",
    "Visa sponsorship is available for this role.",
    "Visa sponsorship: We do sponsor visas!",
    "Visa Sponsorship: Yes",
    "However, we aren't able to successfully sponsor visas for every role and every "
    "candidate. But if we make you an offer, we will make every reasonable effort to get "
    "you a visa, and we retain an immigration lawyer to help with this.",
    "We sponsor H1B for the right candidate.",
    "We can sponsor your visa.",
    "We sponsor work visas for full-time positions.",
    "We do sponsor and take over sponsorship of employment visas for this role.",
    "We are able to offer visa sponsorship for this role, but do require that someone is "
    "based in Spain.",
    "This role is eligible for visa sponsorship.",
    "We offer visa support and help with your move.",
    "Visa sponsorship & relocation available",
    "<ul><li>Health cover</li><li>Visa sponsorship</li></ul>",
    "\U0001F30E Visa sponsorship",
    "Python Spark Kafka H1B visa sponsor",
    "We do not pay for relocation but we offer visa sponsorship.",
]


@pytest.mark.parametrize("text", OFFERED_CASES)
def test_says_sponsorship_is_offered(text):
    assert detect_sponsorship(html_to_text(text)) == OFFERED


# --- silent or unclear ------------------------------------------------------

UNCLEAR_CASES = [
    None,
    "",
    "We build data pipelines.",
    "Is visa sponsorship available?",
    "We may be able to sponsor visas.",
    "We cannot guarantee that visa sponsorship is available.",
    "Ask your recruiter whether visa sponsorship is available.",
    "For roles that are eligible for visa sponsorship, please keep checking our listings.",
    "You will manage visa applications and our immigration programme.",
    "Project experience with visa transfers and green card sponsorship.",
    "We offer event sponsorship to local communities.",
    "We offer tuition sponsorship.",
    "We sponsor the local football club.",
    "Visa Sponsorship",
    "We work with Visa and Mastercard.",
    "We are unable to sponsor security clearances.",
]


@pytest.mark.parametrize("text", UNCLEAR_CASES)
def test_silent_or_unclear_is_zero(text):
    assert detect_sponsorship(text) == UNCLEAR


# --- a refusal and an offer in one posting ----------------------------------

def test_a_refusal_and_an_offer_together_are_unclear():
    text = "We do sponsor visas.\nUnfortunately we cannot offer visa sponsorship."
    assert detect_sponsorship(text) == UNCLEAR


@pytest.mark.parametrize("refusal", [
    "This role is not eligible for visa sponsorship.",
    "We do not provide sponsorship for this position.",
    "We are unable to arrange or sponsor visas for this programme.",
])
def test_a_refusal_that_names_this_role_wins_over_a_general_offer(refusal):
    assert detect_sponsorship(f"We sponsor visas.\n{refusal}") == NOT_PROVIDED


def test_a_refusal_for_fellows_counts_only_on_a_fellowship():
    text = ("Visa sponsorship: We do sponsor visas!\n"
            "We are not currently able to sponsor visas for fellows.")
    assert detect_sponsorship(text, "Fellows Program, Systems") == NOT_PROVIDED
    # The general offer is all that applies to other postings.
    assert detect_sponsorship(text, "Senior Software Engineer") == OFFERED


@pytest.mark.parametrize("text, title", [
    ("We cannot sponsor visas for interns.", "Data Engineering Intern"),
    ("We do not sponsor visas for contract roles.", "Data Engineer (Contract)"),
])
def test_a_refusal_for_a_kind_of_role_counts_on_that_kind(text, title):
    assert detect_sponsorship(text, title) == NOT_PROVIDED


def test_a_refusal_far_down_a_long_description_is_found():
    text = "We build data pipelines. " * 600 + "We are unable to sponsor visas."
    assert len(text) > 8000
    assert detect_sponsorship(text) == NOT_PROVIDED


# --- the labelled set used to check the direct sourcing knockouts -----------

GOLDEN = Path(__file__).resolve().parents[1] / "direct" / "evalkit" / "golden.jsonl"


def _golden_sponsorship_cases():
    with GOLDEN.open(encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle
                if line.strip() and not line.startswith("#")]
    return [row for row in rows if row.get("group") == "sponsorship_phrasing"]


def test_the_golden_file_holds_sponsorship_cases():
    cases = _golden_sponsorship_cases()
    refused = [c for c in cases if "KO_SPONSORSHIP_REFUSED" in c["expect"].get("reasons", [])]
    assert refused and len(refused) < len(cases)


@pytest.mark.parametrize("case", _golden_sponsorship_cases(), ids=lambda c: c["id"])
def test_golden_sponsorship_cases(case):
    refused = "KO_SPONSORSHIP_REFUSED" in case["expect"].get("reasons", [])
    found = detect_sponsorship(html_to_text(case["description"], cap=None), case["title"])
    assert (found == NOT_PROVIDED) is refused
