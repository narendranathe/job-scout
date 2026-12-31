# Hard portals: compliance decisions (stream 02)

Decided **2026-12-16**. Every row answers three questions before any code was
written: (a) is there a public, unauthenticated JSON / XML / sitemap endpoint
that the public careers site itself uses without login or bot challenge, (b)
what does `robots.txt` say for that path, (c) what do the public terms say about
automated access. Status vocabulary:

* **collect** - a collector exists and the target is enabled in `targets/portals.json`.
* **manual-only** - an endpoint may exist but robots or terms forbid automated
  reading; the target reports coverage `restricted` with the careers URL.
* **unsupported** - no public, allowed feed exists; the target reports coverage
  `unsupported` with the careers URL.

Nothing here is a legal opinion. "No prohibition found" means the public pages
that could be read were searched, not that the employer has consented. A human
can flip any decision in `targets/local.json` (gitignored). The system never
sends headers other than the generic `JobScoutDirect/1.0 (personal job-search
tool)` user agent, never keeps cookies, and never retries a 401/403/429/challenge
with another route (R2/R3).

## 1. ATS vendors

| Date | ATS type | Status | Collector (`ats` name) | Evidence |
|------|----------|--------|------------------------|----------|
| 2026-12-16 | Eightfold | collect (per tenant) | `portal_eightfold.py` (`eightfold`) | See 1.1. robots.txt on three tenants explicitly allows `/api/apply` and `/api/pcsx`; endpoints answer JSON without login. Which API a tenant serves differs and is a target param, never a fallback. |
| 2026-12-16 | Oracle HCM (Candidate Experience) | collect-capable, no enabled tenant | `portal_oracle_hcm.py` (`oracle_hcm`) | See 1.2. REST resource is public and was verified on one tenant, but that tenant's own terms bar robots and the JPMorgan tenant is unreadable and restricted. Collector ships for employers a human reviews. |
| 2026-12-16 | Taleo | unsupported | none (targets use `portal_unsupported`) | See 1.3. No Taleo tenant is in the employer list and no public, allowed, cookie-free feed was verified. |
| 2026-12-16 | iCIMS | unsupported (vendor API) | `sitemap_jsonld` only if a tenant publishes sitemap + JSON-LD | See 1.4. No public JSON API; HTML-only listing pages. Not probed (no tenant in list). |
| 2026-12-16 | SuccessFactors | unsupported (vendor API) | `sitemap_jsonld` only if a tenant publishes sitemap + JSON-LD | See 1.4. Same as iCIMS. |
| 2026-12-16 | Phenom | unsupported (vendor API) | `sitemap_jsonld` only if a tenant publishes sitemap + JSON-LD | See 1.4. Search widget API needs values taken from the page; not used. |
| 2026-12-16 | Radancy / TalentBrew | manual-only for the vendor search endpoint; sitemap route technically readable | none enabled | See 1.5. The standard `/search-jobs/` path is disallowed by robots.txt (verified on Citi). |

### 1.1 Eightfold

* Endpoints (public careers pages call them with no login):
  `GET /api/apply/v2/jobs?domain=&query=&start=&num=` and detail
  `GET /api/apply/v2/jobs/<id>?domain=`; `GET /api/pcsx/search?domain=&query=&start=&sort_by=`
  and detail `GET /api/pcsx/position_details?position_id=&domain=&hl=en`.
* robots.txt (fetched 2026-12-16 on `explore.jobs.netflix.net`,
  `paypal.eightfold.ai`, `apply.careers.microsoft.com`): `User-agent: * /
  Disallow: / / Allow: /careers / Allow: /api/apply / Allow: /api/pcsx /
  Allow: /api/events ...` so both API prefixes are explicitly allowed.
* Terms: Eightfold's Acceptable Use Policy (https://eightfold.ai/acceptable-use-policy/,
  "Revised Aug 2025") has no clause on crawling or robots; it bars interfering
  with the services, gaining unauthorized access to non-public information and
  reverse engineering, and says a website visitor is deemed a Customer. An older
  CultivateX Terms of Service page (https://eightfold.ai/cultivatex-terms-of-service/,
  reported by search, not read in full) bars robots and spiders for that product.
  Employer-specific terms are recorded per portal below.
