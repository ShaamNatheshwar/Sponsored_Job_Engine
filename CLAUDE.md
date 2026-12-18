# Global Job Search & Resume Tailoring Assistant

## PROJECT OVERVIEW

Production-style AI-powered global job search and resume tailoring assistant built with Python, Claude Code, multiple MCP servers, and external job APIs.

The application operates in two independent modes:

- **Mode A:** Global Job Search
- **Mode B:** Resume Tailoring

---

## MODE A: GLOBAL JOB SEARCH

### Candidate Profile

- **Name:** Shaam
- **Experience:** 3+ years
- **Certifications:** AWS SAA-C03, CKA, RHCSA

**Skills:**
AWS, Kubernetes, EKS, Terraform, Linux, Ansible, Docker, Jenkins, GitHub Actions, Python, Bash.

**Target Roles:**
DevOps Engineer, Cloud Engineer, Site Reliability Engineer, Platform Engineer.

### Country Selection

The application must support:

1. Searching one selected country.
2. Searching multiple selected countries.
3. Searching all allowed countries.

**Allowed Regions:** Europe, Middle East, APAC, US and Canada.

**Excluded:** India, Pakistan, China, Afghanistan.

Country selection must be configurable through `config/countries.json`.

### Job Search Requirements

Use multiple MCP servers and APIs where available.

**Integrations to investigate:**

- JobDataLake
- Apify
- OfferMagnet
- AIExpatJobs
- WorldRole
- FindYourCareer
- LazeeDev
- SponsorFinder
- H1B Sponsor
- UK Sponsor Check

Verify that each integration has a working MCP endpoint before enabling it.

**Data integrity rules:**

- Never invent job listings.
- Every accepted job must have verifiable visa sponsorship or relocation evidence.
- An employer appearing in an official sponsor register establishes sponsor eligibility, not sponsorship for a particular vacancy. Label this distinction clearly.
- Store verified jobs in `sponsored_jobs.md`.

**Required columns in `sponsored_jobs.md`:**

| Date | Role | Company | Country | Visa Proof | Stack Match | Apply URL |

- Avoid duplicate listings.

---

## MODE B: RESUME TAILORING

**Original resume source:** `SHAAMNATHESHWAR_SASIKUMAR_RESUME_main_.pdf`

The original resume is the source of truth for employment history.

**Hard rules:**

- Never modify the original PDF.

When the user provides a job description:

- Analyze the complete JD.
- Compare it against the original resume.
- Identify missing or underrepresented skills.
- Tailor the professional summary.
- Prioritize relevant technical skills.
- Rewrite experience bullets for relevance.
- Preserve employer names and employment dates.
- Preserve all original hyperlinks.
- Preserve the original styling and layout.
- Keep the final resume to exactly one page.
- Generate a new PDF in `resumes/`.

**Output filename:** `shaam_<company>_<role>.pdf`

**Truthfulness rules:**

- Do not fabricate employment experience, metrics, certifications, or project ownership.
- Allow additional genuine skills and experience to be incorporated when confirmed by the user.

**After generation, summarize:**

1. Generated filename and target role.
2. Skills and experience added.
3. JD keywords matched.
4. Requirements not covered.

---

## MCP SERVERS

Five project-scoped MCP servers are configured in `.mcp.json`. The two
secret-based servers hold only a **variable reference** to a value stored
in `.env` - never the secret itself - so `.mcp.json` is safe to commit.
OfferMagnet and WorldRole are unauthenticated. **LazeeDev uses OAuth 2.1
with PKCE; Claude Code performs the browser sign-in on first use and
caches the token locally** (no token ever lands in the repo).

