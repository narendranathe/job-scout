"""Stream 06: canonical URL / id keys and the fuzzy same-posting key (offline, pure)."""

import pytest

from direct.dedupe.urlkeys import (
    canonicalize_url,
    extract_ids,
    fuzzy_match,
    fuzzy_parts,
    fuzzy_similarity,
    location_parts,
    norm_company,
    role_id_keys,
    title_tokens,
)

# (raw url, expected canonical key).  Canonical keys are lower-case host/path?sorted-query
CANON_CASES = [
    # --- Greenhouse (hosted board, new board host, embed, API, company hosted gh_jid)
    ("https://boards.greenhouse.io/acme/jobs/1234567", "boards.greenhouse.io/acme/jobs/1234567"),
    ("https://boards.greenhouse.io/acme/jobs/1234567/", "boards.greenhouse.io/acme/jobs/1234567"),
    ("https://boards.greenhouse.io/acme/jobs/1234567?gh_src=abc123", "boards.greenhouse.io/acme/jobs/1234567"),
    ("HTTPS://Boards.Greenhouse.io/Acme/Jobs/1234567?utm_source=x&utm_medium=y", "boards.greenhouse.io/acme/jobs/1234567"),
    ("http://boards.greenhouse.io/acme/jobs/1234567", "boards.greenhouse.io/acme/jobs/1234567"),
    ("https://job-boards.greenhouse.io/acme/jobs/1234567?gh_src=zz#app", "job-boards.greenhouse.io/acme/jobs/1234567"),
    ("https://careers.acme.example.test/open?gh_jid=555&utm_campaign=q", "careers.acme.example.test/open?gh_jid=555"),
    ("https://careers.acme.example.test/open?utm_campaign=q&gh_jid=555&gh_src=a", "careers.acme.example.test/open?gh_jid=555"),
    ("https://boards-api.greenhouse.io/v1/boards/acme/jobs/1234567", "boards-api.greenhouse.io/v1/boards/acme/jobs/1234567"),
    ("https://boards.greenhouse.io/embed/job_app?for=acme&token=1234567&utm_source=a", "boards.greenhouse.io/embed/job_app?for=acme&token=1234567"),
    # --- Lever
    ("https://jobs.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666", "jobs.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666"),
    ("https://jobs.lever.co/zeta/0F1E2D3C-1111-2222-3333-444455556666/apply?lever-source=LinkedIn", "jobs.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666"),
    ("https://jobs.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666/?lever-origin=applied&lever-source=x", "jobs.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666"),
    ("https://www.jobs.eu.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666?source=Twitter", "jobs.eu.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666"),
    # --- Ashby
    ("https://jobs.ashbyhq.com/ashbyworks/aaaaaaaa-1111-2222-3333-444455556666", "jobs.ashbyhq.com/ashbyworks/aaaaaaaa-1111-2222-3333-444455556666"),
    ("https://jobs.ashbyhq.com/ashbyworks/aaaaaaaa-1111-2222-3333-444455556666/application?utm_source=a", "jobs.ashbyhq.com/ashbyworks/aaaaaaaa-1111-2222-3333-444455556666"),
    ("https://careers.ashbyworks.example.test/jobs?ashby_jid=AAAAAAAA-1111-2222-3333-444455556666&ref=x", "careers.ashbyworks.example.test/jobs?ashby_jid=aaaaaaaa-1111-2222-3333-444455556666"),
    # --- Workday (locale prefix, tenant host move, apply suffix)
    ("https://examplecorp.wd1.myworkdayjobs.com/en-US/jobs/job/San-Jose-CA/Senior-Data-Engineer_R-100001", "examplecorp.wd1.myworkdayjobs.com/jobs/job/san-jose-ca/senior-data-engineer_r-100001"),
    ("https://examplecorp.wd1.myworkdayjobs.com/jobs/job/San-Jose-CA/Senior-Data-Engineer_R-100001/apply", "examplecorp.wd1.myworkdayjobs.com/jobs/job/san-jose-ca/senior-data-engineer_r-100001"),
    ("https://examplecorp.wd1.myworkdayjobs.com/en-GB/jobs/job/x/Role_R-1/apply/autofillWithResume", "examplecorp.wd1.myworkdayjobs.com/jobs/job/x/role_r-1"),
    ("https://examplecorp.wd504.myworkdayjobs.com/jobs/job/San-Jose-CA/Senior-Data-Engineer_R-100001-1?source=LinkedIn", "examplecorp.wd504.myworkdayjobs.com/jobs/job/san-jose-ca/senior-data-engineer_r-100001-1"),
    ("https://wd5.myworkdaysite.com/en-US/recruiting/acmex/careers/job/Remote/Data-Engineer_JR0012345", "wd5.myworkdaysite.com/recruiting/acmex/careers/job/remote/data-engineer_jr0012345"),
    # --- SmartRecruiters
    ("https://jobs.smartrecruiters.com/SmartEx/743999000000001-senior-data-engineer", "jobs.smartrecruiters.com/smartex/743999000000001-senior-data-engineer"),
    ("https://jobs.smartrecruiters.com/SmartEx/743999000000001-senior-data-engineer?trid=abc&utm_source=a", "jobs.smartrecruiters.com/smartex/743999000000001-senior-data-engineer?trid=abc"),
    ("https://api.smartrecruiters.com/v1/companies/smartex/postings/743999000000001", "api.smartrecruiters.com/v1/companies/smartex/postings/743999000000001"),
    # --- other ATSs
    ("https://careers-acme.icims.com/jobs/4321/senior-data-engineer/job?mode=job&iis=Indeed", "careers-acme.icims.com/jobs/4321/senior-data-engineer/job?mode=job"),
    ("https://acme.eightfold.ai/careers/job/123456789?domain=acme.com&utm_source=x", "acme.eightfold.ai/careers/job/123456789?domain=acme.com"),
    ("https://abcd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/98765/?lang=en", "abcd.fa.us2.oraclecloud.com/hcmui/candidateexperience/en/sites/cx/job/98765"),
    ("https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=21000123&lang=en", "acme.taleo.net/careersection/ex/jobdetail.ftl?job=21000123"),
    ("https://apply.workable.com/acmework/j/ABCDEF1234/?source=linkedin", "apply.workable.com/acmework/j/abcdef1234"),
    ("https://acmehr.bamboohr.com/careers/45?source=aWQ9MQ%3D%3D", "acmehr.bamboohr.com/careers/45"),
    ("https://jobs.jobvite.com/acme/job/oAbC123xyz?__jvst=Job+Board", "jobs.jobvite.com/acme/job/oabc123xyz?__jvst=job+board"),
    # --- aggregators
    ("https://www.linkedin.com/jobs/view/senior-data-engineer-at-acme-3812345678?trk=public_jobs&refId=abc", "linkedin.com/jobs/view/senior-data-engineer-at-acme-3812345678"),
    ("https://www.indeed.com/viewjob?jk=0123456789abcdef&from=serp", "indeed.com/viewjob?from=serp&jk=0123456789abcdef"),
    # --- generic noise
    ("https://jobs.example.test/roles/12#apply", "jobs.example.test/roles/12"),
    ("https://jobs.example.test:443/roles/12", "jobs.example.test/roles/12"),
    ("https://jobs.example.test:8443/roles/12", "jobs.example.test:8443/roles/12"),
    ("https://jobs.example.test//roles///12//", "jobs.example.test/roles/12"),
    ("//jobs.example.test/roles/12?ref=a", "jobs.example.test/roles/12"),
    ("jobs.example.test/roles/12", "jobs.example.test/roles/12"),
    ("  https://jobs.example.test/roles/12  ", "jobs.example.test/roles/12"),
    ("https://jobs.example.test/roles/12?b=2&a=1&utm_term=t", "jobs.example.test/roles/12?a=1&b=2"),
    ("https://jobs.example.test/roles/12?a=1&b=2", "jobs.example.test/roles/12?a=1&b=2"),
    ("https://jobs.example.test/", "jobs.example.test"),
    ("https://jobs.example.test", "jobs.example.test"),
    ("https://jobs.example.test/roles/12?gclid=zz&fbclid=yy&mc_cid=1&rx_source=q", "jobs.example.test/roles/12"),
    # --- not usable
    ("", ""), ("   ", ""), ("not a url", ""), ("mailto:someone@example.test", ""), ("https://", ""), (None, ""),
]