* Observed per tenant on 2026-12-16 (through `PoliteClient`):
  Netflix `apply_v2` 200; Microsoft `apply_v2` 403 `{"message": "Not authorized
  for PCSX"}` then `pcsx` 200; PayPal `apply_v2` 403 (reported by the
  foundation brief, not re-requested) and `pcsx` 200; Morgan Stanley `pcsx` 200.
  The collector never retries the other API after a refusal: the target chooses
  `api` once, from this table.
* PayPal: the `pcsx` search answers 200, but PayPal data-engineer coverage
  already comes from the Workday target in `ats.json` (stream 01) and the
  portals file merges by company name, so no second PayPal target is defined
  here (it would replace the Workday one). A distinct-name target in
  `local.json` is the way to add it.
* Posting date: `pcsx` `postedTs`, `apply_v2` `t_create`. Netflix detail pages
  carry a separate display date that does not match `t_create`; `posted_at`
  stays the API timestamp and `first_seen_at` (store-owned) is the real
  freshness signal.

### 1.2 Oracle HCM Candidate Experience

* Endpoint: `GET /hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=<site>,limit=,offset=,keyword="",sortBy=POSTING_DATES_DESC`.
  Shape verified 2026-12-16 on Oracle's own careers tenant
  (`eeho.fa.us2.oraclecloud.com`, site `jobsearch`): HTTP 200, `items[0].TotalJobsCount`,
  `items[0].requisitionList[]` with `Id`, `Title`, `PostedDate`, `PrimaryLocation`,
  `ShortDescriptionStr`. 2 development requests were made to confirm the shape.
* robots.txt on that host: no file (4xx), treated as allowed (RFC 9309, as the client does).
* Terms: Oracle's website terms of use (https://www.oracle.com/legal/terms/;
  the page itself answered 403 to the reader, wording taken from search results)
  prohibit use of any robot, spider, scraper or other automated means on Oracle
  sites without written permission. Oracle's own careers site is an Oracle site,
  so **Oracle-the-employer is manual-only and no target is defined**. No further
  requests were sent to it.
* Customer tenants are governed by the employer's own terms; see JPMorgan below.

### 1.3 Taleo

No request was made. Taleo career sections are per-tenant, the listing search
is a script-driven call that needs state created by the landing page, and the
foundation client deliberately keeps no cookies (R2). Not verified here as a
vendor fact; the decision is conservative and `unsupported`. A tenant that
publishes a sitemap with JSON-LD can use `sitemap_jsonld` after a human review.

### 1.4 iCIMS, SuccessFactors, Phenom

No request was made (none of these vendors hosts a listed employer). Their
public listing pages are HTML or script-rendered, and their JSON search calls
depend on tokens taken from the page. Decision `unsupported` for the vendor
endpoints. Generic alternative implemented and verified on two other portals:
sitemap + JSON-LD (see 1.5 and Wells Fargo), usable for any tenant that
publishes both and whose robots/terms a human has reviewed.

### 1.5 Radancy / TalentBrew and the sitemap route

* Verified on `jobs.citi.com` (2026-12-16): `robots.txt` is `User-agent: * /
  Disallow:/search-jobs/`, which is the vendor search path, so it is not used.
  `/sitemap.xml` answered 200 (7,250 URLs, 2,974 postings) and a posting page
  carried a schema.org `JobPosting` JSON-LD block with `datePosted` and the full
  description. Citi's terms nonetheless prohibit "data scraping" (see Citi row),
  so Citi is manual-only.
* The collector `portal_sitemap.py` (`sitemap_jsonld`) reads only the sitemap
  and the JSON-LD of posting pages (both published for crawlers). It is the
  route used for Wells Fargo.

## 2. Employer portals