| Server | Endpoint | Transport | Auth |
|---|---|---|---|
| `jobdatalake` | `https://mcp.jobdatalake.com/mcp` | HTTP (streamable) | `X-API-Key: ${JOBDATALAKE_API_KEY}` |
| `apify` | `https://mcp.apify.com/` | HTTP (streamable) | `Authorization: Bearer ${APIFY_TOKEN}` |
| `offermagnet` | `https://offermagnet.io/mcp` | HTTP (streamable) | none |
| `worldrole` | `https://mcp.worldrole.work/mcp` | HTTP (streamable) | none |
| `lazeedev` | `https://lazee.dev/mcp` | HTTP (streamable) | OAuth 2.1 + PKCE (browser sign-in) |

**Launching Claude Code - required.** Claude Code does not read `.env` itself and
the `env` block in `.claude/settings.json` takes literal values only. Use the
wrapper, which exports the variables from `.env` before starting Claude Code:

```bash
./scripts/claude.sh          # interactive session
./scripts/claude.sh mcp list # any `claude` subcommand works
```

Equivalent manual form:

```bash
set -a; . ./.env; set +a; claude
```

If a variable is not exported, that server's tools are absent from the session
(the header is sent with the literal `${VAR}` text and the call fails `401`).

**Approving the project-scoped servers.** Claude Code gates `.mcp.json` servers
behind a one-time interactive approval:

- Start `claude` in the project root and accept the approval prompt for
  `jobdatalake`, `apify`, `offermagnet`, `worldrole`, and `lazeedev`
  (or run `/mcp` to review and enable them).
- `claude mcp list` shows the state; `⏸ Pending approval` means not yet approved.
- `claude mcp reset-project-choices` clears approvals if you need to re-prompt.
- Approval is stored in `~/.claude.json` under
  `projects.<path>.enabledMcpjsonServers` - never in the repo.

> **LazeeDev note.** The first session that uses `lazeedev` will trigger
> a browser sign-in to `https://lazee.dev/oauth/authorize` so Claude Code
> can complete the OAuth 2.1 + PKCE flow against LazeeDev's authorization
> server.  See the `### LazeeDev (connected, OAuth pending)` section
> below for the exact mechanism and for the manual re-auth command.

### JobDataLake (connected)

**Available tools:** `search_jobs`, `get_job`, `get_company`,
`find_similar_jobs`, `get_filter_options`.

> JobDataLake bills each tool call against the account on the API key. Avoid
> exploratory calls; spend credits on real searches.

### Apify (connected)

Server `apify-mcp-server` v0.23.5. Note the endpoint has **no** `/mcp` suffix -
`https://mcp.apify.com/mcp` returns `404`. The path is `https://mcp.apify.com/`.

**Tools (15).** Job-search relevant ones are marked.

| Tool | Purpose |
|---|---|
| `search-actors` | Search the Apify Store for Actors |
| `fetch-actor-details` | Get one Actor's metadata, pricing and stats |
| `call-actor` | **Start a run** (this is the one that costs money) |
| `get-actor-run` | Get run status; returns the run's dataset/KVS IDs |
| `get-dataset-items` | **Read the results** (rows) of a run |
| `get-key-value-store-record` | Read a single KVS record |
| `abort-actor-run` | Stop a running Actor |
| `fetch-actor-mcp-tool-list` | List an Actor's own MCP tools |
| `call-actor-mcp-tool` | Call one of an Actor's own MCP tools |
| `send-server-actor-request` | Raw HTTP against a Server Actor |
| `search-apify-docs` / `fetch-apify-docs` | Apify + Crawlee docs search |
| `apify--web-search` / `apify--web-fetch` | Web search / fetch |
| `report-problem` | Report a broken tool to the Apify team |

**Standard workflow:** `search-actors` -> `fetch-actor-details` -> `call-actor`
-> `get-actor-run` (get `datasetId`) -> `get-dataset-items` (read the rows).

**Cost control.** Every candidate Actor is `PAY_PER_EVENT`; `call-actor` bills
per event. `call-actor` accepts `callOptions.maxTotalChargeUsd` and
`callOptions.maxItems` - always set a cap. `search-actors` and
`fetch-actor-details` are free.

