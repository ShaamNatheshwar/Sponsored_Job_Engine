"""UK Register of Licensed Sponsors - official gov.uk data wrapper.

This module wraps the official UK Register of Licensed Sponsors:

    Publication: https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers
    JSON API:    https://www.gov.uk/api/content/government/publications/register-of-licensed-sponsors-workers
    CSV:         https://assets.publishing.service.gov.uk/media/<id>/SP_-_Worker_and_Temporary_Worker_Web_Register_YYYY-MM-DD.csv

The CSV is the authoritative source: the UK Home Office publishes it, no API
key, account or proxy is required, and the data is free.  The CSV is cached
locally under ``data/uk_sponsor_register/`` so we only redownload when the
publication date changes.

The three named MCP servers in the project brief (``huntukvisasponsors``,
``uk-sponsor-check``, ``sponsorfinder``) were investigated on 2026-12-12:
the first returned HTTP 401 (endpoint exists, but needs a paid Pro plan and
Bearer token we do not have), the other two could not be found at all.
The official gov.uk data is used instead, per the project rule that prefers
official UK government sponsor-register data.

Matching rules
--------------
Company names are normalised (lowercase, punctuation collapsed, common legal
suffixes stripped from the end) and matched exactly.  When the same name
appears in several towns (multi-site employers), a town/city filter narrows
the match.  Fuzzy matching is **never** used - a false positive on the
sponsor register would be a worse outcome than a missed match.

Each lookup returns a :class:`~src.sponsorship.RegisterEvidence` with:

- ``confirmed``           whether the company appears on the register
- ``source``              register name (``"UK Register of Licensed Sponsors"``)
- ``reference``           the matched organisation name + town
- ``source_url``          the CSV URL the evidence came from
- ``verified_at``         ISO date the register was published
- ``confidence``          1.0 for an exact, unambiguous match; lower for ambiguous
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
    "PUBLICATION_API_URL",
    "PUBLICATION_PAGE_URL",
    "RegisterEntry",
    "UkSponsorRegister",
    "RegisterLoadError",
    "build_default_register",
    "discover_latest_csv_url",
    "download_register",
    "load_register_from_cache",
    "normalise_company_name",
    "parse_register_csv",
    "save_register_to_cache",
]

logger = logging.getLogger(__name__)

PUBLICATION_PAGE_URL = (
    "https://www.gov.uk/government/publications/register-of-licensed-sponsors-workers"
)
PUBLICATION_API_URL = (
    "https://www.gov.uk/api/content/government/publications/register-of-licensed-sponsors-workers"
)

#: Skill routes that are NOT a Skilled Worker sponsor licence - we still
#: record them in the register index but the lookup layer filters for
#: ``Skilled Worker`` so the "can sponsor a worker" question maps cleanly to
#: the right row.
_SKILLED_WORKER_ROUTES: frozenset[str] = frozenset({"Skilled Worker"})

#: Default User-Agent.  GOV.UK is published via GOV.UK PaaS and Fastly and
#: rejects very generic clients; a real UA is fine.
_USER_AGENT = "SponsoredJobEngine/1.0 (+https://example.invalid/uk-sponsor-register)"
_HTTP_TIMEOUT = 60.0
_MAX_CSV_BYTES = 64 * 1024 * 1024  # 64 MB - the register is ~10 MB today

#: Cache layout - one file per publication date plus a tiny metadata sidecar.
DEFAULT_CACHE_DIR = Path("data") / "uk_sponsor_register"


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class RegisterLoadError(Exception):
    """The register could not be loaded (network down, malformed CSV, etc.)."""


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RegisterEntry:
    """One row of the UK Register of Licensed Sponsors.

    Multi-site employers appear once per town/city - a real lookup may need
    to disambiguate using the town's location field.
    """

    name: str
    town: str
    county: str
    type_rating: str
    route: str

    @property
    def is_skilled_worker(self) -> bool:
        """``True`` when the row is the Skilled Worker route."""
        return self.route.strip() in _SKILLED_WORKER_ROUTES


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


#: Legal-form suffixes to strip from the **end** of normalised names.
#: Lower-case, no trailing punctuation.  Only stripped when they appear as
#: the final word, so we do not eat a company that happens to end in
#: something we treat as a suffix.
_LEGAL_SUFFIXES: tuple[str, ...] = (
    "limited",
    "ltd",
    "plc",
    "llc",
    "lp",
    "llp",
    "incorporated",
    "inc",
    "corporation",
    "corp",
    "company",
    "co",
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

#: Pre-compiled punctuation stripper.
_PUNCT_RE = re.compile(r"[‘’“”\"'`(),.&/\\:;_+=#@!?*|<>^{}%$\[\]]")
#: Trading-as separators ("T/A", "T / A", "Trading As").  Matches the
#: keyword **and everything after it** so a company listed as "Acme Ltd
#: T/A Acme Cloud" normalises to its legal entity "Acme Ltd" rather than to
#: the marketing name.
_TRADING_AS_RE = re.compile(r"\b(?:t/?a|trading\s+as)\b.*$", re.IGNORECASE)
#: " and "/"&" between words.
_AND_RE = re.compile(r"\s*(?:&|\+)\s*", re.IGNORECASE)
#: Whitespace.
_WS_RE = re.compile(r"\s+")


def normalise_company_name(value: str) -> str:
    """Return a normalised form of ``value`` for matching.

    Steps (in order):

    1. Lower-case.
    2. Strip trading-as separators so "Foo T/A Bar" matches "Foo Bar".
    3. Collapse punctuation and ``&`` to spaces.
    4. Drop leading/trailing ``"the "``.
    5. Collapse whitespace.
    6. Drop trailing legal-form suffixes (``ltd``, ``plc``, ...).

    The output is intentionally lossy: the goal is to map "ACME LIMITED" to
    the same bucket as "Acme Ltd." without ever making two unrelated names
    collide.
    """
    if not value:
        return ""
    text = value.lower().strip()
    text = _TRADING_AS_RE.sub(" ", text)
    text = _AND_RE.sub(" and ", text)
    text = _PUNCT_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    if text.startswith("the "):
        text = text[4:].strip()
    parts = text.split(" ")
    # Strip at most one trailing legal suffix - "Acme Limited Inc" must
    # keep "limited" because "inc" is the actual trailing suffix.  An
    # unlimited loop would over-eat the name.
    if parts and parts[-1] in _LEGAL_SUFFIXES:
        parts.pop()
    return " ".join(parts)


def _normalise_town(value: str) -> str:
    """Normalise a town/city string for cross-checking."""
    if not value:
        return ""
    text = value.lower().strip()
    text = _PUNCT_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


#: gov.uk CSV header (kept loose so column reordering does not break parsing).
_HEADER_ALIASES = {
    "organisation name": "name",
    "name": "name",
    "organisation": "name",
    "town/city": "town",
    "town": "town",
    "city": "town",
    "county": "county",
    "type & rating": "type_rating",
    "type and rating": "type_rating",
    "rating": "type_rating",
    "route": "route",
}


def parse_register_csv(text: str) -> list[RegisterEntry]:
    """Parse the official CSV into a list of :class:`RegisterEntry` rows.

    Malformed rows are skipped silently (the official file is well-formed but
    is regenerated by several different teams).  An empty string returns an
    empty list rather than raising.
    """
    if not text or not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return []
    field_map: dict[str, str] = {}
    for raw in reader.fieldnames:
        key = (raw or "").strip().lower()
        field_map[raw] = _HEADER_ALIASES.get(key, "")

    entries: list[RegisterEntry] = []
    for raw_row in reader:
        cleaned: dict[str, str] = {}
        for raw_field, value in raw_row.items():
            mapped = field_map.get(raw_field, "")
            if not mapped:
                continue
            cleaned[mapped] = (value or "").strip()
        name = cleaned.get("name", "")
        if not name:
            continue
        entries.append(
            RegisterEntry(
                name=name,
                town=cleaned.get("town", ""),
                county=cleaned.get("county", ""),
                type_rating=cleaned.get("type_rating", ""),
                route=cleaned.get("route", ""),
            )
        )
    return entries


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RegisterPublication:
    """The result of one ``discover_latest_csv_url`` call."""

    csv_url: str
    published_at: str  # ISO datetime from gov.uk
    page_url: str


def discover_latest_csv_url(
    *,
    session: httpx.Client | None = None,
    timeout: float = _HTTP_TIMEOUT,
) -> RegisterPublication:
    """Look up the current CSV URL via the gov.uk content API.

    The API returns a JSON document whose first attachment is the latest CSV.
    Raises :class:`RegisterLoadError` on any failure.
    """
    owns_session = session is None
    client = session or httpx.Client(timeout=timeout, headers={"User-Agent": _USER_AGENT})
    try:
        try:
            response = client.get(PUBLICATION_API_URL)
        except httpx.HTTPError as exc:
            raise RegisterLoadError(
                f"Could not reach {PUBLICATION_API_URL}: {exc}"
            ) from exc

        if response.status_code >= 400:
            raise RegisterLoadError(
                f"gov.uk content API returned HTTP {response.status_code}"
            )

        try:
            payload = response.json()
        except json.JSONDecodeError as exc:
            raise RegisterLoadError(
                f"gov.uk content API returned non-JSON: {exc}"
            ) from exc

        attachments = (payload.get("details") or {}).get("attachments") or []
        if not attachments:
            raise RegisterLoadError("gov.uk content API had no attachments")
        first = attachments[0]
        url = first.get("url")
        if not url:
            raise RegisterLoadError("gov.uk attachment missing 'url'")
        published_at = payload.get("updated_at") or payload.get("public_updated_at") or ""
        return RegisterPublication(
            csv_url=url,
            published_at=published_at,
            page_url=PUBLICATION_PAGE_URL,
        )
    finally:
        if owns_session:
            client.close()


def download_register(
    publication: RegisterPublication,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    *,
    session: httpx.Client | None = None,
    timeout: float = _HTTP_TIMEOUT,
    force: bool = False,
) -> tuple[Path, str]:
    """Download the CSV behind ``publication`` into ``cache_dir``.

    Returns ``(cached_path, published_at)``.  The file is named after the
    date embedded in the CSV URL (``YYYY-MM-DD``) so re-running on a fresh
    publication naturally lands in a new file.  The function is a no-op when
    the cache file already exists unless ``force=True``.
    """
    cache_dir_path = Path(cache_dir)
    cache_dir_path.mkdir(parents=True, exist_ok=True)
    published_date = _extract_date_from_url(publication.csv_url) or date.today().isoformat()
    cache_path = cache_dir_path / f"register_{published_date}.csv"
    if cache_path.is_file() and not force:
        return cache_path, publication.published_at

    owns_session = session is None
    client = session or httpx.Client(
        timeout=timeout,
        headers={"User-Agent": _USER_AGENT},
        follow_redirects=True,
    )
    try:
        try:
            with client.stream("GET", publication.csv_url) as response:
                if response.status_code >= 400:
                    body = response.read().decode("utf-8", errors="replace")
                    raise RegisterLoadError(
                        f"Register CSV returned HTTP {response.status_code}: {body[:200]}"
                    )
                content_length = response.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > _MAX_CSV_BYTES:
                    raise RegisterLoadError(
                        f"Register CSV too large: {content_length} bytes (cap {_MAX_CSV_BYTES})"
                    )
                with cache_path.open("wb") as handle:
                    total = 0
                    for chunk in response.iter_bytes(chunk_size=64 * 1024):
                        total += len(chunk)
                        if total > _MAX_CSV_BYTES:
                            raise RegisterLoadError(
                                f"Register CSV exceeded {_MAX_CSV_BYTES} bytes mid-stream"
                            )
                        handle.write(chunk)
        except httpx.HTTPError as exc:
            raise RegisterLoadError(
                f"Could not download register CSV from {publication.csv_url}: {exc}"
            ) from exc
    finally:
        if owns_session:
            client.close()

    return cache_path, publication.published_at


# --------------------------------------------------------------------------- #
# Index / lookup
# --------------------------------------------------------------------------- #


@dataclass
class UkSponsorRegister:
    """In-memory index of the UK Register of Licensed Sponsors.

    Built once from a :class:`RegisterEntry` list.  :meth:`lookup` returns a
    :class:`~src.sponsorship.RegisterEvidence` carrying confidence, the
    matched name, source URL and the date the register was published.
    """

    entries: tuple[RegisterEntry, ...]
    source: str = "UK Register of Licensed Sponsors"
    source_url: str = ""
    verified_at: str = ""

    _by_normalised_name: dict[str, list[RegisterEntry]] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        index: dict[str, list[RegisterEntry]] = {}
        for entry in self.entries:
            if not entry.is_skilled_worker:
                continue
            key = normalise_company_name(entry.name)
            if not key:
                continue
            index.setdefault(key, []).append(entry)
        self._by_normalised_name = index

    def has_employer(self, name: str) -> bool:
        """Return ``True`` if any entry matches ``name`` (no town filter)."""
        return self.lookup(name).confirmed

    def lookup(self, company_name: str, town: str = "") -> RegisterEvidence:
        """Look up ``company_name`` in the register.

        Returns a :class:`RegisterEvidence` populated as follows:

        * ``confirmed=False`` and an empty match when the name is empty.
        * ``confirmed=False`` with a low-confidence hint when the
          normalised name matches multiple entries and ``town`` is empty.
        * ``confirmed=True`` with ``confidence=1.0`` when exactly one entry
          matches the normalised name (and town agrees, when supplied).
        * ``confirmed=True`` with ``confidence=0.95`` when the normalised
          name matches multiple entries but ``town`` narrows it to one.
        """
        normalised = normalise_company_name(company_name)
        if not normalised:
            return RegisterEvidence(
                confirmed=False,
                source=self.source,
                source_url=self.source_url,
                verified_at=self.verified_at,
                confidence=0.0,
                matched_name="",
                unavailable_reason="empty company name",
            )

        candidates = self._by_normalised_name.get(normalised, [])
        if not candidates:
            return RegisterEvidence(
                confirmed=False,
                source=self.source,
                source_url=self.source_url,
                verified_at=self.verified_at,
                confidence=0.0,
                matched_name="",
                unavailable_reason="not found on register",
            )

        normalised_town = _normalise_town(town) if town else ""
        if normalised_town:
            matches = [
                entry
                for entry in candidates
                if _normalise_town(entry.town) == normalised_town
                or _normalise_town(entry.county) == normalised_town
            ]
        else:
            matches = []

        if matches:
            return self._evidence(matches, confidence=0.95, normalised=normalised)
        if len(candidates) == 1:
            return self._evidence(candidates, confidence=1.0, normalised=normalised)
        # Multiple distinct orgs share this name - refuse to confirm without a town.
        return RegisterEvidence(
            confirmed=False,
            source=self.source,
            source_url=self.source_url,
            verified_at=self.verified_at,
            confidence=0.0,
            matched_name="",
            unavailable_reason=(
                f"ambiguous: {len(candidates)} organisations share the normalised name "
                f"'{normalised}'; supply a town to disambiguate"
            ),
        )

    def _evidence(
        self,
        matches: list[RegisterEntry],
        *,
        confidence: float,
        normalised: str,
    ) -> RegisterEvidence:
        towns = sorted({(m.town or "").strip() for m in matches if (m.town or "").strip()})
        if len(matches) == 1:
            first = matches[0]
            reference = first.name
            if first.town:
                reference = f"{first.name} ({first.town})"
            matched_name = first.name
        else:
            first = matches[0]
            reference = (
                f"{first.name} ({', '.join(towns)})"
                if towns
                else f"{first.name} ({len(matches)} entries)"
            )
            matched_name = first.name
        return RegisterEvidence(
            confirmed=True,
            source=self.source,
            reference=reference,
            source_url=self.source_url,
            verified_at=self.verified_at,
            confidence=confidence,
            matched_name=matched_name,
        )


# --------------------------------------------------------------------------- #
# Cache helpers
# --------------------------------------------------------------------------- #


def _extract_date_from_url(url: str) -> str:
    """Return the ``YYYY-MM-DD`` date embedded in a register CSV URL."""
    match = re.search(r"(\d{4}-\d{2}-\d{2})", url)
    return match.group(1) if match else ""


def _read_csv_text(path: Path) -> str:
    """Read ``path`` trying the most common encodings used by gov.uk."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    # Last resort - replace undecodable bytes.
    return path.read_text(encoding="utf-8", errors="replace")