| Date | Employer | Status | Collector / target `ats` | Evidence (summary) |
|------|----------|--------|--------------------------|--------------------|
| 2026-12-16 | Microsoft | collect | `eightfold` (`pcsx`) | robots allows `/api/pcsx`; `pcsx` 200 (809 hits for "data engineer"); `apply_v2` 403 so not used; terms: see 2.1 |
| 2026-12-16 | Morgan Stanley | collect | `eightfold` (`pcsx`) | `morganstanley.eightfold.ai` robots allows `/api/pcsx`; `pcsx` search + detail 200; terms: see 2.1 |
| 2026-12-16 | Netflix (stream 01 had it disabled) | collect | `eightfold` (`apply_v2`) | `explore.jobs.netflix.net` robots allows `/api/apply`; search + detail 200 |
| 2026-12-16 | Wells Fargo | collect | `sitemap_jsonld` | `wellsfargojobs.com` robots `Allow: /` + Sitemap; sitemap 200, JSON-LD on postings; terms: see 2.1 |
| 2026-12-16 | PayPal | covered by stream 01 Workday | none here | Eightfold `pcsx` 200 but would duplicate Workday and replace its target; see 1.1 |
| 2026-12-16 | Capital One | covered by stream 01 Workday | none here | `ats.json` Workday target verified by stream 01; nothing added |
| 2026-12-16 | Bank of America | covered by stream 01 Workday (unverified there) | none here | `ats.json` Workday target, not re-verified (Workday 429 from this container) |
| 2026-12-16 | Amazon | manual-only | `portal_unsupported` | Conditions of Use (2026-06-22) bar data mining and robots; `amazon.jobs` now 301-redirects to `atoz.amazon`; robots.txt itself allows; details in 2.2 |
| 2026-12-16 | Google | unsupported | `portal_unsupported` | robots.txt disallows `jobs/results?page=`; no public JSON/RSS/sitemap; script-rendered; details in 2.2 |
| 2026-12-16 | Meta | manual-only | `portal_unsupported` | robots.txt header prohibits automated collection without written permission; details in 2.2 |
| 2026-12-16 | Apple | unsupported | `portal_unsupported` | robots.txt answered 301 (unreadable, treated as disallow); search API needs a session CSRF token; details in 2.2 |
| 2026-12-16 | Uber | manual-only | `portal_unsupported` | robots.txt `disallow: */api/` covers the careers API; details in 2.2 |
| 2026-12-16 | Tesla | manual-only | `portal_unsupported` | Akamai answered 403 Access Denied even for robots.txt; stopped after one request; details in 2.2 |
| 2026-12-16 | Goldman Sachs | manual-only | `portal_unsupported` | robots `Allow: /roles/` then `Disallow: /`; data on a separate API host; Goldman Sachs site terms bar robots; details in 2.2 |
| 2026-12-16 | JPMorgan Chase | manual-only | `portal_unsupported` | Oracle HCM robots.txt answered 302 to an outage page twice (assumed disallow); JPMorgan web terms bar robots, spiders and agents; details in 2.2 |
| 2026-12-16 | Citi | manual-only | `portal_unsupported` | robots `Disallow:/search-jobs/`; Citigroup terms prohibit data scraping; details in 2.2 |

### 2.1 Collected portals: terms evidence

* **Microsoft.** Microsoft Terms of Use (https://www.microsoft.com/en-us/legal/terms-of-use,
  "Last Updated: February 7, 2022") forbid "web scraping, web harvesting, or web
  data extraction methods to extract data from the AI services" and harvesting
  information about others; job postings are neither. The careers page footer is
  rendered by script (no terms link visible to the reader) and no careers-site
  terms were found. Residual risk: Microsoft's careers terms were not readable;
  the decision rests on robots.txt plus the absence of a prohibition.