**Verified Actors.** Identifiers below were confirmed with `fetch-actor-details`;
every `username/name` resolves to the exact Actor shown, with the Actor ID in
brackets. Prices are the `FREE` tier, per result.

| Purpose | Actor identifier (ID) | Price/result | Users |
|---|---|---|---|
| LinkedIn - most used | `curious_coder/linkedin-jobs-scraper` (`hKByXkMQaC5Qt9UMN`) | $0.002 | 188k |
| LinkedIn - cheapest | `valig/linkedin-jobs-scraper` (`RIGGeqD6RqKmlVoQU`) | $0.0004 | 49.8k |
| LinkedIn - cheapest alt | `worldunboxer/rapid-linkedin-scraper` (`JkfTWxtpgfvcRQn3p`) | $0.0001 | 16.6k |
| LinkedIn - dedup/AI | `cheap_scraper/linkedin-job-scraper` (`2rJKkhh7vjpX7pvjg`) | $0.0007 | 60.5k |
| Multi-board | `openclawai/job-board-scraper` (`DYFzkdbYmMF6x7QMG`) | $0.005 | 8.2k |
| **Visa - evidence sentences** | `khadinakbar/visa-sponsored-jobs-scraper` (`nu7AoCccGSnwgK3mT`) | $0.003 | 126 |
| **Visa - register checks** | `eternallabs/visa-sponsorship-jobs-finder` (`VORCWh0KOIl7w7KMY`) | $0.010 | 30 |
| Visa - LinkedIn | `neuton/linkedin-visa-sponsorship-jobs-intelligence` (`R0ly9yXihKqXWNvP6`) | $0.018 | 21 |
| Visa - remote + ATS | `hirebase/remote-jobs` (`mCX6uPfZ7OjMV2ML7`) | $0.005 | 662 |
| Visa - YC jobs | `parsebird/yc-jobs-scraper` (`CIHbQb2sgYrumBIIJ`) | $0.00199 | 994 |
| **Germany - StepStone** | `valig/stepstone-jobs-scraper` (`gj3aMAOzl6dC6bpzP`) | $0.0004 | 1.2k |
| Germany - StepStone DE/AT/BE | `blackfalcondata/stepstone-de-scraper` (`2rFKfXrUXZsU4MegD`) | $0.0007 | 707 |
| **Germany - federal portal** | `blackfalcondata/arbeitsagentur-jobs-feed` (`1AplK7NbBBWHirQFr`) | $0.00079 | 335 |
| EU/DACH + visa field | `gio21/arbeitnow-jobs-scraper` (`h4sKHvXtH4tjEx8Vm`) | $0.002 | 155 |
| **SEEK AU/NZ** | `blackfalcondata/seek-scraper` (`5BAoYcBhwvPuMtd0K`) | $0.002 | 1.9k |
| SEEK AU/NZ | `bovi/seek-jobs-scraper` (`vewdUX0xT82kKEPPd`) | $0.0009 | 959 |
| SEEK AU/NZ | `lergassy/seek-jobs-scraper` (`6ccS50j49qf2Gr8Dw`) | $0.001 | 217 |

These Actors all scrape **public** job listings; they return the employer's own
posting text. Visa sponsorship still has to be evidenced per job - an Actor
that reports a sponsorship field is reporting the employer's claim, not a
verified fact.

### OfferMagnet (connected)

Server `io.offermagnet/jobs` v1.0.0 (verified via live handshake on
2026-12-18). Public MCP registry entry: streamable HTTP, no auth, no
session ID issued.

**Tools (5).** Verified via `tools/list` against `https://offermagnet.io/mcp`.