@pytest.mark.parametrize("raw,expected", CANON_CASES)
def test_canonicalize_table(raw, expected):
    assert canonicalize_url(raw) == expected


def test_canonicalize_table_size_and_idempotence():
    assert len(CANON_CASES) >= 40
    for _, expected in CANON_CASES:
        if expected:
            assert canonicalize_url("https://" + expected) == expected


def test_tracking_variants_collapse_to_one_key():
    base = "https://boards.greenhouse.io/acme/jobs/1234567"
    variants = [base, base + "/", base + "?gh_src=a", base + "?utm_source=x&utm_medium=y", base.upper(),
                base.replace("https", "http"), base + "#apply", "https://www.boards.greenhouse.io/acme/jobs/1234567"]
    assert len({canonicalize_url(v) for v in variants}) == 1


ID_CASES = [
    ("https://boards.greenhouse.io/acme/jobs/1234567?gh_src=x", ["greenhouse:1234567"]),
    ("https://job-boards.greenhouse.io/acme/jobs/1234567", ["greenhouse:1234567"]),
    ("https://careers.acme.example.test/open?gh_jid=555", ["greenhouse:555"]),
    ("https://boards.greenhouse.io/embed/job_app?for=acme&token=777", ["greenhouse:777"]),
    ("https://boards-api.greenhouse.io/v1/boards/acme/jobs/888", ["greenhouse:888"]),
    ("https://boards.greenhouse.io/acme", []),
    ("https://jobs.lever.co/zeta/0f1e2d3c-1111-2222-3333-444455556666/apply", ["lever:0f1e2d3c-1111-2222-3333-444455556666"]),
    ("https://api.lever.co/v0/postings/zeta/0F1E2D3C-1111-2222-3333-444455556666", ["lever:0f1e2d3c-1111-2222-3333-444455556666"]),
    ("https://jobs.lever.co/zeta", []),
    ("https://jobs.ashbyhq.com/aw/aaaaaaaa-1111-2222-3333-444455556666/application", ["ashby:aaaaaaaa-1111-2222-3333-444455556666"]),
    ("https://careers.example.test/j?ashby_jid=aaaaaaaa-1111-2222-3333-444455556666", ["ashby:aaaaaaaa-1111-2222-3333-444455556666"]),
    ("https://ex.wd1.myworkdayjobs.com/en-US/jobs/job/SJ/Senior-Data-Engineer_R-100001", ["workday:ex:R-100001"]),
    ("https://ex.wd5.myworkdayjobs.com/jobs/job/SJ/Senior-Data-Eng_R-100001-1/apply", ["workday:ex:R-100001"]),
    ("https://ex.wd504.myworkdayjobs.com/jobs/job/SJ/Senior-Data-Eng_JR100001", ["workday:ex:JR-100001"]),
    ("https://ex.wd1.myworkdayjobs.com/jobs/job/SJ/Senior-Data-Eng_JR-0100001-2", ["workday:ex:JR-0100001"]),
    ("https://ex.wd1.myworkdayjobs.com/jobs/job/SJ/Senior-Data-Eng_REQ-55555", ["workday:ex:REQ-55555"]),
    ("https://wd5.myworkdaysite.com/en-US/recruiting/acmex/careers/job/Remote/Data-Engineer_JR0012345", ["workday:acmex:JR-0012345"]),
    ("https://ex.wd1.myworkdayjobs.com/jobs/job/SJ/Senior-Data-Engineer", []),
    ("https://jobs.smartrecruiters.com/SmartEx/743999000000001-senior-data-engineer", ["smartrecruiters:743999000000001"]),
    ("https://api.smartrecruiters.com/v1/companies/smartex/postings/743999000000001", ["smartrecruiters:743999000000001"]),
    ("https://careers-acme.icims.com/jobs/4321/senior-data-engineer/job", ["icims:acme:4321"]),
    ("https://acme.eightfold.ai/careers/job/123456789", ["eightfold:acme:123456789"]),
    ("https://acme.eightfold.ai/careers?pid=123456789&domain=acme.com", ["eightfold:acme:123456789"]),
    ("https://abcd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/98765", ["oracle_hcm:abcd:98765"]),
    ("https://acme.taleo.net/careersection/ex/jobdetail.ftl?job=21000123", ["taleo:acme:21000123"]),
    ("https://apply.workable.com/acmework/j/ABCDEF1234/", ["workable:abcdef1234"]),
    ("https://acmehr.bamboohr.com/careers/45", ["bamboohr:acmehr:45"]),
    ("https://jobs.jobvite.com/acme/job/oAbC123xyz", ["jobvite:oabc123xyz"]),
    ("https://www.linkedin.com/jobs/view/senior-data-engineer-at-acme-3812345678", ["linkedin:3812345678"]),
    ("https://www.linkedin.com/jobs/view/3812345678/", ["linkedin:3812345678"]),
    ("https://www.linkedin.com/jobs/search/?currentJobId=3812345678", ["linkedin:3812345678"]),
    ("https://www.indeed.com/viewjob?jk=0123456789abcdef", ["indeed:0123456789abcdef"]),
    ("https://jobs.example.test/roles/12", []),
    ("not a url", []),
    ("", []),
]


