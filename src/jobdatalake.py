"""JobDataLake bindings for the MCP server.

The MCP server exposes two tools this project needs:

``search_jobs``  keyword search over ~1M listings with country/skill filters
``get_job``      full description, requirements and apply link for one listing

Both tools answer with **markdown text**, not JSON, so this module contains a
small, defensive parser for that format.  Nothing here invents data: every
field is copied verbatim from the tool output.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .mcp_client import MCPClient, MCPToolError
from .textutils import collapse_whitespace, html_to_text

__all__ = [
    "JOBDATALAKE_API_KEY_ENV",
    "JOBDATALAKE_MCP_URL",
    "JobDataLakeClient",
    "JobListing",
    "build_mcp_client",
    "parse_job_details",
    "parse_search_results",
]

JOBDATALAKE_MCP_URL = "https://mcp.jobdatalake.com/mcp"
JOBDATALAKE_API_KEY_ENV = "JOBDATALAKE_API_KEY"

#: ``1. **Title** at Company`` - the numeric prefix is optional because
#: ``get_job`` returns the same header without an index.
_ENTRY_RE = re.compile(
    r"^(?:\s*(?P<index>\d+)\.\s+)?\*\*(?P<title>.+?)\*\*\s+at\s+(?P<company>.+?)\s*$"
)
#: ``Berlin, BE, de | hybrid | Not disclosed``
_META_RE = re.compile(r"^\s*(?P<location>[^|]+?)\s*\|\s*(?P<remote>[^|]*)\s*\|\s*(?P<salary>.+?)\s*$")
_FIELD_RES = {
    "skills": re.compile(r"^\s*Skills:\s*(?P<value>.*)$", re.IGNORECASE),
    "apply": re.compile(r"^\s*Apply(?:\s+URL)?:\s*(?P<value>.*)$", re.IGNORECASE),
    "id": re.compile(r"^\s*ID:\s*(?P<value>.*)$", re.IGNORECASE),
    "location": re.compile(r"^\s*Location:\s*(?P<value>.*)$", re.IGNORECASE),
    "salary": re.compile(r"^\s*Salary:\s*(?P<value>.*)$", re.IGNORECASE),
    "seniority": re.compile(r"^\s*Seniority:\s*(?P<value>.*)$", re.IGNORECASE),
    "type": re.compile(r"^\s*Type:\s*(?P<value>.*)$", re.IGNORECASE),
}


@dataclass
class JobListing:
    """One job listing, exactly as reported by JobDataLake."""

    job_id: str = ""
    title: str = ""
    company: str = ""
    location: str = ""
    remote_type: str = ""
    salary: str = ""
    employment_type: str = ""
    seniority: str = ""
    skills: tuple[str, ...] = ()
    apply_url: str = ""
    description_html: str = ""
    description_text: str = ""
    #: Countries the listing was returned for (more than one when a posting
    #: is indexed in several markets).
    matched_countries: list[str] = field(default_factory=list)
    #: Target roles the listing was returned for.
    matched_roles: list[str] = field(default_factory=list)
    #: True once the full description has been retrieved via ``get_job``.
    has_description: bool = False

    @property
    def searchable_text(self) -> str:
        """Everything we know about the listing, as one searchable blob."""
        parts = [self.title, self.company, " ".join(self.skills), self.description_text]
        return "\n".join(part for part in parts if part)

    @property
    def dedupe_key(self) -> str:
        """A stable key used to detect the same posting twice."""
        if self.job_id:
            return self.job_id.strip().lower()
        return f"{self.company.strip().lower()}|{self.title.strip().lower()}|{self.location.strip().lower()}"


def _split_skills(value: str) -> tuple[str, ...]:
    if not value or value.strip().lower() in {"not disclosed", "n/a", "-"}:
        return ()
    skills = [part.strip() for part in value.split(",")]
    return tuple(skill for skill in skills if skill)


def parse_search_results(text: str) -> list[JobListing]:
    """Parse the markdown returned by ``search_jobs`` into listings.

    The expected shape is::

        Found 625 jobs (showing 5):

        1. **Senior Platform Engineer** at ALTEN
           Munich, BY, de | hybrid | Not disclosed
           Skills: CI/CD, DevOps
           Apply: https://example.invalid/job/1
           ID: alten-senior-platform-engineer-r9mji

    Unknown or missing lines are ignored rather than guessed at.
    """
    listings: list[JobListing] = []
    current: JobListing | None = None

    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue

        entry = _ENTRY_RE.match(line)
        if entry:
            current = JobListing(
                title=entry.group("title").strip(),
                company=entry.group("company").strip(),
            )
            listings.append(current)
            continue

        if current is None:
            continue

        meta = _META_RE.match(line)
        if meta and "|" in line:
            current.location = meta.group("location").strip()
            current.remote_type = meta.group("remote").strip()
            current.salary = meta.group("salary").strip()
            continue

        for key, pattern in _FIELD_RES.items():
            field_match = pattern.match(line)
            if not field_match:
                continue
            value = field_match.group("value").strip()
            if key == "skills":
                current.skills = _split_skills(value)
            elif key == "apply":
                current.apply_url = value
            elif key == "id":
                current.job_id = value
            elif key == "location":
                current.location = value
            elif key == "salary":
                current.salary = value
            elif key == "seniority":
                current.seniority = value
            elif key == "type":
                current.employment_type = value
            break

    return listings


def parse_job_details(text: str) -> JobListing | None:
    """Parse the markdown + HTML returned by ``get_job`` into a listing."""
    if not text or not text.strip():
        return None

    header, _, body = (text or "").partition("\n---")
    listing = JobListing()

    for raw_line in header.splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        entry = _ENTRY_RE.match(line)
        if entry:
            listing.title = entry.group("title").strip()
            listing.company = entry.group("company").strip()
            continue
        for key, pattern in _FIELD_RES.items():
            field_match = pattern.match(line)
            if not field_match:
                continue
            value = field_match.group("value").strip()
            if key == "skills":
                listing.skills = _split_skills(value)
            elif key == "apply":
                listing.apply_url = value
            elif key == "id":
                listing.job_id = value
            elif key == "location":
                listing.location = value
            elif key == "salary":
                listing.salary = value
            elif key == "seniority":
                listing.seniority = value
            elif key == "type":
                listing.employment_type = value
            break

    listing.description_html = body.strip()
    listing.description_text = html_to_text(listing.description_html)
    listing.has_description = bool(listing.description_text)
    return listing


class JobDataLakeClient:
    """Thin, typed wrapper around the JobDataLake MCP tools."""

    def __init__(self, mcp: MCPClient) -> None:
        self._mcp = mcp

    @property
    def mcp(self) -> MCPClient:
        return self._mcp

    def search_jobs(
        self,
        *,
        query: str,
        countries: Iterable[str] | str,
        per_page: int = 5,
        semantic: str | None = None,
        skills: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> list[JobListing]:
        """Run a search and return the parsed listings.

        ``query`` is a keyword search over title/company/skills.  When
        ``semantic`` is given it is used instead (the server matches the
        posting body semantically), which tends to surface postings whose
        description is closer to the intent - for example sponsorship.
        """
        country_arg = countries if isinstance(countries, str) else ",".join(countries)
        arguments: dict[str, Any] = {
            "countries": country_arg,
            "per_page": int(per_page),
        }
        if semantic:
            arguments["semantic_query"] = semantic
        else:
            arguments["query"] = query
        if skills:
            arguments["skills"] = skills
        if extra:
            arguments.update(dict(extra))

        result = self._mcp.call_tool("search_jobs", arguments)
        return parse_search_results(result.text)

    def get_job(self, job_id: str) -> JobListing | None:
        """Fetch the full description of one listing."""
        if not job_id:
            return None
        try:
            result = self._mcp.call_tool("get_job", {"job_id": job_id})
        except MCPToolError:
            return None
        return parse_job_details(result.text)


def build_mcp_client(api_key: str, *, url: str = JOBDATALAKE_MCP_URL) -> MCPClient:
    """Create an MCP client authenticated for JobDataLake."""
    return MCPClient(
        url,
        headers={"X-API-Key": api_key},
        client_name="sponsored-job-engine",
        client_version="1.0.0",
    )


def merge_details(base: JobListing, details: JobListing) -> JobListing:
    """Merge the details fetched for ``base`` into ``base`` (in place)."""
    base.description_html = details.description_html
    base.description_text = details.description_text
    base.has_description = details.has_description
    for attr in (
        "seniority",
        "employment_type",
        "salary",
        "location",
        "apply_url",
        "remote_type",
    ):
        value = getattr(details, attr)
        if value:
            setattr(base, attr, value)
    if details.skills:
        base.skills = details.skills
    if details.job_id and not base.job_id:
        base.job_id = details.job_id
    return base


def clean_location(location: str) -> str:
    """Normalise a location string for display."""
    return collapse_whitespace(location)