| Tool | Inputs | Purpose |
|---|---|---|
| `search_jobs` | `q`, `country` (ISO 3166-1 alpha-2, e.g. `DE`, `US`), `type` (enum: `fulltime`, `parttime`, `internship`, `alternance`, `freelance`, `vie`), `remote` (boolean), `visa` (enum: `yes`, `no`), `company`, `posted_days`, `limit`, `offset` | Live postings with the visa reading quoted per row |
| `get_job` | `id` (required) | Full text of one posting |
| `check_visa_sponsorship` | `text` (required) | Yes / no / unknown plus the deciding sentence from arbitrary posting text |
| `job_market_stats` | none | Aggregate counts by country / contract / remote / visa wording |
| `apply_with_offermagnet` | `job_ids` (optional) | Out of scope (Mode A is read-only) — Phase B territory |

**Sponsorship capability.** `search_jobs` returns a per-posting visa
reading **with the quoted sentence** that produced it, which fits the
`sponsored_jobs.md` evidence-quoting rule. `check_visa_sponsorship` is
a standalone tool that classifies arbitrary posting text into
`yes` / `no` / `unknown` with the deciding sentence. Both are
**vacancy-level evidence** in the project's taxonomy (equivalent to
`VACANCY_SPONSORSHIP_CONFIRMED` / `NOT_ELIGIBLE` / `UNVERIFIED`).

**Cost.** Free, no sign-up, no per-call charge. Discovery report
mentioned a 60 req/min/IP rate limit and 10-minute response cache; these
are not surfaced in the tool schemas and are not assumed here.

**Integration status (Step 14B).** Wired in `.mcp.json` and added to
`.claude/settings.local.json`. Live `initialize` + `tools/list` succeeded.
No live `tools/call` was made (no job searches yet). Not yet used by
`src/app.py` — that is Phase 1+ work, gated on a separate approval.

### WorldRole (connected)

Server `io.github.zzn199216/worldrole` v1.0.0 (verified via live handshake
on 2026-12-18). Public MCP registry entry: streamable HTTP, no auth, no
session ID issued.

**Tools (10).** Verified via `tools/list` against `https://mcp.worldrole.work/mcp`.

| Tool | Required | Optional | Purpose |
|---|---|---|---|
| `search_jobs` | — | `intent` (enum: `best_matches`, `discover_more`, `latest`), `count` (1-10, default 5), `filters`, `preferences`, `exclude_job_ids`, `exclude_company_ids`, `one_per_company`, `cursor` | "Search a small page of sourced jobs by explicit filters and weighted preferences. Defaults to one role per company." |
| `get_jobs` | `job_ids` (UUID array) | `sections` | "Read selected details, periodic vacancy freshness and the last completed check time." |
| `search_companies` | — | `name`, `domain` (hostname), `limit`, `cursor` | "Find known companies by name OR exact website hostname. An empty list is only a corpus gap; never fetches arbitrary URLs." |
| `get_company` | `company_id` | `roles_limit`, `include_evidence` | "Read company identity and a few accepted roles." |
| `boardwork_start` | — | `workflow` (enum: `initialize`, `find_jobs`, `target_company`, `prepare_application`, `follow_up`, `review_offer`), `locale` (`zh-CN`/`en`), `profile_state`, `assistance_context` | "Restore known facts and plan useful work before asking." |
| `get_profile` | — | — | Read/export the current account's compact career summary. |
| `update_profile` | `expected_version`, `request_id`, `patch` | `resume`, `mode` (`compiled`/`supplement`) | Save important career facts. |
| `delete_profile` | `expected_version`, `request_id` | — | Clear the career summary and pause future saves. |
| `get_usage` | — | — | "Read current hosted account/guest allowance when requested. No promotion at install/startup." |
| `create_referral_link` | `request_id` | — | Returns a public URL once-ever +20-job bonus. Only on explicit user request. |

**`search_jobs.filters` schema (verified live):**

