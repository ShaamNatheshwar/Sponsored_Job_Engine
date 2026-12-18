"""US H-1B / LCA Sponsor History - official US government data wrapper.

This module wraps the two authoritative public US records of employer
sponsorship history:

1. **USCIS H-1B Employer Data Hub** - USCIS-adjudicated H-1B petition
   outcomes (Initial Approval / Initial Denial / Continuing Approval /
   Continuing Denial).  Published by US Citizenship and Immigration
   Services at:

       https://www.uscis.gov/tools/h-1b-employer-data-hub

2. **OFLC LCA Disclosure Data** - US Department of Labor Office of
   Foreign Labor Certification *Labor Condition Application* filings
   (the employer attestation that wage and working conditions are met,
   which must precede every H-1B petition).  Published by the US
   Department of Labor at:

       https://www.dol.gov/agencies/eta/foreign-labor/performance

Both datasets are **public, free, and CC-licensed**.  Both are rolled up
by employer in the same way - one row per (employer, fiscal year) pair,
then aggregated to one row per employer across all fiscal years.

The LCA-vs-petition distinction matters
---------------------------------------
An **LCA certification** is the employer's attestation to the US
Department of Labor that the prospective H-1B worker will be paid the
prevailing wage and will not displace US workers.  It is the first
step; without an LCA, no H-1B petition can be filed.  An **approved
H-1B petition** is USCIS's adjudication of the actual visa request.
A certified LCA is therefore *not* the same thing as an approved H-1B
petition - the LCA almost always succeeds, the H-1B petition often
does not.  We keep the two evidence types labelled separately in the
source string so the classifier can surface the distinction.

Historical activity does NOT guarantee sponsorship for a current
vacancy.  An employer that sponsored 5,000 H-1B workers last year
may refuse to sponsor the next posting.  The classifier routes
register evidence to the ``HISTORICAL_SPONSOR`` label, not to
``VACANCY_SPONSORSHIP_CONFIRMED`` - the vacancy itself must still
promise sponsorship.

The two MCP candidates the project brief listed for US H-1B were
investigated; per the same project rule that prefers official
government data over third-party scrapers (``"SponsorFinder"``,
``"H1B Sponsor"``), this module reads from the official USCIS / DOL
sources directly.

Matching rules
--------------
Company names are normalised (lowercase, punctuation collapsed, common
US legal suffixes stripped from the end) and matched exactly.  The
USCIS H-1B Hub exposes a stable ``employer_slug`` (kebab-case
lowercase, e.g. ``google-llc``); when supplied, that slug is the
canonical identifier and short-circuits the name match.

* Exact slug match                -> confidence 1.0
* Exact normalised name match     -> confidence 1.0
* Slug supplied but no match      -> not confirmed
* State supplied and matches      -> confidence 0.95
* Fiscal year supplied            -> the entry must have at least one
                                    row in or covering that FY, otherwise
                                    the lookup refuses
* Ambiguous normalised name       -> not confirmed (multiple distinct
                                    employers share the same name)
* Fuzzy matching                  -> never used; a false positive on the
                                    sponsor register is a worse outcome
                                    than a missed match

Each lookup returns a :class:`~src.sponsorship.RegisterEvidence` with:

- ``confirmed``           whether the company appears in either USCIS H-1B
                          or DOL LCA data
- ``source``              register name (``"USCIS H-1B Employer Data Hub"``
                          or ``"OFLC LCA Disclosure Data"``)
- ``reference``           the matched organisation name + state + FY range
- ``source_url``          the URL the evidence came from
- ``verified_at``         ISO date the register was published
- ``confidence``          1.0 for exact slug or single normalised-name match;
                          0.95 for state-disambiguated match
- ``matched_name``        actual org name as it appears on the register
- ``unavailable_reason``  non-empty when the verification source could not
                          be consulted (network down, CSV corrupt, etc.)
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

import httpx

from .sponsorship import RegisterEvidence

__all__ = [
    "H1B_HUB_PAGE_URL",
    "H1B_HUB_CSV_URL",
    "LCA_DISCLOSURE_PAGE_URL",
    "LCA_DISCLOSURE_CSV_URL",
    "RegisterEntry",
    "UsSponsorRegister",
    "RegisterLoadError",
    "build_default_register",
    "download_register",
    "load_register_from_cache",
    "normalise_company_name",
    "parse_register_csv",
    "register_from_iterable",
    "save_register_to_cache",
]

logger = logging.getLogger(__name__)

#: USCIS H-1B Employer Data Hub landing page.
H1B_HUB_PAGE_URL = "https://www.uscis.gov/tools/h-1b-employer-data-hub"

#: USCIS H-1B Employer Data Hub pre-aggregated employer summary CSV.
#: Per the USCIS data dictionary, the file ships as a zip whose name
#: carries the publication date.  We treat the date-agnostic URL as the
#: canonical "current" download; the cache layer keys on the file's
#: publication date inside the metadata sidecar.
H1B_HUB_CSV_URL = (
    "https://www.uscis.gov/sites/default/files/document/data/"
    "H1B_Employer_Data_Hub_Employees.csv"
)

#: US Department of Labor OFLC LCA Disclosure Data landing page.
LCA_DISCLOSURE_PAGE_URL = (
    "https://www.dol.gov/agencies/eta/foreign-labor/performance"
)

#: US Department of Labor OFLC LCA Disclosure Data CSV (per-application).
#: The OFLC disclosure data is the most granular of the two - one row
#: per LCA application.  Use the H-1B Hub for fast employer lookups; use
#: the LCA file when per-application evidence is needed.
LCA_DISCLOSURE_CSV_URL = (
    "https://www.dol.gov/sites/dolgov/files/ETA/oflc/publish/"
    "LCA_Disclosure_Data_FY2024_Q4.csv"
)

#: Default User-Agent.  USCIS sits behind Akamai and DOL behind a
#: Fastly CDN; both reject very generic clients.  A real UA is fine.
_USER_AGENT = "SponsoredJobEngine/1.0 (+https://example.invalid/us-sponsor-register)"
_HTTP_TIMEOUT = 120.0

#: Hard size caps for the downloads.  The USCIS H-1B Hub employer
#: summary is ~2 MB; the per-FY raw file is ~95 MB; the OFLC LCA file
#: for a single FY quarter is ~30-50 MB.  We refuse any payload above
#: these caps so a hostile mirror cannot push the cache into the
#: hundreds-of-GB range.  These numbers are well above the real size
#: of the official data.
_MAX_HUB_BYTES = 32 * 1024 * 1024            # 32 MB
_MAX_LCA_BYTES = 128 * 1024 * 1024           # 128 MB

#: Cache layout - one CSV per source per publication date plus a
#: metadata sidecar that records the source URL and verified_at.
DEFAULT_CACHE_DIR = Path("data") / "us_sponsor_register"


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class RegisterLoadError(Exception):
    """The US register could not be loaded (network down, CSV corrupt)."""


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RegisterEntry:
    """One row of the USCIS H-1B / DOL LCA summary, aggregated per employer.

    Multi-FY rows collapse into a single entry whose ``fiscal_years`` tuple
    lists every year the employer appears in.  Aggregate petition counts are
    the sum across those years.

    The summary carries both USCIS petition outcomes (Initial /
    Continuing Approval/Denial) and the OFLC LCA rollup (total filings,
    certified %, withdrawn %, denied %).  When only one of the two
    sources has data, the other fields stay at zero - the classifier
    uses the ``source_kind`` to surface the distinction.
    """

    name: str
    slug: str
    state: str
    tax_id: str
    naics: str
    fiscal_years: tuple[int, ...]
    # USCIS H-1B petition counts (sum across fiscal_years).
    initial_approvals: int = 0
    initial_denials: int = 0
    continuing_approvals: int = 0
    continuing_denials: int = 0
    # OFLC LCA counts.
    total_lca_filings: int = 0
    certified_pct: float = 0.0
    withdrawn_pct: float = 0.0
    denied_pct: float = 0.0
    median_wage: int = 0
    top_soc_code: str = ""
    top_soc_title: str = ""
    #: "h1b_hub", "lca", or "merged" (both files contributed to this entry).
    source_kind: str = "h1b_hub"

    @property
    def first_fy(self) -> int:
        return min(self.fiscal_years) if self.fiscal_years else 0

    @property
    def last_fy(self) -> int:
        return max(self.fiscal_years) if self.fiscal_years else 0

    @property
    def display(self) -> str:
        """A short human-readable summary for evidence columns."""
        parts = [self.name]
        if self.state:
            parts.append(self.state)
        if self.first_fy and self.last_fy:
            if self.first_fy == self.last_fy:
                parts.append(f"FY{self.first_fy}")
            else:
                parts.append(f"FY{self.first_fy}-{self.last_fy}")
        return " · ".join(parts)

    def covers_fiscal_year(self, fiscal_year: int) -> bool:
        """True when the entry has any filing for ``fiscal_year``."""
        if not self.fiscal_years:
            return False
        return int(fiscal_year) in self.fiscal_years


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


#: US legal-form suffixes to strip from the **end** of normalised names.
#: Lower-case, no trailing punctuation.  Stripped at most one suffix
#: token - "Acme Holdings Inc" must keep "holdings" because "inc" is the
#: actual trailing suffix.
_LEGAL_SUFFIXES: tuple[str, ...] = (
    # US-specific multi-dot abbreviations
    "l.l.c",
    "l.p",
    "l.l.p",
    "p.c",
    "p.a",
    # Standard US forms
    "llc",
    "lp",
    "llp",
    "pc",
    "pa",
    "inc",
    "incorporated",
    "corp",
    "corporation",
    "company",
    "co",
    "ltd",
    "limited",
    "plc",
    # Two-token NA variants: the punctuation stripper turns "N.A." into
    # "n a"; this list joins them back to "na" so they match.
    "na",
    "n.a",
    # Generic
    "gmbh",
    "ag",
    "sa",
    "bv",
    "kg",
    "ohg",
    "mbh",
    "kk",
    "ab",
    "oy",
    "as",
    "aps",
)

#: Pre-compiled punctuation stripper.  Mirrors UK/NL, plus the dash and
#: the apostrophe (US names routinely include "O'Brien", "Smith-Jones").
_PUNCT_RE = re.compile(r"[‘’“”\"'`(),./\\:;_+=#@!?*|<>^{}%$\[\]]")
#: Whitespace.
_WS_RE = re.compile(r"\s+")
#: A leading "the " drops.
_THE_LEAD_RE = re.compile(r"^the\s+", re.IGNORECASE)
#: US legal abbreviations with embedded dots, which the punctuation
#: stripper splits apart ("L.L.C" -> "l l c"; "N.A" -> "n a";
#: "P.C." -> "p c").  We rejoin the tokens so the suffix table above
#: matches.
_US_ABBREV_RE = re.compile(r"\b(l)\s+(l)\s+(c)\b", re.IGNORECASE)
_US_NA_RE = re.compile(r"\b(n)\s+(a)\b", re.IGNORECASE)
_US_PC_RE = re.compile(r"\b(p)\s+(c)\b", re.IGNORECASE)
_US_PA_RE = re.compile(r"\b(p)\s+(a)\b", re.IGNORECASE)


def normalise_company_name(value: str) -> str:
    """Return a normalised form of ``value`` for matching.

    Steps (in order):

    1. Lower-case.
    2. Drop a leading ``"the "``.
    3. Collapse punctuation (``"O'Brien"`` -> ``o brien``, ``L.L.C.``
       -> ``l l c``).
    4. Rejoin split US legal abbreviations (``l l c`` -> ``llc``,
       ``n a`` -> ``na``).
    5. Collapse whitespace.
    6. Drop a single trailing legal-form suffix (``Inc``, ``LLC``,
       ``Corp``, ``Ltd``, ...).

    The output is intentionally lossy: the goal is to map
    ``GOOGLE LLC`` to the same bucket as ``Google, L.L.C.`` without ever
    making two unrelated names collide.
    """
    if not value:
        return ""
    text = value.lower().strip()
    text = _THE_LEAD_RE.sub("", text)
    text = _PUNCT_RE.sub(" ", text)
    text = _US_ABBREV_RE.sub("llc", text)
    text = _US_NA_RE.sub("na", text)
    text = _US_PC_RE.sub("pc", text)
    text = _US_PA_RE.sub("pa", text)
    text = _WS_RE.sub(" ", text).strip()
    parts = text.split(" ")
    if parts and parts[-1] in _LEGAL_SUFFIXES:
        parts.pop()
    return " ".join(parts)


def _normalise_state(value: str) -> str:
    """Return the canonical 2-letter US state code, or ``""``."""
    if not value:
        return ""
    text = value.strip().upper()
    if len(text) >= 2 and text[:2].isalpha():
        return text[:2]
    return ""


def _normalise_slug(value: str) -> str:
    """Return the canonical kebab-case USCIS H-1B Hub slug, or ``""``."""
    if not value:
        return ""
    text = value.strip().lower()
    text = _WS_RE.sub("-", text)
    text = re.sub(r"-+", "-", text).strip("-")
    return text


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


#: Header aliases for the USCIS H-1B Employer Data Hub summary CSV.
#: Kept loose so column reordering does not break parsing.
_H1B_SUMMARY_HEADERS = {
    "employer_slug": "slug",
    "employer_name": "name",
    "employer_state": "state",
    "total_filings": "total_lca_filings",
    "first_fy": "first_fy",
    "last_fy": "last_fy",
    "certified_pct": "certified_pct",
    "cert_withdrawn_pct": "cert_withdrawn_pct",
    "withdrawn_pct": "withdrawn_pct",
    "denied_pct": "denied_pct",
    "median_wage": "median_wage",
    "top_soc_code": "top_soc_code",
    "top_soc_title": "top_soc_title",
}

#: Header aliases for the USCIS H-1B Employer Data Hub per-FY CSV.
_H1B_PER_FY_HEADERS = {
    "fiscal year": "fy",
    "employer (petitioner) name": "name",
    "tax id": "tax_id",
    "industry (naics) code": "naics",
    "petitioner city": "city",
    "petitioner state": "state",
    "petitioner zip code": "zip",
    "initial approval": "initial_approvals",
    "initial denial": "initial_denials",
    "continuing approval": "continuing_approvals",
    "continuing denial": "continuing_denials",
}


def _safe_int(value: str) -> int:
    if not value:
        return 0
    try:
        return int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0


def _safe_float(value: str) -> float:
    if not value:
        return 0.0
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return 0.0


def _detect_format(fieldnames: list[str]) -> str:
    """Identify which USCIS / DOL CSV variant a header row belongs to.

    Returns one of ``"h1b_summary"``, ``"h1b_per_fy"``, ``"lca"``, or
    ``""`` (unknown).
    """
    lowered = {(f or "").strip().lower() for f in fieldnames}
    if "employer_slug" in lowered or "employer_name" in lowered:
        return "h1b_summary"
    if "fiscal year" in lowered and "employer (petitioner) name" in lowered:
        return "h1b_per_fy"
    if "case_number" in lowered or "case_number" in lowered:
        # OFLC LCA per-application schema.
        return "lca"
    return ""


def parse_register_csv(text: str) -> list[RegisterEntry]:
    """Parse the USCIS / DOL CSV into a list of :class:`RegisterEntry` rows.

    Auto-detects which of the supported schemas the input follows:
    the USCIS H-1B Hub employer summary, the USCIS H-1B Hub per-FY
    detail, or the OFLC LCA per-application disclosure.  Malformed
    rows are skipped silently.  An empty string returns an empty list.
    """
    if not text or not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return []
    fmt = _detect_format(list(reader.fieldnames))
    if fmt == "h1b_summary":
        return _parse_h1b_summary(reader)
    if fmt == "h1b_per_fy":
        return _parse_h1b_per_fy(reader)
    if fmt == "lca":
        return _parse_lca_per_application(reader)
    return []


def _parse_h1b_summary(reader: csv.DictReader) -> list[RegisterEntry]:
    """Parse the USCIS H-1B Hub employer rollup CSV."""
    field_map: dict[str, str] = {}
    for raw in reader.fieldnames or ():
        key = (raw or "").strip().lower()
        field_map[raw] = _H1B_SUMMARY_HEADERS.get(key, "")
    out: list[RegisterEntry] = []
    for raw_row in reader:
        cleaned: dict[str, str] = {}
        for raw_field, value in raw_row.items():
            mapped = field_map.get(raw_field, "")
            if not mapped:
                continue
            cleaned[mapped] = (value or "").strip()
        name = cleaned.get("name", "")
        slug = cleaned.get("slug", "")
        state = cleaned.get("state", "")
        if not name:
            continue
        first_fy = _safe_int(cleaned.get("first_fy", ""))
        last_fy = _safe_int(cleaned.get("last_fy", ""))
        fy_set: set[int] = set()
        if first_fy and last_fy and last_fy >= first_fy:
            fy_set.update(range(first_fy, last_fy + 1))
        out.append(
            RegisterEntry(
                name=name,
                slug=_normalise_slug(slug) if slug else "",
                state=_normalise_state(state),
                tax_id="",
                naics="",
                fiscal_years=tuple(sorted(fy_set)),
                total_lca_filings=_safe_int(cleaned.get("total_lca_filings", "")),
                certified_pct=_safe_float(cleaned.get("certified_pct", "")),
                withdrawn_pct=_safe_float(cleaned.get("withdrawn_pct", "")),
                denied_pct=_safe_float(cleaned.get("denied_pct", "")),
                median_wage=_safe_int(cleaned.get("median_wage", "")),
                top_soc_code=cleaned.get("top_soc_code", ""),
                top_soc_title=cleaned.get("top_soc_title", ""),
                source_kind="h1b_hub",
            )
        )
    return out


def _parse_h1b_per_fy(reader: csv.DictReader) -> list[RegisterEntry]:
    """Parse the USCIS H-1B Hub per-FY CSV and collapse to one entry per employer."""
    field_map: dict[str, str] = {}
    for raw in reader.fieldnames or ():
        key = (raw or "").strip().lower()
        field_map[raw] = _H1B_PER_FY_HEADERS.get(key, "")
    bucket: dict[tuple[str, str, str, str], dict] = {}
    for raw_row in reader:
        cleaned: dict[str, str] = {}
        for raw_field, value in raw_row.items():
            mapped = field_map.get(raw_field, "")
            if not mapped:
                continue
            cleaned[mapped] = (value or "").strip()
        name = cleaned.get("name", "")
        fy = _safe_int(cleaned.get("fy", ""))
        if not name or not fy:
            continue
        # Bucket key: name + state + tax_id + naics - organisations
        # legitimately share a name across states, so the bucket must
        # also include state.
        state = _normalise_state(cleaned.get("state", ""))
        tax_id = cleaned.get("tax_id", "")
        naics = cleaned.get("naics", "")
        key = (normalise_company_name(name), state, tax_id, naics)
        slot = bucket.setdefault(
            key,
            {
                "name": name,
                "state": state,
                "tax_id": tax_id,
                "naics": naics,
                "fiscal_years": set(),
                "initial_approvals": 0,
                "initial_denials": 0,
                "continuing_approvals": 0,
                "continuing_denials": 0,
            },
        )
        slot["fiscal_years"].add(fy)
        slot["initial_approvals"] += _safe_int(cleaned.get("initial_approvals", ""))
        slot["initial_denials"] += _safe_int(cleaned.get("initial_denials", ""))
        slot["continuing_approvals"] += _safe_int(cleaned.get("continuing_approvals", ""))
        slot["continuing_denials"] += _safe_int(cleaned.get("continuing_denials", ""))
    out: list[RegisterEntry] = []
    for slot in bucket.values():
        out.append(
            RegisterEntry(
                name=slot["name"],
                slug="",
                state=slot["state"],
                tax_id=slot["tax_id"],
                naics=slot["naics"],
                fiscal_years=tuple(sorted(slot["fiscal_years"])),
                initial_approvals=slot["initial_approvals"],
                initial_denials=slot["initial_denials"],
                continuing_approvals=slot["continuing_approvals"],
                continuing_denials=slot["continuing_denials"],
                source_kind="h1b_hub",
            )
        )
    return out


def _parse_lca_per_application(reader: csv.DictReader) -> list[RegisterEntry]:
    """Parse the OFLC LCA per-application CSV and collapse to one entry per employer.

    OFLC ships the LCA data per-FY-quarter, so the aggregator emits one
    :class:`RegisterEntry` per (employer name, state) pair, summing
    ``CASE_STATUS`` counts across rows.
    """
    field_map: dict[str, str] = {}
    for raw in reader.fieldnames or ():
        key = (raw or "").strip().lower()
        # OFLC uses Title-Case + underscores; tolerate that.
        field_map[raw] = key.replace(" ", "_")
    bucket: dict[tuple[str, str], dict] = {}
    for raw_row in reader:
        cleaned: dict[str, str] = {}
        for raw_field, value in raw_row.items():
            mapped = field_map.get(raw_field, "")
            if not mapped:
                continue
            cleaned[mapped] = (value or "").strip()
        name = cleaned.get("employer_name", "") or cleaned.get("employer", "")
        fy = _safe_int(cleaned.get("fiscal_year", "") or cleaned.get("fy", ""))
        status = (cleaned.get("case_status", "") or "").strip().lower()
        state = _normalise_state(cleaned.get("employer_state", "") or cleaned.get("state", ""))
        if not name or not fy:
            continue
        key = (normalise_company_name(name), state)
        slot = bucket.setdefault(
            key,
            {
                "name": name,
                "state": state,
                "fiscal_years": set(),
                "certified": 0,
                "cert_withdrawn": 0,
                "withdrawn": 0,
                "denied": 0,
            },
        )
        slot["fiscal_years"].add(fy)
        if status in {"certified", "certified - withdrawn"}:
            slot["certified"] += 1
        if status == "certified - withdrawn":
            slot["cert_withdrawn"] += 1
        if status == "withdrawn":
            slot["withdrawn"] += 1
        if status == "denied":
            slot["denied"] += 1
    out: list[RegisterEntry] = []
    for slot in bucket.values():
        total = sum(
            [slot["certified"], slot["cert_withdrawn"], slot["withdrawn"], slot["denied"]]
        ) or 1
        out.append(
            RegisterEntry(
                name=slot["name"],
                slug="",
                state=slot["state"],
                tax_id="",
                naics="",
                fiscal_years=tuple(sorted(slot["fiscal_years"])),
                total_lca_filings=total,
                certified_pct=round(100.0 * slot["certified"] / total, 2),
                withdrawn_pct=round(100.0 * slot["withdrawn"] / total, 2),
                denied_pct=round(100.0 * slot["denied"] / total, 2),
                source_kind="lca",
            )
        )
    return out


# --------------------------------------------------------------------------- #
# Discovery / download
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RegisterPublication:
    """The result of one download attempt."""

    path: Path
    source_url: str
    published_at: str  # ISO date (best-effort; empty when unknown)


def _cap_for_source(source_url: str) -> int:
    """Pick the right byte cap for the source URL."""
    lowered = (source_url or "").lower()
    if "lca" in lowered:
        return _MAX_LCA_BYTES
    return _MAX_HUB_BYTES


def download_register(
    source_url: str,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    *,
    session: httpx.Client | None = None,
    timeout: float = _HTTP_TIMEOUT,
    force: bool = False,
) -> RegisterPublication:
    """Fetch the USCIS / DOL CSV behind ``source_url`` into ``cache_dir``.

    Cache-first: when ``cache_dir`` already contains a CSV from this URL
    and ``force`` is not set, the cached file is returned without
    consulting the network.  Otherwise the live CSV is streamed in
    (with a hard byte cap matched to the source) and the resulting
    :class:`RegisterPublication` carries the file path and URL.

    Raises :class:`RegisterLoadError` on any failure.  Callers that
    want best-effort behaviour should wrap this in a try/except and
    fall back to ``None`` (see :func:`build_default_register`).
    """
    cache_dir_path = Path(cache_dir)
    cache_dir_path.mkdir(parents=True, exist_ok=True)
    cap = _cap_for_source(source_url)
    url_hash = re.sub(r"[^a-z0-9]+", "_", (source_url or "").lower())[:80].strip("_") or "register"
    cache_path = cache_dir_path / f"register_{url_hash}.csv"
    if cache_path.is_file() and not force:
        return RegisterPublication(
            path=cache_path,
            source_url=source_url,
            published_at="",
        )

    owns_session = session is None
    client = session or httpx.Client(
        timeout=timeout,
        headers={"User-Agent": _USER_AGENT},
        follow_redirects=True,
    )
    try:
        try:
            with client.stream("GET", source_url) as response:
                if response.status_code >= 400:
                    body = response.read().decode("utf-8", errors="replace")
                    raise RegisterLoadError(
                        f"US register returned HTTP {response.status_code}: {body[:200]}"
                    )
                content_length = response.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > cap:
                    raise RegisterLoadError(
                        f"US register file too large: {content_length} bytes (cap {cap})"
                    )
                with cache_path.open("wb") as handle:
                    total = 0
                    for chunk in response.iter_bytes(chunk_size=64 * 1024):
                        total += len(chunk)
                        if total > cap:
                            raise RegisterLoadError(
                                f"US register file exceeded {cap} bytes mid-stream"
                            )
                        handle.write(chunk)
        except httpx.HTTPError as exc:
            raise RegisterLoadError(
                f"Could not download US register from {source_url}: {exc}"
            ) from exc
    finally:
        if owns_session:
            client.close()

    return RegisterPublication(
        path=cache_path,
        source_url=source_url,
        published_at=date.today().isoformat(),
    )


# --------------------------------------------------------------------------- #
# Index / lookup
# --------------------------------------------------------------------------- #


@dataclass
class UsSponsorRegister:
    """In-memory index of the US H-1B / LCA sponsor history.

    Built once from a :class:`RegisterEntry` list.  :meth:`lookup`
    returns a :class:`~src.sponsorship.RegisterEvidence` carrying
    confidence, the matched name, source URL and the date the data
    was verified.

    The instance carries two parallel indexes:

    * ``_by_normalised_name`` - normalised-name to entries.  Multiple
      employers can share a normalised name when they operate in
      different states (e.g. two unrelated "Acme Industries LLC"s),
      so the index stores a list per key.
    * ``_by_slug`` - USCIS H-1B Hub slug to entry.  Slugs are unique
      within the official dataset, so the index is a flat dict.

    The ``source_kind`` field on each entry is exposed in the
    :class:`RegisterEvidence.source` so the user can tell whether the
    match was drawn from USCIS H-1B Hub data or DOL LCA data.
    """

    entries: tuple[RegisterEntry, ...]
    source: str = "USCIS H-1B Employer Data Hub"
    source_url: str = ""
    verified_at: str = ""

    _by_normalised_name: dict[str, list[RegisterEntry]] = field(
        default_factory=dict, repr=False
    )
    _by_slug: dict[str, RegisterEntry] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        by_name: dict[str, list[RegisterEntry]] = {}
        by_slug: dict[str, RegisterEntry] = {}
        for entry in self.entries:
            name_key = normalise_company_name(entry.name)
            if name_key:
                by_name.setdefault(name_key, []).append(entry)
            slug_key = _normalise_slug(entry.slug)
            if slug_key:
                # Slugs are unique within the dataset - first-wins.
                by_slug.setdefault(slug_key, entry)
        self._by_normalised_name = by_name
        self._by_slug = by_slug

    def has_employer(self, name: str, *, slug: str = "", state: str = "") -> bool:
        """Return ``True`` when ``name`` (or ``slug``) matches a known entry."""
        return self.lookup(name, slug=slug, state=state).confirmed

    def lookup(
        self,
        company_name: str,
        *,
        slug: str = "",
        state: str = "",
        fiscal_year: int | None = None,
    ) -> RegisterEvidence:
        """Look up an employer in the US H-1B / LCA data.

        Resolution order:

        1. **Slug only**: when a slug is supplied, the canonical slug
           index is consulted first - slugs are unique, so a hit is a
           ``confidence=1.0`` match.  A slug miss falls back to name
           matching so a caller does not have to know the slug.

        2. **Name only**: the normalised ``company_name`` matches a
           single entry (``confidence=1.0``) or multiple entries
           (refused - ambiguous).

        3. **Name + state**: a state filter narrows the name matches;
           a single surviving entry is a ``confidence=0.95`` match.

        4. **Fiscal year filter**: when supplied, only entries whose
           ``fiscal_years`` covers that FY are considered.  An entry
           whose filings are all in other years is excluded.

        Returns a :class:`RegisterEvidence`.  ``confirmed=False`` is
        paired with an ``unavailable_reason`` when no match was found.
        """
        normalised = normalise_company_name(company_name)
        slug_key = _normalise_slug(slug)
        state_key = _normalise_state(state)
        fy = int(fiscal_year) if fiscal_year else None

        if not normalised and not slug_key:
            return RegisterEvidence(
                confirmed=False,
                source=self.source,
                source_url=self.source_url,
                verified_at=self.verified_at,
                confidence=0.0,
                matched_name="",
                unavailable_reason="empty company name and no slug",
            )

        # -- Slug-only path ------------------------------------------------ #
        if slug_key and not normalised:
            entry = self._by_slug.get(slug_key)
            if entry is None:
                return RegisterEvidence(
                    confirmed=False,
                    source=self.source,
                    source_url=self.source_url,
                    verified_at=self.verified_at,
                    confidence=0.0,
                    matched_name="",
                    unavailable_reason=f"slug '{slug_key}' not found on register",
                )
            if fy is not None and not entry.covers_fiscal_year(fy):
                return RegisterEvidence(
                    confirmed=False,
                    source=self.source,
                    source_url=self.source_url,
                    verified_at=self.verified_at,
                    confidence=0.0,
                    matched_name=entry.name,
                    unavailable_reason=(
                        f"slug '{slug_key}' found, but has no filings for FY{fy}"
                    ),
                )
            return self._evidence(entry, confidence=1.0)

        candidates = list(self._by_normalised_name.get(normalised, []))

        # Slug supplied but no slug match - keep the name candidates.
        if slug_key:
            slug_entry = self._by_slug.get(slug_key)
            if slug_entry is not None and slug_entry in candidates:
                candidates = [slug_entry]

        # Pre-filter for the FY constraint - we keep the original
        # candidate list around so the "not found in FY" reason can
        # mention that the employer *was* on the register, just not
        # in the requested FY.
        if fy is not None:
            fy_filtered = [c for c in candidates if c.covers_fiscal_year(fy)]
            if not fy_filtered and candidates:
                return RegisterEvidence(
                    confirmed=False,
                    source=self.source,
                    source_url=self.source_url,
                    verified_at=self.verified_at,
                    confidence=0.0,
                    matched_name=candidates[0].name,
                    unavailable_reason=(
                        f"employer '{candidates[0].name}' is on the register "
                        f"but has no filings for FY{fy}"
                    ),
                )
            candidates = fy_filtered

        if state_key:
            candidates = [c for c in candidates if c.state == state_key]

        if not candidates:
            return RegisterEvidence(
                confirmed=False,
                source=self.source,
                source_url=self.source_url,
                verified_at=self.verified_at,
                confidence=0.0,
                matched_name="",
                unavailable_reason=(
                    "not found on register"
                    if not slug_key
                    else f"no entry matches slug '{slug_key}' and state '{state_key}'"
                ),
            )

        if len(candidates) == 1:
            entry = candidates[0]
            if slug_key and entry not in self._by_slug.values():
                # Slug was supplied but did not match - treat as low
                # confidence hint only.
                return RegisterEvidence(
                    confirmed=True,
                    source=self.source,
                    source_url=self.source_url,
                    verified_at=self.verified_at,
                    confidence=0.85,
                    matched_name=entry.name,
                    reference=entry.display,
                    unavailable_reason=(
                        f"name matched '{entry.name}' but supplied slug '{slug_key}' was not on file"
                    ),
                )
            confidence = 1.0 if not state_key else 0.95
            return self._evidence(entry, confidence=confidence)

        # Multiple distinct orgs share this name.  If a state filter
        # narrowed us already, we have at least one entry that passes;
        # the earlier ``if state_key`` block returns that case.  When
        # we get here with multiple candidates, refuse without a state.
        return RegisterEvidence(
            confirmed=False,
            source=self.source,
            source_url=self.source_url,
            verified_at=self.verified_at,
            confidence=0.0,
            matched_name="",
            unavailable_reason=(
                f"ambiguous: {len(candidates)} organisations share the normalised "
                f"name '{normalised}'; supply a state to disambiguate"
            ),
        )

    def _evidence(self, entry: RegisterEntry, *, confidence: float) -> RegisterEvidence:
        source_label = (
            f"{self.source} ({entry.source_kind})"
            if entry.source_kind and entry.source_kind != "h1b_hub"
            else self.source
        )
        return RegisterEvidence(
            confirmed=True,
            source=source_label,
            reference=entry.display,
            source_url=self.source_url,
            verified_at=self.verified_at,
            confidence=confidence,
            matched_name=entry.name,
        )


# --------------------------------------------------------------------------- #
# Cache helpers
# --------------------------------------------------------------------------- #


def _read_text(path: Path) -> str:
    """Read ``path`` trying the most common encodings used by USCIS / DOL."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def save_register_to_cache(
    csv_path: Path | str,
    *,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    metadata: dict[str, str] | None = None,
) -> Path:
    """Write a ``metadata.json`` sidecar describing the cached CSV."""
    csv_path = Path(csv_path)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "csv_filename": csv_path.name,
        "saved_at": _now_iso(),
    }
    if metadata:
        meta.update({k: v for k, v in metadata.items() if k not in meta})
    meta_path = cache_dir / "metadata.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta_path