@pytest.mark.parametrize("url,expected", ID_CASES)
def test_extract_ids_table(url, expected):
    assert extract_ids(url) == expected


def test_id_table_size():
    assert len(ID_CASES) >= 30


def test_same_requisition_across_workday_hosts_and_titles_shares_an_id():
    a = extract_ids("https://ex.wd1.myworkdayjobs.com/en-US/jobs/job/Austin/Senior-Data-Engineer_R-100001")
    b = extract_ids("https://ex.wd504.myworkdayjobs.com/jobs/job/Austin-TX/Sr-Data-Eng-Platform_R-100001-1")
    assert a == b == ["workday:ex:R-100001"]


def test_workday_ids_are_scoped_by_tenant():
    a = extract_ids("https://one.wd1.myworkdayjobs.com/jobs/job/x/Role_R-100001")
    b = extract_ids("https://two.wd1.myworkdayjobs.com/jobs/job/x/Role_R-100001")
    assert a != b


def test_role_id_keys_adds_company_scoped_external_id():
    keys = role_id_keys("https://jobs.example.test/r/1", company="Acme, Inc.", ats="evalhub", external_id=" 77 ")
    assert keys == ["ext:evalhub:acme:77"]
    assert role_id_keys("https://jobs.example.test/r/1", company="", ats="evalhub", external_id="77") == []