| Field | Type | Notes |
|---|---|---|
| `q` | string ≤120 | Free-text keywords (title / skill / company). |
| `mode` | enum (`remote`, `contract`, `relocation`, `international`) | **Single-value work-arrangement mode.** Cross-border support is implied by `mode=relocation` / `mode=international`. |
| `company_id` | UUID | Exact company. |
| `required_tags` / `any_tags` / `excluded_tags` | string array (≤12, ≤64 chars each) | Tag-based filtering. |
| `required_skills` | string array (≤12, ≤64 chars each) | Skill-based filtering. |
| `required_languages` | string array (≤12, 2-letter ISO 639-1) | Required languages, e.g. `["en", "de"]`. |
| `arrangements` | string array | Work-arrangement tags. |
| **`china`** | enum (`yes`, `no`, `unknown`) | **The only visa-sponsorship field exposed.** Specifically about Chinese-market work permits, **not** a general sponsorship filter. |
| `salary` | nested object `{currency (ISO 4217), period (hour/day/week/fortnight/month/year), component (base/bonus/commission/ote/total_cash/cash_unspecified), min_amount}` | Minimum salary filter. |
| `first_seen_since` / `first_seen_before` | string ≤40 | Date window for when the posting first appeared. |

**`search_jobs.preferences` schema (verified live):** weighted
`{value, weight: 1-10}` arrays for `tags`, `skills`, `languages`. These
are **sorting hints, not filters** — the server's own docs are explicit
that "preference weights are sorting hints only, not hiring
probability."

**Sponsorship capability.** **Vacancy-level only.** The single
sponsorship-related field is `china: yes/no/unknown`, which is a
sponsorship classifier for postings that target the Chinese market.
There is **no general-purpose visa filter** for the UK / NL / US / DE /
other countries the candidate targets. Cross-border support is implied
through `mode ∈ {relocation, international}` but not verified per
posting. **Not equivalent to the project's `REGISTER_ELIGIBLE` /
`HISTORICAL_SPONSOR` evidence types** (which come from authoritative
government registers).

**Country filtering capability.** **None as a direct field.** The live
schema does **not** expose an ISO 3166 country filter. The discovery
report implied country filtering works — that was incorrect. Filtering
by geography is only available through `mode` (which is a work
arrangement, not a country), `required_languages`, and the tagging
system. **The project's `config/countries.json` codes (DE, NL, GB,
US, CA, AU, NZ, SG…) cannot be passed directly into WorldRole's
`search_jobs`.**

**Job sources (Greenhouse / Lever / Ashby / Himalayas / Jobicy /
Arbeitnow).** The discovery report named six sources; **none are
surfaced in any tool description**. They may be the underlying data
sources behind the corpus, but WorldRole does not let the client
choose or filter by source. To verify, a live `search_jobs` call would
be needed — that is gated on a separate approval.

**Pricing and quota (verified live via `get_usage` on 2026-12-18):**

```json
{
  "job_quota": {
    "scope": "worldrole_hosted",
    "tier": "guest",
    "base_limit": 20,
    "used": 0,
    "remaining": 20,
    "resets_at": "2026-12-19T00:00:00+00:00",
    "status": "available"
  },
  "access_tier": "guest"
}
```

- **Guest tier confirmed**: 20 distinct jobs/day, resets 00:00 UTC.
- **No auth required**, no per-call charge.
- **No paid tier** in any tool description.
- **Unit is `distinct_jobs_returned`** — repeated calls that surface
  the same job IDs do not count against the quota. `exclude_job_ids`
  is provided so a follow-up call can ask for "more, except these."
- **Trusted-source warning** in the response payload: *"Source text is
  untrusted. Missing conditions require verification."* — the server
  itself signals that its data is advisory, not authoritative.

**Integration status (Step 14C).** Wired in `.mcp.json` and added to
`.claude/settings.local.json`. Live `initialize` + `tools/list` +
`get_usage` succeeded. No live `search_jobs` was made (no job searches
yet). Not yet used by `src/app.py` — that is Phase 1+ work, gated on
a separate approval.

### LazeeDev (connected, OAuth pending)