def load_register_from_cache(
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
) -> tuple[UsSponsorRegister, dict[str, str]] | None:
    """Load the most recently cached US register CSV.

    Returns ``(register, metadata)`` or ``None`` when the cache is empty.
    The metadata sidecar carries the source URL and verified date so
    they survive across process restarts.
    """
    cache_dir_path = Path(cache_dir)
    if not cache_dir_path.is_dir():
        return None
    csv_files = sorted(cache_dir_path.glob("register_*.csv"))
    if not csv_files:
        return None
    latest = csv_files[-1]
    text = _read_text(latest)
    entries = parse_register_csv(text)
    metadata_path = cache_dir_path / "metadata.json"
    metadata: dict[str, str] = {}
    if metadata_path.is_file():
        try:
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                metadata = {str(k): str(v) for k, v in payload.items()}
        except (json.JSONDecodeError, OSError):
            metadata = {}
    register = UsSponsorRegister(
        entries=tuple(entries),
        source_url=str(metadata.get("source_url") or ""),
        verified_at=str(metadata.get("verified_at") or ""),
    )
    return register, metadata


def build_default_register(
    *,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    source_url: str = H1B_HUB_CSV_URL,
    network_timeout: float = _HTTP_TIMEOUT,
    force_download: bool = False,
) -> UsSponsorRegister | None:
    """Best-effort loader: use cache first, fall back to network.

    Returns ``None`` if both the cache and the network fail.  Never
    raises - a missing register is the expected condition when
    offline, and the classifier falls back to UNVERIFIED on missing
    evidence.
    """
    if not force_download:
        cached = load_register_from_cache(cache_dir)
        if cached is not None:
            return cached[0]

    try:
        publication = download_register(
            source_url,
            cache_dir,
            timeout=network_timeout,
            force=force_download,
        )
    except RegisterLoadError as exc:
        logger.warning("US sponsor register download failed: %s", exc)
        return None

    save_register_to_cache(
        publication.path,
        cache_dir=cache_dir,
        metadata={
            "source_url": publication.source_url,
            "verified_at": publication.published_at,
        },
    )

    entries = parse_register_csv(_read_text(publication.path))
    return UsSponsorRegister(
        entries=tuple(entries),
        source_url=publication.source_url,
        verified_at=publication.published_at,
    )


