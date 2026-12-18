# MCP Discovery Report — Step 14A

**Date:** 2026-12-18
**Scope:** Investigate nine candidate MCP providers for the Sponsored Job
Engine. Determine whether each offers a genuine, usable MCP server and
classify the integration surface.
**Method:** WebSearch + WebFetch against official documentation, GitHub
repositories, MCP registry listings, and Anthropic's connector directory.
No code, `.mcp.json`, or `.env` changes were made. No MCP servers were
registered or connected.

---

## Summary table

| # | Provider | Classification | Verified endpoint/package | Auth | Available tools | Pricing | Sponsorship capabilities | Evidence / source | Limitations |
|---|---|---|---|---|---|---|---|---|---|
| 1 | AIExpatJobs (`aiexpatjobs.com`) | **WEBSITE_ONLY** | none | n/a | none | n/a | Curated site claims UK Home Office / IND register matching; no API/MCP exposed | [aiexpatjobs.com](https://aiexpatjobs.com) job board | No MCP, no public API, no GitHub repo. Methodology is manual + LLM-assisted per-site |
| 2 | OfferMagnet (`offermagnet.io`, *not* `.ai`) | **VERIFIED_MCP** | `https://offermagnet.io/mcp` (Streamable HTTP) | None required | `search_jobs`, `get_job`, `check_visa_sponsorship`, `job_market_stats`, `apply_with_offermagnet` | Free, no sign-up; 60 req/min/IP, 10-min response cache | Dedicated `check_visa_sponsorship` tool returns yes/no/unknown plus the deciding sentence from the posting | Official MCP Registry entry `io.offermagnet/jobs` v1.0.0; [offermagnet.io/developers](https://offermagnet.io/developers) | `apply_with_offermagnet` is out of scope for read-only job search (Phase B territory) |
| 3 | WorldRole (`worldrole.work`) | **VERIFIED_MCP** | `https://mcp.worldrole.work/mcp` (Streamable HTTP) | None for guest (20 jobs/day); `Bearer <key>` for free registered accounts (50 jobs/day, 30 req/min) | `boardwork_start`, `search_jobs`, `get_jobs`, `search_companies`, `get_company`, `get_profile`, `update_profile`, `delete_profile`, `get_usage`, `create_referral_link` (10 tools per latest docs) | Free (guest + registered tiers only; no paid plan, no payment tools) | Lists include "visa-sponsored jobs abroad" sourced from Greenhouse/Lever/Ashby/Himalayas/Jobicy/Arbeitnow; no dedicated visa tool | Repo: [github.com/zzn199216/worldrole-mcp](https://github.com/zzn199216/worldrole-mcp); MCP Registry `io.github.zzn199216/worldrole` v1.0.0; setup doc at `worldrole.work/setup.md` | Some tool results stay ambiguous ("missing language/country/visa/salary conditions must not be treated as satisfied") |
| 4 | FindYourCareer (`findyourcareer.io`) | **VERIFIED_MCP** | `https://findyourcareer.io/mcp` (Streamable HTTP) | OAuth via `clerk.findyourcareer.io` | (Not enumerated in fetched docs but described as search + read full job details, with role/country/remote/visa/salary/experience/freshness/clearance filters) | Free (jobs >7 days old in full; last 7 days return title/tags only); Career Pass $20/mo or $4.92/mo billed $59/yr; $1 for 7-day trial; paid 7-day trial available | First-class `visa_sponsorship` filter (true/false/null) read from posting text; worldwide-remote and US `eligible_state` (ISO 3166-2) filters | MCP Registry `io.findyourcareer/jobs` v1.0.2; [findyourcareer.io/settings/integrations/mcp](https://findyourcareer.io/settings/integrations/mcp); ChatGPT connector | Free tier withholds company/location/apply-link on recent jobs; OAuth signup required; field is `null` (not guessed) when posting is silent on sponsorship |
| 5 | LazeeDev (`lazee.dev`) | **VERIFIED_MCP** | `https://lazee.dev/mcp` (Streamable HTTP) | OAuth 2.1 with PKCE (browser sign-in; no API key) | `search_jobs`, `get_job`, `list_job_filters`, `get_job_stats` | Free 100 calls/month; Pro 5,000 calls/month; resets 1st of month UTC | No dedicated visa tool; filters are role/level/region/workplace/platform/pay | Repo: [github.com/TusharSoni014/lazee-dev-gemini-extension](https://github.com/TusharSoni014/lazee-dev-gemini-extension); [lazee.dev/mcp-server](https://lazee.dev/mcp-server) | Read-only (no profile, no applications); job data refreshed every 12 hours from company career pages |
| 6 | SponsorFinder (`sponsorfinder.io`) | **VERIFIED_MCP** | `https://mcp.sponsorfinder.io/mcp` (Streamable HTTP) | None (server-side holds the upstream `x-api-key`) | `check_sponsor_license`, `search_sponsors`, `get_sponsor_details`, `get_register_info`, `check_salary_threshold` (5 tools) | Free for clients; upstream licence is server-side | UK Home Office register + NL IND register proxy; salary-vs-threshold checks | Repo: [github.com/alirezahamid/sponsor-finder-mcp](https://github.com/alirezahamid/sponsor-finder-mcp); MCP Registry `io.sponsorfinder/mcp` v1.0.0; published 2026-07-05 | **Third-party proxy of IND HTML + gov.uk CSV.** Project rule prefers official government data sources; this duplicates data we already fetch directly |
| 7 | HuntUKVisaSponsors (`huntukvisasponsors.com`) | **VERIFIED_MCP** *(paid-only)* | `https://api.huntukvisasponsors.com/mcp/v1` (Streamable HTTP) | `Bearer <api_key>` (same key as REST; Pro plan required) | 17 tools: `search_jobs`, `search_companies`, `get_job`, `get_company`, `get_company_visa_stats`, visa-route checks, bookmarks, alerts | Free £0/mo (no MCP); **Pro £60/yr** required for MCP access (7,000 credits/mo); Agency £160k credits/mo | Sponsor scoring per employer; per-route checks (Skilled Worker, ICT, Scale-up); explicit `cannot_sponsor`, `right_to_work`, `security_vetting` flags | [huntukvisasponsors.com/mcp](https://huntukvisasponsors.com/mcp); previously confirmed in CLAUDE.md (2026-12-12) as endpoint that returns 401 without Bearer | **Paid-only.** Project rule "Do not make paid API calls" excludes this without explicit user approval. 5 credits per `search_jobs`, 1–3 per detail lookup |
| 8 | Simplify (`simplify.jobs`) | **VERIFIED_MCP** | `https://mcp.simplify.jobs/mcp` (Streamable HTTP) | Simplify account (two scopes: read-only default; apply+update opt-in) | Read matches/resumes/preferences/Job Tracker; save jobs; tailor resume copies; submit Autopilot applications | Free accounts: 25 searches/day, 40 detail opens, 3 resume edits, 70 total/day, reset midnight PT; Simplify+ removes daily limits + 100 Autopilot credits/wk | Company-level sponsorship (often missing/unverified); "Turn on Sponsors H1B" toggle on job board | [simplify.jobs](https://simplify.jobs) help/blog (Nov 20–21 2026 launch, updated Dec 16 2026) | **Applies on user's behalf** — out of scope for read-only job search; better matched to Phase B (resume tailoring + application submission) |
| 9 | Indeed (`indeed.com`) | **VERIFIED_MCP** *(Claude-only beta)* | `https://mcp.indeed.com/claude/mcp` (Streamable HTTP) | OAuth with an Indeed account | `search_jobs`, `get_job_details`, `Get Resume`, `Get Company Data` (4 tools per Indeed docs; Anthropic connector listing shows 2) | Free; per-user account, not bulk | Returns `application_url` on each result; no dedicated visa tool | [docs.indeed.com/mcp](https://docs.indeed.com/mcp); Anthropic connector [claude.com/marketplace/connectors/indeed](https://claude.com/marketplace/connectors/indeed) | **Beta.** "Works only with Claude connectors" — no general MCP clients. **"Apply with Claude" is misleading** — the connector only returns apply URLs; it does not submit applications. Indeed ToS bar bot/AI scraping (updated 2026-09-29). No public Indeed Jobs API in 2026 |

---

## Per-provider findings

### 1. AIExpatJobs — WEBSITE_ONLY

Searches for `"AIExpatJobs" MCP server`, `"aiexpatjobs.com" jobs API`,
and `"AI Expat Jobs" jobs platform sponsorship` produced no MCP
results, no GitHub repositories, and no API documentation. The site
itself is a curated job board that matches postings against the UK
Home Office sponsor register and Dutch IND public register manually,
publishing an `/about/` methodology page and a weekly newsletter
("Transfer Learning"). It is not a data source and does not expose a
machine-readable API or MCP server.

- **Status:** WEBSITE_ONLY
- **Integration action:** None — there is nothing to wire up.

### 2. OfferMagnet — VERIFIED_MCP

OfferMagnet is published in the official MCP Registry as
`io.offermagnet/jobs` v1.0.0, first seen 2026-11-08, on the 2025-11-25
protocol. The endpoint `https://offermagnet.io/mcp` is a Streamable
HTTP server that requires no authentication, with a 60 req/min/IP cap
and a 10-minute response cache. Five tools are documented:

- `search_jobs` — country, contract type, remote, **visa sponsorship**,
  employer, posting-age filters; returns quoted sentence per posting.
- `get_job` — full text of one posting.
- `check_visa_sponsorship` — paste any posting text; returns
  yes/no/unknown plus the deciding sentence.
- `job_market_stats` — live counts.
- `apply_with_offermagnet` — returns a link where OfferMagnet tailors
  and applies the user's resume.

This is the **closest match to the project's needs**: a free,
no-auth, visa-aware job search tool. `apply_with_offermagnet` is
explicitly Phase B / resume-tailoring territory and should be ignored
when wiring read-only Mode A.

### 3. WorldRole — VERIFIED_MCP

WorldRole's MCP server at `https://mcp.worldrole.work/mcp` is published
in the official MCP Registry as `io.github.zzn199216/worldrole` v1.0.0.
Guest access requires no API key and is limited to 20 unique jobs/day,
3 summaries per search, 30 records/day, 2 MiB response cap, 6 req/min.
Free registered accounts (Bearer key via `Authorization` header) get
50 jobs/day, 10 summaries per search, 20 MiB cap, 30 req/min with 2
concurrent in-flight. The setup doc lists 10 tools: `boardwork_start`,
`search_jobs`, `get_jobs`, `search_companies`, `get_company`,
`get_profile`, `update_profile`, `delete_profile`, `get_usage`,
`create_referral_link`. Job sources are Greenhouse, Lever, Ashby,
Himalayas, Jobicy, Arbeitnow. The "visa-sponsored jobs abroad"
category is a first-class filter.

WorldRole's docs are explicit about ambiguous results — *"missing
language/country/visa/salary conditions must not be treated as
satisfied; preference weights are sorting hints only, not hiring
probability"* — which aligns with the project's evidence-rather-than-
guess policy.

### 4. FindYourCareer — VERIFIED_MCP

FindYourCareer publishes `https://findyourcareer.io/mcp` as
`io.findyourcareer/jobs` v1.0.2 (MCP Registry, published 2026-11-12).
Auth is OAuth via `claude.findyourcareer.io` (Clerk). The connector
exposes the platform's structured job filters — title, company,
country (ISO 3166-1), work arrangement (remote/hybrid/onsite),
worldwide remote, **`visa_sponsorship=true`**, no-clearance,
`eligible_state` (ISO 3166-2), salary, experience, employment type,
freshness, ghost-job signals, expired deadlines. The free tier
returns full job details for jobs older than 7 days and only
title/tags for the last 7 days (no company, location, or apply link
on the most recent listings). The Career Pass ($20/mo or
$4.92/mo-billed-$59/yr; $1 for a 7-day trial) unlocks the most recent
jobs at 5,000 unique/month, 1,000 newly unlocked per rolling 24h.
The site notes that visa sponsorship is only known when the posting
explicitly states it; otherwise the field is `null` (not guessed).

### 5. LazeeDev — VERIFIED_MCP

LazeeDev's MCP server is `https://lazee.dev/mcp` (Streamable HTTP,
OAuth 2.1 with PKCE). Four read-only tools: `search_jobs`, `get_job`,
`list_job_filters`, `get_job_stats`. Free 100 calls/month; Pro 5,000
calls/month. The data is sourced from company career pages and
refreshed every 12 hours, tagged by role, seniority, region, and
workplace. There is no dedicated visa-sponsorship tool, but the
filter surface and ATS-direct sourcing make it a useful secondary
source for tech roles where sponsorship isn't the primary signal.

### 6. SponsorFinder — VERIFIED_MCP (but duplicative)

SponsorFinder is a third-party MCP server at
`https://mcp.sponsorfinder.io/mcp` (Streamable HTTP, no client auth —
the upstream API key is held server-side). Five tools:
`check_sponsor_license`, `search_sponsors`, `get_sponsor_details`,
`get_register_info`, `check_salary_threshold`. The repo
`github.com/alirezahamid/sponsor-finder-mcp` confirms the underlying
data sources are the UK Home Office register and the NL IND public
register — **the same two registers we already fetch directly in
`src/uk_sponsor_register.py` and `src/nl_sponsor_register.py`**.

Per the project rule quoted in `CLAUDE.md`: *"do not scrape unofficial
sources when authoritative government data is available."* The
SponsorFinder MCP is a third-party proxy of those authoritative
sources. Adding it would duplicate functionality without buying
anything we don't already have. The one capability SponsorFinder
adds is `check_salary_threshold` (Skilled Worker minimum) — useful
but a single-purpose tool that doesn't justify the integration.

### 7. HuntUKVisaSponsors — VERIFIED_MCP (paid-only)

The endpoint `https://api.huntukvisasponsors.com/mcp/v1` (Streamable
HTTP, Bearer auth) is documented and live, with 17 tools covering
jobs, companies, visa history, bookmarks, alerts. Pro plan is
£60/year (7-day free trial; 3 months free for `.ac.uk` emails) and
includes 7,000 MCP/REST credits/month; Agency is 160,000/month. The
free tier (£0/mo) does **not** include MCP integration — confirmed
both in their pricing page and in our prior CLAUDE.md note (the
2026-12-12 investigation found that the same endpoint returns HTTP
401 without a Bearer token).

The project rule *"Do not make paid API calls"* is binding without
explicit user approval, so this MCP is **wireable only after the user
opts in to a paid Pro plan**. Until then, treat as out of scope.

### 8. Simplify — VERIFIED_MCP

Simplify launched `https://mcp.simplify.jobs/mcp` on 2026-11-20
(updated 2026-12-16). The connector reads a user's Simplify account:
matches, resumes, preferences, Job Tracker. With permission, it can
save jobs, tailor resume copies, and submit Autopilot applications on
the user's behalf. Free accounts connect but are capped at 25
searches/day, 40 job-detail opens, 3 resume edits, 70 total actions
per day (reset midnight PT). Simplify+ removes the daily limits and
adds 100 Autopilot credits/week.

**Two scoping notes:**
1. Simplify's MCP can *apply on your behalf* — that is Phase B
   (resume tailoring + submission) territory, not read-only Mode A.
2. Their visa-sponsorship data is "company-level and often
   missing/unverified" per their own docs, so even the read-only
   subset is weaker than OfferMagnet's per-posting analysis.

Wire-up recommendation: defer until Phase B.

### 9. Indeed — VERIFIED_MCP (Claude-only beta)

Indeed's MCP connector is at `https://mcp.indeed.com/claude/mcp`
(Streamable HTTP, OAuth with an Indeed account). Documented tools
(per Indeed's own `docs.indeed.com/mcp`): Job Search, Job Detail,
Get Resume (from your Indeed profile), Get Company Data. Anthropic's
connector directory shows only `search_jobs` and `get_job_details`,
so the tool surface is still in flux. Setup is "Claude connectors
only" — there is no general MCP-client support.

Three real limitations:

1. **Beta** — subject to change at any time.
2. **No real apply** — *"Apply with Claude" is misleading; the
   connector only returns apply URLs*, not submissions.
3. **Terms bar scraping** — Indeed updated their ToS on 2026-09-29
   to bar bots / AI agents from scraping the public site without
   written permission. Their public jobs API was retired years ago;
   the only bulk access today is via partner APIs that require a
   written partnership agreement.

Useful only as a *secondary* consumer signal for jobs already on
other sources; not worth integrating alongside JobDataLake + Apify
+ OfferMagnet + WorldRole.

---

## Recommendations

### 1. Which MCP servers are ready to integrate?

| Provider | Ready? | Why |
|---|---|---|
| OfferMagnet | ✅ Yes | No auth, free, official MCP Registry entry, has a dedicated visa tool |
| WorldRole | ✅ Yes | No auth for guest tier, official MCP Registry entry, free, multi-ATS source |
| LazeeDev | ✅ Yes | OAuth + 100 free calls/month, official docs, career-page-direct tech data |
| FindYourCareer | ✅ Yes (with caveat) | OAuth required, free tier limited to >7-day-old jobs; useful as a secondary signal |
| SponsorFinder | ⚠️ Conditional | Functional, but duplicates `uk_sponsor_register` + `nl_sponsor_register` |
| HuntUKVisaSponsors | ❌ No (paid) | Requires £60/yr Pro plan — violates "no paid API calls" |
| Simplify | ❌ Defer | Out of scope for Mode A; Phase B territory (auto-apply) |
| Indeed | ❌ No | Claude-only beta, no real apply, ToS restricts scraping |
| AIExpatJobs | ❌ No | No MCP server exists |

### 2. Which require credentials?

| Provider | Credential needed | When |
|---|---|---|
| LazeeDev | OAuth 2.1 PKCE (browser sign-in) | Every connection — but free tier is sufficient |
| FindYourCareer | OAuth via Clerk | Every connection — free tier sufficient, Career Pass optional |
| Simplify | Simplify account (OAuth) | Free tier is sufficient |
| Indeed | Indeed account OAuth | Required for the beta |
| SponsorFinder | None at the client | Server holds the upstream key |
| OfferMagnet | None | — |
| WorldRole | None for guest, optional Bearer for registered quota | — |
| HuntUKVisaSponsors | **Bearer token, paid plan** | Blocking |

### 3. Which support sponsorship verification?

| Provider | Sponsorship capability | Quality |
|---|---|---|
| OfferMagnet | `check_visa_sponsorship` per posting | **Best** — returns the deciding sentence verbatim |
| FindYourCareer | `visa_sponsorship=true` filter (read from posting text) | Strong — explicit field; `null` when silent |
| HuntUKVisaSponsors | Per-employer sponsor score + per-route checks (Skilled Worker, ICT, Scale-up) + `cannot_sponsor` / `right_to_work` / `security_vetting` flags | **Strongest**, but paid-only |
| SponsorFinder | UK Home Office register + NL IND register proxy + salary threshold | Strong (UK/NL only; US not covered) |
| WorldRole | "Visa-sponsored jobs abroad" category | Medium — aggregated category, not a per-posting check |
| Simplify | "Turn on Sponsors H1B" toggle | **Weak** — company-level; "often missing/unverified" per their docs |
| LazeeDev | None dedicated | N/A — career-page-direct, no sponsorship field |
| Indeed | None dedicated | N/A — returns apply URLs only |
| AIExpatJobs | n/a (no API) | n/a |

### 4. Which should be avoided?

- **Indeed** — Claude-only beta, "Apply with Claude" is misleading,
  ToS bars scraping, no public jobs API. We already source from
  JobDataLake + Apify.
- **HuntUKVisaSponsors** — paid-only (Pro £60/yr). The 2026-12-12
  investigation confirmed HTTP 401 without Bearer; the docs now
  confirm the free tier doesn't include MCP.
- **Simplify** — submits applications on the user's behalf. Right
  product, wrong phase (this is Phase B resume-tailoring-and-apply
  work, not Phase A read-only search).
- **SponsorFinder** — duplicates `uk_sponsor_register` +
  `nl_sponsor_register`, which we already build directly from the
  authoritative gov.uk CSV and IND HTML. Adds a third-party proxy
  that violates the project rule against scraping unofficial
  sources when authoritative ones are available.

### 5. Recommended integration order

Phase A (read-only job search, free, sponsorship-aware):

1. **OfferMagnet** — first. The `check_visa_sponsorship` tool is the
   only one in the candidate set that returns the deciding sentence
   verbatim, which fits the project's "evidence quoted from the
   posting" rule for `sponsored_jobs.md`. No auth means wiring it up
   requires zero new secrets.
2. **WorldRole** — second. Adds multi-ATS sourcing (Greenhouse,
   Lever, Ashby) that JobDataLake does not directly cover, and the
   free 20 jobs/day guest tier is enough for a discovery integration.
3. **LazeeDev** — third. OAuth flow needed, but the free 100
   calls/month plus career-page-direct sourcing fills gaps for tech
   roles that other providers miss.
4. **FindYourCareer** — fourth. The free tier (jobs >7 days old)
   is sufficient as a corroborating signal; OAuth adds one more
   signup, but the `visa_sponsorship` filter is the only structured
   one in the candidate set outside OfferMagnet.

Explicitly **do not** integrate until further notice: SponsorFinder
(duplicative), HuntUKVisaSponsors (paid), Indeed (Claude-only beta,
no real apply), Simplify (Phase B), AIExpatJobs (no MCP).

---

## Caveats and open questions

1. **All endpoints above are taken from secondary sources** (MCP
   registries, third-party aggregators, vendor blog posts, GitHub
   READMEs via search). A live handshake should be run on the four
   recommended providers (OfferMagnet, WorldRole, LazeeDev,
   FindYourCareer) before any production wiring — and the live
   result should be compared against the table above.
2. **Tool counts may drift.** WorldRole was documented at 8 tools in
   one source and 10 in another; the table reflects the larger
   figure with the smaller as a fallback.
3. **Indeed's tool list discrepancy.** Indeed's own docs list 4
   tools; Anthropic's connector directory shows 2. Both are recorded
   in the table; the live connector will tell us which is current.
4. **SponsorFinder "no client auth" claim** is taken at face value
   from the upstream docs. The actual MCP handshake will confirm.
5. **Pricing tiers and free quotas change.** The numbers in the
   table are accurate as of the dates noted; verify on the vendor's
   pricing page before paying anything.
6. **No `HuntUKVisaSponsors` URL was given in the task brief.** The
   name matches the brand on `huntukvisasponsors.com`, and all
   evidence above is from that domain. If the intended provider is
   a different service, the table entry needs to be redone.

---

**STOP after Step 14A.** No code, no `.mcp.json` changes, no
`.env` additions, no MCP server was registered or called.