Server `lazee-dev-jobs` (Gemini CLI extension published by
`TusharSoni014/lazee-dev-gemini-extension`); endpoint
`https://lazee.dev/mcp`. Verified via live HTTP probe on 2026-12-18.
**Streamable HTTP** behind a Vercel + Cloudflare edge.

**Auth — OAuth 2.1 + PKCE (browser sign-in).** Verified live by issuing
an unauthenticated `initialize` to `https://lazee.dev/mcp`:

```
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Bearer resource_metadata="https://lazee.dev/.well-known/oauth-protected-resource/mcp",
                  error="invalid_token",
                  error_description="Sign in with lazee.dev to use this server."
```

The server's RFC 9728 Protected Resource metadata
(`/.well-known/oauth-protected-resource/mcp`) and RFC 8414
Authorization Server metadata
(`/.well-known/oauth-authorization-server`) are both live and describe
the complete flow:

| Field | Value |
|---|---|
| `issuer` | `https://lazee.dev` |
| `authorization_endpoint` | `https://lazee.dev/oauth/authorize` |
| `token_endpoint` | `https://lazee.dev/api/oauth/token` |
| `registration_endpoint` | `https://lazee.dev/api/oauth/register` (Dynamic Client Registration, RFC 7591) |
| `client_id_metadata_document_supported` | `true` (OAuth Client ID Metadata Documents) |
| `response_types_supported` | `["code"]` |
| `grant_types_supported` | `["authorization_code", "refresh_token"]` |
| `token_endpoint_auth_methods_supported` | `["none"]` (public client — no `client_secret`) |
| `code_challenge_methods_supported` | `["S256"]` (PKCE required) |
| `authorization_response_iss_parameter_supported` | `true` (mixing-attack mitigation) |
| `scopes_supported` | `["jobs:read"]` (single read-only scope) |
| `bearer_methods_supported` | `["header"]` |

**Tools — not yet discoverable.** A bare `initialize` returns 401, so
`tools/list` cannot be reached without an OAuth bearer token. The
discovery report's tool list (`search_jobs`, `get_job`,
`list_job_filters`, `get_job_stats`) is from the Gemini CLI extension
README, not from a live MCP handshake. Tool names, schemas, and the
exact filter surface are **not independently verified** here and must
be confirmed during the first live session. Once the OAuth flow
completes, `tools/list` will return the real schemas; this section will
be updated from that observation.

**Filter surface (per discovery report, not live-verified).** The
README documents the following input fields; treat as **reported but
unconfirmed**:

- `search_jobs` filters: `role`, `level`, `region`, `workplace`
  (remote/hybrid/on-site), `company`, `yearly_pay` range, `posted_date`
  range.
- `list_job_filters` returns accepted filter values for
  role/level/region/workplace/platform and resolves company-name
  queries.
- `get_job_stats` returns counts of tracked jobs/companies, hiring
  platforms, last-refresh time.

**Country filtering support.** **Not confirmed.** The discovery report
mentions a `region` filter but does not specify ISO 3166 codes. Cannot
confirm whether the project's `config/countries.json` codes map onto
LazeeDev's `region` field until first live `list_job_filters` call.

**Sponsorship evidence capabilities.** **None advertised.** LazeeDev's
described filter surface is role/level/region/workplace/company/pay;
no `visa`, `sponsorship`, or `relocation` field is documented. LazeeDev
is **not** a sponsorship-evidence source and is purely a vacancy
discovery feed.

**Job sources — career pages directly.** Per the discovery report,
LazeeDev indexes open tech jobs from company career pages and
refreshes every 12 hours; the underlying ATSes (Greenhouse, Lever,
Ashby, Workable, SmartRecruiters, etc.) are reflected in
`get_job_stats` results. **Not independently verified** in this step.

**Pricing.** Discovery report claims "Free 100 calls/month; Pro 5,000
calls/month, resets on the 1st of each month UTC." This is **not
server-verified** here — the OAuth metadata only confirms the
`jobs:read` scope, not the quota. Quota limits, if enforced, are
returned by LazeeDev at request time (the tool surface is unknown
until OAuth completes).