* **Morgan Stanley.** The terms pages (https://www.morganstanley.com/disclaimers,
  503 to the reader; https://morganstanley.com/terms via search) show no
  automated-access clause; regional site terms bar unauthorized use and
  overburdening. Request volume is capped and throttled to 1 request/second.
* **Netflix.** Netflix Terms of Use (https://help.netflix.com/legal/termsofuse,
  section 1.5 as reported by search) bar robots, spiders and scrapers for "the
  Netflix service" (streaming). The careers portal is a separate Eightfold-hosted
  site (`explore.jobs.netflix.net`) whose robots.txt explicitly allows the API.
  No careers-specific terms were found. Residual risk is noted; flip
  `access.enabled` in `local.json` to stop.
* **Wells Fargo.** wellsfargojobs.com robots.txt: `User-agent: * / Allow: /` and
  a Sitemap line. The General Terms of Use (https://www.wellsfargo.com/privacy-security/terms/)
  prohibit copying, reproducing or republishing portions of the site without
  permission and mention automated violation detection, but name no robots or
  scraping; the careers-site terms page was not found. Only the published
  sitemap and posting JSON-LD are read; descriptions are used locally, not
  republished.

**Read again on 2026-12-30 for the main scraper's Microsoft and Morgan Stanley reader**
(`scrapers/eightfold.py`). Both are private there (section 6), and Direct Sourcing no
longer reads them.

* robots.txt on `apply.careers.microsoft.com` and `morganstanley.eightfold.ai`: unchanged
  (`Disallow: /` with `Allow: /api/pcsx`).
* Microsoft Terms of Use, read in full: no clause on robots outside the AI services. It also
  has a "Personal and Non-Commercial Use Limitation": the services are for personal and
  non-commercial use, and information obtained from them may not be copied, displayed or
  published. It does not say whether the careers site is one of those services.
* Morgan Stanley: the careers site links https://www.morganstanley.com/terms (read in full;
  `www.morganstanley.com/robots.txt` does not disallow it). No clause on robots. It bars
  overburdening the site, allows downloading for personal use, and bars publishing what was
  obtained for commercial or public purposes without written approval.
* What the scrape takes: the search list only, so title, places, department, date and link.
  No description is requested or published. At most one request a second.
* Because of the two publication clauses above, neither is listed in the public feed.

### 2.2 Not collected: evidence

* **Amazon.** `amazon.jobs` 301-redirects to `atoz.amazon/en-us/jobs/search`.
  `atoz.amazon/robots.txt` (fetched) disallows only `/apis/` and `/assets/`, but
  the Conditions of Use at https://atoz.amazon/en-us/conditions-of-use (last
  updated 2026-06-22) list under License and Access "any use of data mining,
  robots, or similar data gathering and extraction tools" and add Agent rules
  (identify as `Agent/<name>`, no circumvention). The earlier public
  `amazon.jobs/en/search.json` is therefore not used. Manual: https://atoz.amazon/en-us/jobs/search?q=data%20engineer
* **Google.** `www.google.com/robots.txt` (fetched) disallows
  `/about/careers/applications/jobs/results?page=` (and `?*&page=`), so only the
  first page of results could be read and its data is embedded in script; no
  public JSON, RSS or job sitemap was found. Unsupported. Manual:
  https://www.google.com/about/careers/applications/jobs/results?q=data%20engineer
* **Meta.** `www.metacareers.com/robots.txt` (fetched) opens with "Collection of
  data on Facebook through automated means is prohibited unless you have
  express written permission from Facebook" and disallows `/ajax/`, `/*.php`,
  `/*cursor=`. Manual-only. Manual: https://www.metacareers.com/jobs?q=data%20engineer
* **Apple.** `jobs.apple.com/robots.txt` answered HTTP 301 to `apple.com`; the
  client treats an unfetchable robots.txt as disallow, and the search API is
  known to need a session CSRF token (not verified). Unsupported. Manual:
  https://jobs.apple.com/en-us/search?search=data%20engineer
* **Uber.** `www.uber.com/robots.txt` (fetched) has `disallow: */api/`, which
  covers the careers search API. Manual-only. Manual: https://www.uber.com/us/en/careers/list/?query=data%20engineer
