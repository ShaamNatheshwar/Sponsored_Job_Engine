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

Two project-scoped MCP servers are configured in `.mcp.json`. Both hold only a
**variable reference** to a secret stored in `.env` - never the secret itself -
so `.mcp.json` is safe to commit.

| Server | Endpoint | Transport | Auth header |
|---|---|---|---|
| `jobdatalake` | `https://mcp.jobdatalake.com/mcp` | HTTP (streamable) | `X-API-Key: ${JOBDATALAKE_API_KEY}` |
| `apify` | `https://mcp.apify.com/` | HTTP (streamable) | `Authorization: Bearer ${APIFY_TOKEN}` |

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
  `jobdatalake` and `apify` (or run `/mcp` to review and enable them).
- `claude mcp list` shows the state; `⏸ Pending approval` means not yet approved.
- `claude mcp reset-project-choices` clears approvals if you need to re-prompt.
- Approval is stored in `~/.claude.json` under
  `projects.<path>.enabledMcpjsonServers` - never in the repo.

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

**Phase 1 limitation:** no sponsor-register data source is wired up yet, so
every `VERIFIED` job today is vacancy-level.  `RegisterEvidence` exists as
the extension point.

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