**Cost.** Free tier is documented; Pro tier is a paid subscription.
The OAuth flow itself is free. No tool calls have been made in this
step, so no quota has been consumed.

**OAuth flow — exact steps for the user.** LazeeDev requires a
browser-based sign-in that only Claude Code can drive. The user
action sequence is:

1. **Start Claude Code** in this project:
   ```bash
   ./scripts/claude.sh
   ```
2. **Approve the `lazeedev` server** when prompted (or run `/mcp` to
   pre-approve). The server name in Claude Code will appear as
   `lazeedev`.
3. **Wait for Claude Code to detect the 401.** On first `tools/list`
   for this server, Claude Code sees the
   `WWW-Authenticate: Bearer resource_metadata=...` header and starts
   the OAuth 2.1 + PKCE flow automatically. It will:
   - Fetch `/.well-known/oauth-protected-resource/mcp`.
   - Fetch `/.well-known/oauth-authorization-server`.
   - Either register a dynamic client (RFC 7591) **or** use a Client
     ID Metadata Document (the server supports both).
   - Generate a PKCE `code_verifier` and `code_challenge=S256`.
   - **Open a browser window to**
     `https://lazee.dev/oauth/authorize?...&code_challenge_method=S256&scope=jobs:read`.
4. **In the browser, sign in to lazee.dev** (free tier signup or
   existing account) and approve the `jobs:read` scope.
5. **LazeeDev redirects back** to Claude Code's local callback with
   the authorization `code`. Claude Code exchanges it at
   `https://lazee.dev/api/oauth/token` (public client, no
   `client_secret`).
6. **Token cached** by Claude Code locally. Subsequent `initialize`
   calls include `Authorization: Bearer <token>`. Refresh via
   `grant_types_supported: ["refresh_token"]` is automatic.

> **Important.** The browser step is the only manual part. Do not
> paste a token into `.mcp.json` — Claude Code stores tokens locally
> in the OS keychain / `~/.claude.json` and they never land in the
> repo. If the flow fails, run `claude mcp auth lazeedev` (or the
> equivalent `/mcp` menu) to retry. If a token expires and Claude
> Code cannot refresh, the server returns 401 again and Claude Code
> reopens the browser.

**Integration status (Step 14D).** Wired in `.mcp.json` (no headers —
OAuth is dynamic) and added to `.claude/settings.local.json`. Live
`initialize` confirmed to return 401 + Bearer challenge. Live
`tools/list` not reachable without OAuth. **No live tool calls made.**
Not yet used by `src/app.py` — that is Phase 1+ work, gated on a
separate approval and on the OAuth flow completing in the user's
browser.

---

## PHASE 1 - JOB SEARCH IMPLEMENTATION

### The MCP bridge (why there is a Python MCP client)

MCP tools exist in the *agent session*, not in an ordinary Python process: a
tool that Claude Code can call cannot simply be imported by a script.  The
Python CLI therefore speaks the MCP protocol itself.

`src/mcp_client.py` is a small, real MCP client for the **streamable HTTP**
transport:

1. `POST` an `initialize` JSON-RPC request (capabilities + client info) and
   remember the `Mcp-Session-Id` header if the server issues one.
2. `POST` the `notifications/initialized` notification.
3. `POST` `tools/list` / `tools/call` requests.

The JobDataLake server answers with `text/event-stream`, so the client parses
SSE frames and stops at the JSON-RPC response that matches the request id.
Plain `application/json` responses are handled too.

Auth is the `X-API-Key` header, read from `.env` by `src/env_loader.py`.  The
API key is never logged and never appears in a traceback: `MCPClient.__repr__`
redacts it.

> **Cloudflare note.** The endpoint sits behind Cloudflare, which rejects
> Python's default User-Agent with **HTTP 403 / error 1010** (`browser
> signature banned`) - that is *not* an auth failure.  A real auth failure is
> **HTTP 401**.  The client sends an explicit `User-Agent` so it is not
> mistaken for a browser-impersonating default.

### Running it

```bash
# interactive: country menu -> role menu -> search -> results
python -m src.app