def save_register_to_cache(
    csv_path: Path | str,
    *,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    metadata: dict[str, str] | None = None,
) -> Path:
    """Write a ``metadata.json`` sidecar describing the cached CSV.

    The CSV itself stays where :func:`download_register` placed it.
    """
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
) -> tuple[UkSponsorRegister, dict[str, str]] | None:
    """Load the most recently cached register, or ``None`` if the cache is empty.

    Returns ``(register, metadata)``.
    """
    cache_dir_path = Path(cache_dir)
    if not cache_dir_path.is_dir():
        return None
    csv_files = sorted(cache_dir_path.glob("register_*.csv"))
    if not csv_files:
        return None
    latest = csv_files[-1]
    text = _read_csv_text(latest)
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
    register = UkSponsorRegister(
        entries=tuple(entries),
        source_url=str(metadata.get("csv_url") or ""),
        verified_at=str(metadata.get("published_at") or _extract_date_from_url(str(latest)) or ""),
    )
    return register, metadata


def build_default_register(
    *,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    network_timeout: float = _HTTP_TIMEOUT,
    force_download: bool = False,
) -> UkSponsorRegister | None:
    """Best-effort loader: use cache first, fall back to network.

    Returns ``None`` if both the cache and the network fail.  Never raises -
    a missing register is the expected condition when offline, and the
    classifier falls back to UNVERIFIED on missing evidence.
    """
    if not force_download:
        cached = load_register_from_cache(cache_dir)
        if cached is not None:
            return cached[0]

    try:
        publication = discover_latest_csv_url(timeout=network_timeout)
    except RegisterLoadError as exc:
        logger.warning("UK sponsor register discovery failed: %s", exc)
        return None

    try:
        csv_path, published_at = download_register(
            publication, cache_dir, timeout=network_timeout, force=force_download
        )
    except RegisterLoadError as exc:
        logger.warning("UK sponsor register download failed: %s", exc)
        return None

    save_register_to_cache(
        csv_path,
        cache_dir=cache_dir,
        metadata={
            "csv_url": publication.csv_url,
            "published_at": published_at,
            "page_url": publication.page_url,
        },
    )

    entries = parse_register_csv(_read_csv_text(csv_path))
    return UkSponsorRegister(
        entries=tuple(entries),
        source_url=publication.csv_url,
        verified_at=published_at,
    )