* **Tesla.** `www.tesla.com/robots.txt` answered HTTP 403 "Access Denied"
  (Akamai edge error page). One request, then stopped; no alternative route was
  tried (R2). Manual-only. Manual: https://www.tesla.com/careers/search/?query=data%20engineer
* **Goldman Sachs.** `higher.gs.com/robots.txt` (fetched): `Allow: /roles/` then
  `Disallow: /` for `*`; job data is served by a different host
  (`api-higher.gs.com`, robots 404) through the site's own script, which is
  outside the allowed path's purpose. `goldmansachs.com/terms-and-conditions`
  answered 403 to the reader; other Goldman Sachs site terms found by search
  (Alumni, Marquee) prohibit robots and spiders. Manual-only. Manual: https://higher.gs.com/roles
* **JPMorgan Chase.** Runs Oracle HCM (`jpmc.fa.oraclecloud.com`, site
  `CX_1001`). `robots.txt` answered HTTP 302 to an Oracle "Unplanned Outage"
  page on two requests on 2026-12-16, so the client assumed disallow (RFC 9309
  for an unreachable robots.txt). JPMorgan Chase web terms (https://www.chase.com/digital/resources/terms-of-use,
  via search) treat use of robots, spiders, scripts and AI agents as
  unauthorized. Manual-only; re-check if the tenant becomes reachable. Manual:
  https://www.jpmorganchase.com/careers
* **Citi.** `jobs.citi.com/robots.txt`: `Disallow:/search-jobs/`. The terms
  link redirects to https://www.citigroup.com/global/terms: "Unauthorized use of
  Citigroup's web sites and systems including but not limited to data scraping
  ... is strictly prohibited". Although the sitemap and JSON-LD were readable
  (2026-12-16), the terms say no. Manual-only. Manual: https://jobs.citi.com/search-jobs?k=data%20engineer

### 2.3 Career pages read by the main scraper (2026-12-30)

These rows are about `scrapers/career_pages.py`, part of the main scraper, not the
Direct Sourcing targets. robots.txt files were fetched and terms pages read on the date
shown.