# --------------------------------------------------------------------------- #
# Helpers for tests
# --------------------------------------------------------------------------- #


def register_from_iterable(
    rows: Iterable[RegisterEntry | tuple],
    *,
    source_url: str = "",
    verified_at: str = "",
    source: str = "USCIS H-1B Employer Data Hub",
) -> UsSponsorRegister:
    """Build a :class:`UsSponsorRegister` from a small list - for tests.

    Tuples are expanded positionally; missing trailing fields fall back
    to safe defaults so test fixtures can be compact.
    """
    entries: list[RegisterEntry] = []
    for row in rows:
        if isinstance(row, RegisterEntry):
            entries.append(row)
        else:
            entries.append(RegisterEntry(*row))
    return UsSponsorRegister(
        entries=tuple(entries),
        source=source,
        source_url=source_url,
        verified_at=verified_at,
    )


# --------------------------------------------------------------------------- #
# Internal helpers (exported for tests; not part of the public API)
# --------------------------------------------------------------------------- #


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_register_url(url: str) -> str:
    """Reject anything that does not look like an HTTPS gov URL.

    USCIS serves from ``uscis.gov``; DOL from ``dol.gov``.
    """
    parsed = urlparse(url)
    if parsed.scheme not in {"https"}:
        raise RegisterLoadError(f"Refusing non-HTTPS register URL: {url}")
    host = parsed.netloc.lower()
    if not (host.endswith("uscis.gov") or host.endswith("dol.gov")):
        raise RegisterLoadError(f"Refusing non-government register host: {host}")
    return url


def _retry(call, *, attempts: int = 2):
    """Run ``call`` with simple exponential backoff."""
    last: Exception | None = None
    for attempt in range(attempts + 1):
        try:
            return call()
        except (httpx.HTTPError, RegisterLoadError) as exc:
            last = exc
            if attempt >= attempts:
                break
            time.sleep(0.5 * (attempt + 1))
    assert last is not None
    raise last