# --------------------------------------------------------------------------- fuzzy


@pytest.mark.parametrize("raw,expected", [
    ("Acme, Inc.", "acme"), ("ACME Corporation", "acme"), ("The Acme Company", "acme"), ("Acme LLC", "acme"),
    ("Acme.com", "acme"), ("Goldman Sachs & Co.", "goldman sachs"), ("Caf\u00e9 Ltd", "cafe"), ("", ""),
    ("Acme Labs", "acme labs"), ("Inc", "inc"),
])
def test_norm_company(raw, expected):
    assert norm_company(raw) == expected


@pytest.mark.parametrize("a,b,same", [
    ("Senior Data Engineer", "Sr. Data Engineer", True),
    ("Senior Data Engineer", "Data Engineer, Senior", True),
    ("Senior Data Engineer", "Senior Data Engineer - Remote (US)", True),
    ("Senior Data Engineer", "Senior Data Engineer (m/f/d)", True),
    ("Senior Data Engineer", "Senior Data Engineer #12345", True),
    ("Senior Machine Learning Engineer", "Senior ML Engineer", True),
    ("Data Engineer II", "Data Engineer 2", True),
    ("Senior Data Engineer", "Senior Data Engineers", True),
    ("Senior Data Engineer, Payments", "Senior Data Engineer, Risk", False),
    ("Senior Data Engineer", "Staff Data Engineer", False),
    ("Data Engineer II", "Data Engineer III", False),
    ("Senior Data Engineer", "Senior Analytics Engineer", False),
    ("Senior Data Engineer", "Senior Data Engineer, Platform", False),
    ("Senior Data Engineer", "Senior Data Scientist", False),
])
def test_title_token_sets(a, b, same):
    assert (title_tokens(a) == title_tokens(b)) is same


def test_title_tokens_drop_words_that_only_repeat_the_location():
    assert title_tokens("Senior Data Engineer, Austin", "Austin, TX") == title_tokens("Senior Data Engineer")
    # but never reduce a title to fewer than two tokens
    assert len(title_tokens("Austin Engineer", "Austin, TX")) == 2