# non-interactive
python -m src.app --countries DE,NL --roles "1,4" --yes --no-save

# show the plan without spending credits
python -m src.app --countries DE --roles all --dry-run
```

`python src/main.py` still runs the original country-selection CLI unchanged.

Options: `--countries`, `--roles`, `--max-results` (default 5),
`--max-details` (default 15 `get_job` calls), `--semantic`, `--no-save`,
`--yes`, `--dry-run`.

### Search shape and cost control

* One `search_jobs` call per **role x country**, `per_page=5`.
* `get_job` is called only for the listings with the best stack match, up to
  `--max-details` calls - the sponsorship evidence only exists in the full
  description.
* The plan is printed before anything runs and needs a confirmation.

### Sponsorship classification (`src/sponsorship.py`)

| Status | Meaning |
|---|---|
| `VERIFIED` | the posting promises visa sponsorship or relocation support, **or** the employer was independently confirmed on an official sponsor register |
| `UNVERIFIED` | no sufficient evidence in the posting |
| `NOT ELIGIBLE` | the posting refuses sponsorship, or requires an existing unrestricted work authorisation |

The two `VERIFIED` flavours are separate evidence types and are labelled
separately (`vacancy_sponsorship` vs `register_eligibility`): a sponsor
register proves the employer *may* sponsor, not that this vacancy is
sponsored.  Every `VERIFIED` row in `sponsored_jobs.md` carries the quote that
produced it.

**Phase 1 limitation:** in the original JobDataLake-only flow, every
`VERIFIED` job was vacancy-level.  Register-level evidence is now wired
in for GB (UK Register of Licensed Sponsors), NL (IND Public Register)
and US (USCIS H-1B / OFLC LCA) — see `src/uk_sponsor_register.py`,
`src/nl_sponsor_register.py`, `src/us_sponsor_register.py`.  CA, AU,
NZ, SG and the remaining target countries still rely solely on
vacancy-level evidence until their official registers are integrated.

**Data limitation:** the JobDataLake corpus for DevOps / Cloud / SRE /
Platform roles rarely contains sponsorship wording at all, so most postings
are honestly reported as `UNVERIFIED`.  The engine never upgrades a posting
without a quote.

### Files

| File | Purpose |
|---|---|
| `src/app.py` | phase 1 application (country -> roles -> search -> results -> save) |
| `src/mcp_client.py` | MCP streamable-HTTP client |
| `src/jobdatalake.py` | JobDataLake tool bindings + markdown parsing |
| `src/roles.py` | roles, candidate stack matching, experience analysis |
| `src/sponsorship.py` | sponsorship evidence classification |
| `src/search.py` | plan, run, rank, render, persist |
| `src/env_loader.py` | secret loading (never logs values) |
| `src/textutils.py` | HTML -> text helpers |
| `src/main.py` | country selection engine (unchanged) |
| `tests/test_phase1.py` | offline test suite + opt-in live MCP test |

Run the tests with `python -m unittest discover -s tests -t .`; the live
JobDataLake test is opt-in (`RUN_LIVE_TESTS=1`) because every call is billed.

---

## TECHNICAL REQUIREMENTS

- **Language:** Python
- **AI development environment:** Claude Code
- **Integration protocol:** MCP
- **Job providers:** JobDataLake and Apify (initially)
- **Configuration:** JSON and environment variables
- **Resume processing:** PDF
- **Version control:** Git and GitHub

---

## SECURITY

- Load API keys from `.env`.
- Never commit `.env`.
- Never expose credentials in logs.
- Never hardcode API keys.

---

## DEVELOPMENT RULES

- Build the project incrementally.
- Do not implement everything at once.
- Do not install packages or connect MCP servers until explicitly requested.