| Employer | Decision | robots.txt | Terms |
|----------|----------|------------|-------|
| D.E. Shaw | read for the owner only (section 6): one page, `/careers/choose-your-path` | `www.deshaw.com` disallows `/careers/open-roles`, `/recruit/` and some other paths, not this one | Terms of Use (effective 2026-04-10, `/assets/important-disclosure/Terms_and_Conditions_of_Use.pdf`): viewing and copying are allowed for personal, non-commercial use; scraping is barred where robots.txt disallows it; providing the content to third parties is barred, so nothing of it is published |
| Optiver | collect the sitemap and `/join-us/jobs/<department>/<city>/<slug>/` | `www.optiver.com` disallows only `/externalContentView/` and names the sitemap | No website terms of use found (footer, sitemap, notices and disclosures pages). "All Rights Reserved" notice only, so the text is not published |
| State Street | read for the owner only (section 6): the sitemap and posting JSON-LD | `careers.statestreet.com` disallows apply and widget paths and names the sitemap index | The careers site has no terms of its own (its "privacy notices and important information" page was read). The corporate legal disclosure (https://www.statestreet.com/disclosures-and-disclaimers/legal-disclosure) says the site is for the user's own use and that no permission is granted to copy, distribute or modify its material. It names no robots or scraping. Whether that covers a personal job search tool, or the careers subdomain, cannot be told from the text |

State Street's Workday board refuses this scraper. Its careers site was switched on for
the owner's own reading at the owner's request, and the Workday board is no longer asked.
This is the one place where jobs are read on a second site of an employer whose first one
refuses; to stop, set the entry in `config/companies.py` back to `workday` without
`private`, or remove it.

Rules the reader keeps, each with a test in `tests/test_career_pages.py`: robots.txt is
read on every run and obeyed, and nothing else is requested when it cannot be read; at most
one request a second; only the source's own host, and never `/careers/open-roles` or
`/recruit` on D.E. Shaw; 401, 403, 429 and challenge pages end the run; at most 50 new
posting pages a run, the rest on later runs, and such a read closes nothing; a stored
posting still in the sitemap counts as seen without being fetched. The quick sweep, which
the API server runs every few minutes, skips these pages. The text of these postings is
stored for scoring and left out of the public feed; a private employer's postings are left
out altogether (section 6).

## 3. Live-request log (budget 80)

48 requests were made through `PoliteClient` (robots.txt fetches included;
reading public terms pages with the page reader is not counted): robots.txt for
Amazon (`amazon.jobs`, `atoz.amazon`), Microsoft, Oracle tenants, Goldman Sachs
(two hosts), Citi, Netflix, PayPal, Meta, Uber, Tesla, Apple, Google, Wells
Fargo; data requests on Netflix, Microsoft, PayPal, Morgan Stanley, Oracle's own
tenant, Citi (sitemap + one posting), Wells Fargo (sitemap + one posting) and a
3-target end-to-end run of the finished collectors. Every 403 was recorded and
not retried by another route.

## 4. How to add or change a portal

1. Check robots.txt for the exact path and the employer's public terms; add a
   dated row above with evidence.
2. Collectable: add the target to `targets/portals.json` (or `local.json`) with
   an `ats` that matches a registered collector and `access.enabled = true` only
   after a verified request.
3. Not collectable: `ats = "portal_unsupported"`, `params.status` `restricted`
   or `unsupported`, a reason and the careers search URL.

### 4.1 Boards the main scraper reads (`backend/config/companies.py`)

Checked 2026-12-30 with a plain `job-board-check/1.0` user agent. Salesforce and Snowflake
have since become private (section 6): their postings are not in the public feed.

| Company | Feed | robots.txt | Terms and notes |
|---------|------|------------|-----------------|
| Salesforce | Workday, `salesforce.wd12.myworkdayjobs.com`, site `External_Career_Site` | 200: allows `/External_Career_Site/`, disallows only `/refreshFacet/`; the search path under `/wday/cxs/` is not mentioned | https://www.salesforce.com/company/legal/sfdc-website-terms-of-service/ (updated 2025-04-08): no clause on robots or scraping; site content may not be reused without permission. The list holds titles only |
| Snowflake | Ashby public posting API, `api.ashbyhq.com`, board `snowflake` (documented at https://developers.ashbyhq.com/docs/public-job-posting-api) | 401, no file, treated as absent (RFC 9309, as the direct client does) | Residual risk: `www.snowflake.com/en/legal/` answered 403 with a challenge page, so the current website terms were not read and it was not got around. A search summary reports that a 2019 version bars automated tools on pages of the snowflake.com site; the feed is not on that site. To stop, set the entry back to `playwright`, remove `private` and list it in `NOT_COLLECTED` |
| dbt Labs (joined Fivetran), Dagster (joined Prefect) | the Greenhouse board `fivetran` and the Ashby board `prefect`, both read before | `boards-api.greenhouse.io` disallows only `/embed/`; `api.ashbyhq.com/robots.txt` answers 401, no file, treated as absent (RFC 9309) | no new host; the `dagsterlabs` Greenhouse board answered 404 |

## 5. ATS vendors, second pass (2026-12-17)

Decision first, code second: each vendor below got a dated robots.txt and terms check
*before* any collector would have been written. **Outcome: five documented decisions, zero
new collectors.** No vendor offers a compliant public endpoint that a generic, tenant-neutral
collector could use; the one generic route that exists (`sitemap_jsonld`, section 1.5) stays
available per tenant after a human reviews that employer's terms. Robots.txt files were read
through `PoliteClient` (honest user agent, no cookies); terms pages were read with the page
reader or taken from search snippets and are labelled as such. "Not verified" means exactly that.

| Date | ATS type | Status | Collector | Robots.txt evidence (fetched 2026-12-17) | Terms evidence |
|------|----------|--------|-----------|-------------------------------------------|----------------|
| 2026-12-17 | Taleo | unsupported | none | `tbe.taleo.net/robots.txt` HTTP 404 (no rules). A customer tenant (`usf.taleo.net`) could not be reached through the container's network proxy (HTTP 502 at the proxy), so no tenant robots.txt was read | Oracle website terms, https://www.oracle.com/legal/terms/ (403 to the page reader today; wording from the 2026-12-16 search-snippet record in 1.2): robots, spiders and scrapers barred without written permission |
| 2026-12-17 | iCIMS | manual-only | none | `careers-sig.icims.com/robots.txt` HTTP 200: `User-agent: *` / `Disallow: /` | iCIMS Terms of Use, https://www.icims.com/legal/terms-of-use/ (read; modified 2024-04-01; covers icims.com and subdomains): prohibits using "any robot, spider or other automatic device, process, or means to access the Website for any purpose" |
| 2026-12-17 | SuccessFactors | unsupported (no tenant-neutral feed) | none | `jobs.sap.com/robots.txt` HTTP 200: `User-Agent: *` / `Allow: /` and `Disallow:` for the `search`, `keyword`, `query`, `q` and `mylocation` query parameters; `Sitemap: https://jobs.sap.com/sitemap.xml`. `career5.successfactors.com` not reachable (proxy 502) | SAP website terms, https://www.sap.com/about/legal/terms-of-use.html (403 to the page reader; from search snippets only): the version dated 2026-02-26 limits crawling to authorised search engines that follow robots.txt, and some versions bar automated data extraction. Not verified against the full text |
| 2026-12-17 | Phenom | unsupported | none | `careers.snowflake.com/robots.txt` HTTP 200: `User-agent: *` with `Disallow` for `*/apply`, `*/jobcart`, `*/chatbot`, `*/px-widgets` and similar widget paths; `Sitemap: https://careers.snowflake.com/us/en/sitemap.xml` | Phenom terms, https://www.phenom.com/terms--conditions (the page reader got 404 for the older URL and search returned only a truncated snippet): the prohibited-use clause could not be read. Not verified |
| 2026-12-17 | Radancy / TalentBrew | manual-only for the vendor search endpoint | none | `careers.blackrock.com/robots.txt` HTTP 200: `User-agent: *` / `Disallow:/search-jobs/` (the same rule as Citi, section 1.5) | No Radancy website terms found: searching radancy.com (https://www.radancy.com/) surfaced only its B2B software terms, with no scraping clause seen; the old `/terms-of-use/` URL is 404. Tenant terms differ: Citigroup's (https://www.citigroup.com/global/terms, section 2.2) prohibit data scraping; BlackRock's were not read |

### 5.1 Taleo

Career sections are per-tenant (`<client>.taleo.net/careersection/<code>/jobsearch.ftl`,
Oracle's documented URL form); the search is a script-driven call that depends on state
created by the landing page, and the client keeps no cookies (R2). The only robots.txt
that could be read was the vendor's `tbe.taleo.net` (404). Decision: **unsupported**, no
collector. A tenant that publishes a sitemap with JSON-LD can use `sitemap_jsonld` after
review.

### 5.2 iCIMS

Tenant `careers-sig.icims.com` (SIG, a former Playwright target) forbids every path for
every agent, and iCIMS' own terms bar robots and spiders on its website (they do not
mention customer career sites explicitly). Decision: **manual-only**; SIG is a
`portal_unsupported` target with status `restricted`. No other iCIMS tenant is in the
employer list.

### 5.3 SuccessFactors

`jobs.sap.com` (SAP's own SuccessFactors career site) allows `/` except search-parameter
URLs and publishes a sitemap, so a sitemap route is technically readable there; but it is
SAP-the-employer whose website terms limit crawling, and SuccessFactors tenants differ in
host, template and robots. Decision: **unsupported** for a vendor collector; no SAP target
is defined.

### 5.4 Phenom

Phenom tenants (`careers.snowflake.com`) allow job pages and the sitemap but disallow
application and widget paths; the search itself runs through a widget API whose
parameters come from the page (not verified, no request made), which is the kind of value
R2 does not let us scrape out of a page session. Decision: **unsupported**, no collector;
Snowflake is a `portal_unsupported` gap. Its sitemap route needs a human review of
Snowflake's own terms first.

### 5.5 Radancy / TalentBrew

The vendor search path `/search-jobs/` is disallowed by robots.txt on the two tenants
checked (Citi 2026-12-16, BlackRock 2026-12-17). Decision: **manual-only** for the vendor
endpoint, no collector. BlackRock is a `portal_unsupported` gap; the sitemap route needs a
human review of BlackRock's terms first.

### 5.6 Live-request log (budget 150)

137 transport calls were made through `PoliteClient` in total (robots.txt fetches and the
two proxy-refused attempts included): 9 for this section and the first probe (two
greenhouse requests, then robots.txt of seven vendor hosts), 107 for the first
verification pass over every non-Workday target, 2 to re-check one target after a probe bug
(an already percent-encoded slug was encoded twice), and 19 for Workday tenants. Details
and findings: "Coverage breadth and rot-proofing" in `docs/direct-sourcing.md`.

## 6. Private companies in the main scraper

Some sites allow their job list to be read but restrict republishing it. The JobScout feed
and repository are public, so those employers are marked `"private": True` in
`backend/config/companies.py` and their postings are shown to the owner only
(`core/private.py`):

* they are read only where `COLLECT_PRIVATE` is on (the API server, or a local command
  line), never in GitHub Actions, on a loop of their own every `PRIVATE_INTERVAL` seconds
  (6 hours by default, first read a minute after start);
* nothing public includes them: the feed and its counts, the picker lists, the corpus
  snapshot, search, alerts and the Direct Sourcing exports; a run without the switch also
  removes rows stored earlier and rewrites the database file;
* only `GET /api/private/jobs` serves them, to the owner, listed by title match.

**What may be private.** robots.txt allows the requests, no terms bar automated access, the
site does not refuse them, and terms restrict copying or publishing (or it is unclear
whether publishing is allowed). A site that bars automated access or answers 401, 403, 429
or a challenge is not asked, privately or publicly: privacy changes nothing about that.

| Company | Read through | Why private | Left unchecked |
|---------|--------------|-------------|----------------|
| Microsoft | Eightfold | Terms restrict copying and publishing (2.1) | careers-site terms could not be read |
| Morgan Stanley | Eightfold | Terms bar publishing what was obtained (2.1) | |
| D.E. Shaw | its own page | Terms bar providing the content to third parties (2.3) | |
| State Street | its careers site | No permission to copy (2.3) | whether the corporate disclosure covers the careers host; its Workday board refuses (2.3) |
| Salesforce | Workday | Content may not be reused (4.1) | whether Workday's own terms, which bar robots on its sites, cover employer job sites |
| Capital One | Workday | https://www.capitalone.com/digital/terms-conditions/ restricts public display | the same Workday question; whether the page covers the job site |
| Snowflake | Ashby | current website terms could not be read (4.1) | |
| Google | browser page | https://policies.google.com/terms restricts distribution and bars automated access that breaks robots.txt | read only where the browser stage runs; never a page parameter |

Rippling is not collected: no reader exists for its job system.

**Still asked although the check says they should not be.** The classification behind this
section found that these bar automated access or refuse the scraper: PIMCO, CrowdStrike,
NVIDIA, Walmart, Bank of America, Disney, Amex, Target, Deloitte, Adobe, Cisco, Mastercard,
Snap and BNY Mellon (Workday boards); Tower Research Capital, Two Sigma, Hudson River
Trading, Citadel Securities, SIG, Millennium Management, BlackRock, Apple, Amazon, Meta,
Goldman Sachs, Bloomberg and JP Morgan Chase (browser pages). None was made private and
none gained a new request. Removing their readers is the owner's decision.