@pytest.mark.parametrize("loc,cities,remote", [
    ("Austin, TX", {"austin"}, False),
    ("Austin, Texas, United States", {"austin"}, False),
    ("Austin, TX, USA", {"austin"}, False),
    ("New York City", {"new york"}, False),
    ("NYC", {"new york"}, False),
    ("Remote", set(), True),
    ("Remote - US", set(), True),
    ("United States (Remote)", set(), True),
    ("Remote; Austin, TX", {"austin"}, True),
    ("Berlin, Germany | Austin, TX", {"berlin", "austin"}, False),
    ("TX", set(), False),
    ("United States", set(), False),
    ("", set(), False),
])
def test_location_parts(loc, cities, remote):
    assert location_parts(loc) == (frozenset(cities), remote)


def _fk(company, title, loc=""):
    return fuzzy_parts(company, title, loc)


MATCH_CASES = [
    # same posting through another source
    (_fk("Acme, Inc.", "Senior Data Engineer", "Austin, TX"), _fk("Acme", "Sr. Data Engineer", "Austin, Texas, United States"), "fuzzy"),
    (_fk("Acme", "Senior Data Engineer", "Remote"), _fk("ACME Inc", "Senior Data Engineer - Remote (US)", "Remote, US"), "fuzzy"),
    (_fk("Acme", "Senior ML Engineer", "Remote"), _fk("Acme", "Senior Machine Learning Engineer", "Remote"), "fuzzy"),
    (_fk("Acme", "Senior Data Engineer", ""), _fk("Acme", "Senior Data Engineer", "Austin, TX"), "fuzzy_no_location"),
    (_fk("Acme", "Senior Data Engineer", "Austin, TX; Remote"), _fk("Acme", "Senior Data Engineer", "Remote"), "fuzzy"),
    # near-identical but different roles: must not merge
    (_fk("Acme", "Senior Data Engineer, Payments", "Remote"), _fk("Acme", "Senior Data Engineer, Risk", "Remote"), None),
    (_fk("Acme", "Senior Data Engineer", "Austin, TX"), _fk("Acme", "Senior Data Engineer", "Seattle, WA"), None),
    (_fk("Acme", "Senior Data Engineer", "Remote"), _fk("Acme", "Senior Data Engineer", "New York, NY"), None),
    (_fk("Acme", "Senior Data Engineer", "Austin, TX"), _fk("Acme", "Staff Data Engineer", "Austin, TX"), None),
    (_fk("Acme", "Data Engineer II", "Austin, TX"), _fk("Acme", "Data Engineer III", "Austin, TX"), None),
    (_fk("Acme", "Senior Data Engineer", "Austin, TX"), _fk("Acme Labs", "Senior Data Engineer", "Austin, TX"), None),
    (_fk("Acme", "Senior Data Engineer", "Austin, TX"), _fk("Other", "Senior Data Engineer", "Austin, TX"), None),
    # not enough information to compare
    (_fk("", "Senior Data Engineer", "Austin, TX"), _fk("", "Senior Data Engineer", "Austin, TX"), None),
    (_fk("Acme", "Engineer", "Austin, TX"), _fk("Acme", "Engineer", "Austin, TX"), None),
]


@pytest.mark.parametrize("a,b,expected", MATCH_CASES)
def test_fuzzy_match_table(a, b, expected):
    assert fuzzy_match(a, b) == expected
    assert fuzzy_match(b, a) == expected  # symmetric


def test_fuzzy_similarity_is_diagnostic_only():
    same = fuzzy_similarity(_fk("Acme", "Senior Data Engineer", "Austin, TX"), _fk("Acme", "Sr. Data Engineer", "Austin, TX"))
    team = fuzzy_similarity(_fk("Acme", "Senior Data Engineer, Payments", "Remote"), _fk("Acme", "Senior Data Engineer, Risk", "Remote"))
    city = fuzzy_similarity(_fk("Acme", "Senior Data Engineer", "Austin, TX"), _fk("Acme", "Senior Data Engineer", "Seattle, WA"))
    assert same == 1.0 and 0 < team < 1.0 and city == 0.5
    assert fuzzy_similarity(_fk("A", "Senior Data Engineer"), _fk("B", "Senior Data Engineer")) == 0.0


def test_fuzzy_key_string_is_stable():
    k = fuzzy_parts("Acme, Inc.", "Sr. Data Engineer (Remote)", "Remote - US")
    assert k.key == "acme|data engineer senior||r"
    assert k.usable and k.location_known