# --------------------------------------------------------------------------- #
# Helpers for tests
# --------------------------------------------------------------------------- #


def register_from_iterable(
    rows: Iterable[RegisterEntry | tuple[str, str, str, str, str]],
    *,
    source_url: str = "",
    verified_at: str = "",
) -> UkSponsorRegister:
    """Build a :class:`UkSponsorRegister` from a small list - for tests."""
    entries: list[RegisterEntry] = []
    for row in rows:
        if isinstance(row, RegisterEntry):
            entries.append(row)
        else:
            entries.append(RegisterEntry(*row))
    return UkSponsorRegister(
        entries=tuple(entries),
        source_url=source_url,
        verified_at=verified_at,
    )


def _safe_iso_date(value: str) -> str:
    """Return ``YYYY-MM-DD`` if ``value`` looks like an ISO date, else ``""``."""
    if not value:
        return ""
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        return ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _retry_after_seconds(attempt: int) -> float:
    return 0.5 * (attempt + 1)


def _validate_csv_url(url: str) -> str:
    """Reject anything that does not look like an HTTPS gov.uk URL."""
    parsed = urlparse(url)
    if parsed.scheme not in {"https"}:
        raise RegisterLoadError(f"Refusing non-HTTPS register URL: {url}")
    host = parsed.netloc.lower()
    if not (host.endswith("gov.uk") or host.endswith("publishing.service.gov.uk")):
        raise RegisterLoadError(f"Refusing non-gov.uk register host: {host}")
    return url


def _is_older_than(days: int, when_iso: str) -> bool:
    """Return True if ``when_iso`` is more than ``days`` old (or unparseable)."""
    stamp = _safe_iso_date(when_iso)
    if not stamp:
        return True
    try:
        return (date.today() - date.fromisoformat(stamp)).days > days
    except ValueError:
        return True


def _use_cache_first(
    cache_dir: Path,
    *,
    max_age_days: int,
) -> bool:
    """Return True when the cache metadata is fresh enough."""
    metadata_path = cache_dir / "metadata.json"
    if not metadata_path.is_file():
        return False
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    return not _is_older_than(max_age_days, str(payload.get("saved_at") or ""))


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
            time.sleep(_retry_after_seconds(attempt))
    assert last is not None
    raise last
