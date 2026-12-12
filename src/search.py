"""Search orchestration: plan, run, rank, render and persist.

The flow is deliberately two-stage so that the number of billed JobDataLake
calls stays predictable:

1. **Search stage** - one ``search_jobs`` call per (role, country) pair,
   capped at ``max_results`` listings each (5 by default).
2. **Detail stage** - ``get_job`` is called only for the most promising
   listings, up to ``max_details`` calls, because the sponsorship evidence
   only exists in the full description.

Only jobs classified ``VERIFIED`` are ever written to ``sponsored_jobs.md``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from .jobdatalake import JobDataLakeClient, JobListing, merge_details
from .mcp_client import MCPError
from .roles import (
    CANDIDATE_STACK,
    ExperienceFit,
    ExperienceRequirement,
    Role,
    StackMatch,
    match_stack,
    parse_required_experience,
)
from .sponsorship import (
    EvidenceType,
    RegisterEvidence,
    SponsorshipFinding,
    SponsorshipStatus,
    classify_sponsorship,
    sponsorship_label,
)
from .sponsor_registry import SponsorRegistry
from .textutils import collapse_whitespace

__all__ = [
    "AnalysedJob",
    "SearchOutcome",
    "SearchPlan",
    "MARKDOWN_HEADER",
    "render_results",
    "run_search",
    "save_verified_jobs",
]

MARKDOWN_HEADER = (
    "| Date | Role | Company | Country | Visa Proof | Stack Match | Apply URL |\n"
    "|---|---|---|---|---|---|---|"
)

_LOCATION_TAIL_RE = re.compile(r"(?:^|,\s*)([A-Za-z]{2})$")


# --------------------------------------------------------------------------- #
# Plan
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class SearchPlan:
    """What to search for and how much of the budget to spend."""

    countries: tuple[str, ...]  # ISO codes
    country_names: Mapping[str, str]
    roles: tuple[Role, ...]
    max_results: int = 5
    max_details: int = 15
    #: Use the server's semantic search instead of the keyword search.
    use_semantic: bool = False

    @property
    def query_count(self) -> int:
        return len(self.roles) * len(self.countries)

    def describe(self) -> str:
        country_text = ", ".join(
            f"{self.country_names.get(code, code)} ({code})" for code in self.countries
        )
        role_text = ", ".join(role.label for role in self.roles)
        mode = "semantic" if self.use_semantic else "keyword"
        return (
            f"Countries : {country_text}\n"
            f"Roles     : {role_text}\n"
            f"Searches  : {self.query_count} (one per role x country, "
            f"max {self.max_results} results each, {mode} search)\n"
            f"Detail calls: up to {self.max_details} get_job calls"
        )


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #


@dataclass
class AnalysedJob:
    """A listing enriched with the analysis the user asked for."""

    listing: JobListing
    stack: StackMatch
    experience: ExperienceRequirement
    sponsorship: SponsorshipFinding
    country: str = ""

    @property
    def status(self) -> SponsorshipStatus:
        return self.sponsorship.status

    @property
    def sort_key(self) -> tuple[int, int, int, str]:
        return (
            self.sponsorship.status.rank,
            -self.stack.score,
            self.experience.fit.rank,
            self.listing.title.lower(),
        )


@dataclass
class SearchOutcome:
    """Everything one search run produced."""

    jobs: list[AnalysedJob] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    search_calls: int = 0
    detail_calls: int = 0
    duplicates_skipped: int = 0

    def counts(self) -> dict[SponsorshipStatus, int]:
        counts = {status: 0 for status in SponsorshipStatus}
        for job in self.jobs:
            counts[job.status] += 1
        return counts

    def verified_jobs(self) -> list[AnalysedJob]:
        return [job for job in self.jobs if job.status is SponsorshipStatus.VERIFIED]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def detect_country_code(location: str) -> str:
    """Best-effort ISO code from a location string such as ``Berlin, BE, de``."""
    if not location:
        return ""
    match = _LOCATION_TAIL_RE.search(location.strip())
    if match:
        return match.group(1).upper()
    return ""


def _country_label(code: str, names: Mapping[str, str]) -> str:
    name = names.get(code.upper())
    return f"{name} ({code.upper()})" if name else code.upper()


def _stack_of(listing: JobListing) -> StackMatch:
    return match_stack(listing.searchable_text, CANDIDATE_STACK)


def _experience_of(listing: JobListing) -> ExperienceRequirement:
    return parse_required_experience(
        listing.description_text,
        seniority=listing.seniority,
        title=listing.title,
    )


def _pre_score(listing: JobListing) -> tuple[int, int, str]:
    """Cheap ranking key computed from the search result alone."""
    stack = _stack_of(listing)
    experience = parse_required_experience(
        "", seniority=listing.seniority, title=listing.title
    )
    return (-stack.score, experience.fit.rank, listing.title.lower())


# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #


def run_search(
    plan: SearchPlan,
    client: JobDataLakeClient,
    *,
    stream=None,
    progress: bool = True,
    register: SponsorRegistry | None = None,
) -> SearchOutcome:
    """Execute a search plan against JobDataLake and analyse the results.

    ``register``, when supplied, is consulted for every listing whose country
    has a register loaded (the UK Home Office register for ``GB``, the IND
    Public Register for ``NL``).  The lookup runs *after* the posting-level
    classification, so an explicit vacancy offer still wins over a register
    match, and an explicit refusal still wins over a register match.
    """
    import sys

    stream = stream or sys.stdout
    outcome = SearchOutcome()
    collected: dict[str, JobListing] = {}

    total = plan.query_count
    step = 0
    for role in plan.roles:
        for code in plan.countries:
            step += 1
            if progress:
                print(
                    f"  [{step}/{total}] search: {role.label} @ "
                    f"{plan.country_names.get(code, code)} ({code})",
                    file=stream,
                )
            try:
                listings = client.search_jobs(
                    query=role.query,
                    countries=code,
                    per_page=plan.max_results,
                    semantic=(
                        f"{role.label} with visa sponsorship or relocation support"
                        if plan.use_semantic
                        else None
                    ),
                )
            except MCPError as exc:
                outcome.errors.append(f"{role.label} @ {code}: {exc}")
                continue
            outcome.search_calls += 1

            for listing in listings:
                listing.matched_roles.append(role.label)
                listing.matched_countries.append(code)
                key = listing.dedupe_key
                existing = collected.get(key)
                if existing is None:
                    collected[key] = listing
                    continue
                outcome.duplicates_skipped += 1
                if role.label not in existing.matched_roles:
                    existing.matched_roles.append(role.label)
                if code not in existing.matched_countries:
                    existing.matched_countries.append(code)
                if len(existing.skills) < len(listing.skills):
                    existing.skills = listing.skills

    if progress:
        print(
            f"  Found {len(collected)} unique listings; fetching descriptions for "
            f"the top {min(plan.max_details, len(collected))}...",
            file=stream,
        )

    candidates = sorted(collected.values(), key=_pre_score)
    for listing in candidates[: max(0, plan.max_details)]:
        if progress:
            print(f"  - details: {listing.title[:70]} @ {listing.company}", file=stream)
        try:
            details = client.get_job(listing.job_id)
        except MCPError as exc:
            outcome.errors.append(f"get_job {listing.job_id}: {exc}")
            continue
        outcome.detail_calls += 1
        if details is not None:
            merge_details(listing, details)

    for listing in collected.values():
        stack = _stack_of(listing)
        experience = _experience_of(listing)
        register_evidence: RegisterEvidence | None = None
        if register is not None:
            detected = detect_country_code(listing.location)
            country_code = detected if detected in plan.country_names else (
                listing.matched_countries[0] if listing.matched_countries else ""
            )
            if register.is_loaded_for(country_code):
                register_evidence = register.lookup(
                    listing.company,
                    country=country_code,
                    town=_town_for_register(listing.location, country_code),
                )
        if listing.has_description:
            finding = classify_sponsorship(
                listing.description_text,
                title=listing.title,
                register=register_evidence,
            )
        else:
            finding = SponsorshipFinding(
                status=SponsorshipStatus.UNVERIFIED,
                evidence_type=EvidenceType.NONE,
                evidence="",
                detail=(
                    "Full description was not retrieved (detail budget reached), "
                    "so no sponsorship evidence could be checked."
                ),
            )
        outcome.jobs.append(
            AnalysedJob(
                listing=listing,
                stack=stack,
                experience=experience,
                sponsorship=finding,
                country=_country_label(country_code, plan.country_names),
            )
        )

    outcome.jobs.sort(key=lambda job: job.sort_key)
    return outcome


# --------------------------------------------------------------------------- #
# Register lookup helpers
# --------------------------------------------------------------------------- #


#: Town fragment patterns used to lift the town/city from a JobDataLake
#: ``location`` string.  JobDataLake returns ``"London, GB"`` or
#: ``"Manchester, GB, uk"`` style strings for the UK, and ``"Amsterdam,
#: NL, nl"`` for the Netherlands.
_GB_TOWN_RE = re.compile(r"^\s*([^,]+?)\s*,\s*GB\b", re.IGNORECASE)
_NL_TOWN_RE = re.compile(r"^\s*([^,]+?)\s*,\s*NL\b", re.IGNORECASE)

#: Tokens that look like a town but are actually the country name.
_COUNTRY_TOWN_TOKENS: dict[str, frozenset[str]] = {
    "GB": frozenset({"united kingdom", "uk", "gb", "england", "scotland", "wales", "northern ireland"}),
    "NL": frozenset({"netherlands", "the netherlands", "nl", "holland"}),
}


def _is_register_scope(listing: JobListing, plan: SearchPlan) -> bool:
    """Kept for backward compatibility.

    The new :class:`SponsorRegistry` does its own gating, but external code
    may still call this helper.  It returns ``True`` when the listing's
    country is one of the wired-up register scopes (GB, NL).
    """
    if listing.matched_countries:
        if any(code in {"GB", "NL"} for code in listing.matched_countries):
            return True
    location = (listing.location or "").upper()
    if location.endswith(", GB") or "UNITED KINGDOM" in location:
        return True
    if location.endswith(", NL") or "NETHERLANDS" in location:
        return True
    return False


def _town_for_register(location: str, country: str = "") -> str:
    """Best-effort town/city extraction from a JobDataLake location string.

    ``country`` is the ISO code of the country we are looking up - the
    UK register accepts it as a disambiguator, the NL register ignores it
    (it has no location column).  Passing ``country`` avoids accidentally
    treating the country name itself as the town.
    """
    if not location:
        return ""
    text = location.strip()
    code = (country or "").strip().upper()
    if code == "GB":
        match = _GB_TOWN_RE.match(text)
    elif code == "NL":
        match = _NL_TOWN_RE.match(text)
    else:
        match = None
    if match:
        return match.group(1).strip()
    parts = [part.strip() for part in text.split(",")]
    if parts:
        skip = _COUNTRY_TOWN_TOKENS.get(code, frozenset())
        if parts[0].lower() not in skip:
            return parts[0]
    return ""


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #


def render_results(outcome: SearchOutcome, *, stream=None) -> None:
    """Print the results table required by the phase 1 specification."""
    import sys

    stream = stream or sys.stdout
    counts = outcome.counts()

    print("", file=stream)
    print("SEARCH RESULTS", file=stream)
    print("=" * 78, file=stream)
    print(
        f"{len(outcome.jobs)} unique jobs | "
        f"VERIFIED: {counts[SponsorshipStatus.VERIFIED]} | "
        f"UNVERIFIED: {counts[SponsorshipStatus.UNVERIFIED]} | "
        f"NOT ELIGIBLE: {counts[SponsorshipStatus.NOT_ELIGIBLE]} | "
        f"search calls: {outcome.search_calls} | detail calls: {outcome.detail_calls}",
        file=stream,
    )
    if outcome.errors:
        print("", file=stream)
        print("Errors:", file=stream)
        for error in outcome.errors:
            print(f"  ! {error}", file=stream)

    if not outcome.jobs:
        print("\nNo jobs were returned for this plan.", file=stream)
        return

    for index, job in enumerate(outcome.jobs, start=1):
        listing = job.listing
        print("", file=stream)
        print(f"{index}. {listing.title}", file=stream)
        print(f"   Company      : {listing.company}", file=stream)
        print(
            "   Role         : "
            + (", ".join(listing.matched_roles) or "n/a"),
            file=stream,
        )
        print(
            f"   Country      : {job.country}"
            + (f"  ({listing.location})" if listing.location else ""),
            file=stream,
        )
        print(f"   Required exp : {job.experience.summary()}", file=stream)
        print(f"   Stack match  : {job.stack.summary()}", file=stream)
        print(
            f"   Sponsorship  : {sponsorship_label(job.sponsorship)}",
            file=stream,
        )
        evidence = job.sponsorship.evidence or job.sponsorship.detail or "-"
        print(f"   Evidence     : {_one_line(evidence)}", file=stream)
        print(f"   Apply URL    : {listing.apply_url or '-'}", file=stream)


def _one_line(text: str, limit: int = 300) -> str:
    flat = collapse_whitespace(text).replace("\n", " ")
    if len(flat) > limit:
        flat = flat[: limit - 1] + "..."
    return flat


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #


def _escape_cell(text: str) -> str:
    return _one_line(text, 240).replace("|", "\\|")


def _existing_links(markdown_path: Path, index_path: Path) -> tuple[set[str], set[str]]:
    """Return (apply urls, job ids) already stored in the output files."""
    urls: set[str] = set()
    job_ids: set[str] = set()

    if markdown_path.is_file():
        for line in markdown_path.read_text(encoding="utf-8").splitlines():
            if not line.startswith("|"):
                continue
            for cell in line.split("|"):
                candidate = cell.strip()
                if candidate.startswith("http"):
                    urls.add(candidate.rstrip("/").lower())

    if index_path.is_file():
        try:
            payload = json.loads(index_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            payload = {}
        for entry in payload.get("jobs", []) or []:
            url = str(entry.get("apply_url", "")).strip().rstrip("/").lower()
            job_id = str(entry.get("job_id", "")).strip().lower()
            if url:
                urls.add(url)
            if job_id:
                job_ids.add(job_id)

    return urls, job_ids


def save_verified_jobs(
    outcome: SearchOutcome,
    *,
    markdown_path: Path | str,
    index_path: Path | str,
    on_date: date | None = None,
) -> list[AnalysedJob]:
    """Append the ``VERIFIED`` jobs to ``sponsored_jobs.md``.

    Returns the jobs that were actually written.  Duplicates - by apply URL
    or job id - are skipped, and only ``VERIFIED`` jobs are ever saved.
    """
    markdown_path = Path(markdown_path)
    index_path = Path(index_path)
    stamp = (on_date or date.today()).isoformat()

    known_urls, known_job_ids = _existing_links(markdown_path, index_path)

    to_write: list[AnalysedJob] = []
    for job in outcome.verified_jobs():
        listing = job.listing
        url_key = listing.apply_url.strip().rstrip("/").lower()
        id_key = listing.job_id.strip().lower()
        if url_key and url_key in known_urls:
            continue
        if id_key and id_key in known_job_ids:
            continue
        to_write.append(job)
        if url_key:
            known_urls.add(url_key)
        if id_key:
            known_job_ids.add(id_key)

    if not to_write:
        return []

    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    if not markdown_path.is_file() or markdown_path.stat().st_size == 0:
        markdown_path.write_text(
            "# Sponsored Jobs\n\n"
            "Jobs whose posting contains explicit visa sponsorship or relocation "
            "support. Register-based eligibility (when independently confirmed) "
            "is labelled separately - it does not mean the vacancy is sponsored.\n\n"
            f"{MARKDOWN_HEADER}\n",
            encoding="utf-8",
        )

    rows = []
    for job in to_write:
        listing = job.listing
        proof = f"{sponsorship_label(job.sponsorship)}: {job.sponsorship.evidence}"
        rows.append(
            "| "
            + " | ".join(
                [
                    stamp,
                    _escape_cell(", ".join(listing.matched_roles) or "n/a"),
                    _escape_cell(listing.company),
                    _escape_cell(job.country),
                    _escape_cell(proof),
                    _escape_cell(job.stack.summary()),
                    listing.apply_url or "",
                ]
            )
            + " |"
        )

    with markdown_path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(rows) + "\n")

    # Machine readable sidecar so future runs can de-duplicate by job id.
    index_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {"jobs": []}
    if index_path.is_file():
        try:
            loaded = json.loads(index_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("jobs"), list):
                payload = loaded
        except (json.JSONDecodeError, OSError):
            payload = {"jobs": []}

    entries = payload.setdefault("jobs", [])
    assert isinstance(entries, list)
    for job in to_write:
        listing = job.listing
        entries.append(
            {
                "date": stamp,
                "job_id": listing.job_id,
                "title": listing.title,
                "company": listing.company,
                "country": job.country,
                "roles": list(listing.matched_roles),
                "apply_url": listing.apply_url,
                "sponsorship": sponsorship_label(job.sponsorship),
                "evidence": job.sponsorship.evidence,
            }
        )
    index_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return to_write


def summarise_plan_countries(countries: Iterable[str]) -> str:
    """Helper for display."""
    return ", ".join(countries)
