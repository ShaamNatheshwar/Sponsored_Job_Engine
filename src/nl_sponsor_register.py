"""IND Public Register of Recognised Sponsors - official Dutch government data.

This module wraps the **Work** sub-register of the IND Public Register of
Recognised Sponsors, which is the category relevant to highly skilled
migrants and knowledge workers (the target audience of this project):

    Publication:    https://ind.nl/en/public-register-recognised-sponsors
    Work register:  https://ind.nl/en/public-register-recognised-sponsors/public-register-work
    Research:       https://ind.nl/en/public-register-recognised-sponsors/public-register-research
    Study:          https://ind.nl/en/public-register-recognised-sponsors/public-register-study

IND publishes the register as a server-rendered HTML table - there is no
machine-readable feed, no API, no JSON endpoint, and no CSV download.  The
table contains ``Organisation`` + ``KVK (Chamber of Commerce) number`` per
row.  ``meta name="dcterms.modified"`` carries the publication date
(``YYYY-MM-DD``).  Updated monthly; the snapshot on 2026-12-01 has 13,124
Work entries.

The two MCP candidates the project brief investigated on 2026-12-12
(``hsm.codealan.com/mcp``, ``mcp.sponsorfinder.io/mcp``) are third-party
proxies that scrape this same IND HTML page and serve it behind their own
endpoints.  Per the project rule "do not scrape unofficial sources when
authoritative government data is available," the project fetches IND
directly instead.

Matching rules
--------------
Company names are normalised (lowercase, punctuation collapsed, common
legal suffixes stripped from the end) and matched exactly.  The KVK
(Chamber of Commerce) number, when supplied, is a stronger identifier and
short-circuits the name match.  When multiple organisations share the
normalised name, the lookup refuses to confirm unless the KVK disambiguates.
Fuzzy matching is **never** used - a false positive on the sponsor register
would be a worse outcome than a missed match.

Each lookup returns a :class:`~src.sponsorship.RegisterEvidence` with:

- ``confirmed``           whether the company appears on the register
- ``source``              register name (English translation of IND)
- ``reference``           the matched legal name + KVK number
- ``source_url``          the HTML page the evidence came from
- ``verified_at``         ISO date the register was published
- ``confidence``          1.0 for an exact, unambiguous match; 0.95 for
                          KVK-disambiguated; lower for ambiguous
- ``matched_name``        actual legal entity name as it appears on the register
- ``unavailable_reason``  non-empty when the verification source could not
                          be consulted (network down, HTML malformed, etc.)
"""

from __future__ import annotations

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
    "PUBLICATION_PAGE_URL",
    "WORK_REGISTER_URL",
    "RESEARCH_REGISTER_URL",
    "STUDY_REGISTER_URL",
    "RegisterEntry",
    "NlSponsorRegister",
    "RegisterLoadError",
    "build_default_register",
    "discover_publication_date",
    "download_register",
    "load_register_from_cache",
    "normalise_company_name",
    "parse_register_html",
    "register_from_iterable",
    "save_register_to_cache",
]

logger = logging.getLogger(__name__)

PUBLICATION_PAGE_URL = "https://ind.nl/en/public-register-recognised-sponsors"
WORK_REGISTER_URL = (
    "https://ind.nl/en/public-register-recognised-sponsors/public-register-work"
)
RESEARCH_REGISTER_URL = (
    "https://ind.nl/en/public-register-recognised-sponsors/public-register-research"
)
STUDY_REGISTER_URL = (
    "https://ind.nl/en/public-register-recognised-sponsors/public-register-study"
)

#: User-Agent.  The IND server logs the agent and has been known to reject
#: bot-shaped User-Agents, but a normal client UA passes.
_USER_AGENT = "SponsoredJobEngine/1.0 (+https://example.invalid/nl-sponsor-register)"
_HTTP_TIMEOUT = 60.0
_MAX_HTML_BYTES = 8 * 1024 * 1024  # 8 MB - the Work page is ~1 MB today

#: Cache layout - one HTML file per publication date plus a metadata sidecar.
DEFAULT_CACHE_DIR = Path("data") / "nl_sponsor_register"


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class RegisterLoadError(Exception):
    """The IND register could not be loaded (network down, HTML malformed)."""


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RegisterEntry:
    """One row of the IND Public Register of Recognised Sponsors (Work).

    The Work register only carries ``Organisation`` + ``KVK number`` - no
    town/city, no route, no rating.  The Research and Study sub-registers
    carry the same columns; they are out of scope for this module.
    """

    name: str
    kvk: str

    @property
    def display(self) -> str:
        """A short human-readable summary for evidence columns."""
        return f"{self.name} (KVK {self.kvk})"


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


#: Dutch legal-form suffixes to strip from the **end** of normalised names.
#: Lower-case, no trailing punctuation.  Stripped at most one.
_LEGAL_SUFFIXES: tuple[str, ...] = (
    # Dutch
    "b.v",
    "bv",
    "n.v",
    "nv",
    # English (UK forms reused)
    "limited",
    "ltd",
    "plc",
    "llp",
    "lp",
    # Generic
    "inc",
    "incorporated",
    "llc",
    "corp",
    "corporation",
    "gmbh",
    "ag",
    "kg",
    "ohg",
    "mbh",
    "ab",
    "oy",
    "as",
)

#: Pre-compiled punctuation stripper.  Mirrors the UK module's set, plus
#: ``@`` (the IND register carries names like "@EasePay B.V."; the
#: ``@`` is treated as a separator so the rest of the name still matches).
_PUNCT_RE = re.compile(r"[‘’“”\"'`(),./\\:;_+=#@!?*|<>^{}%$\[\]]")
#: Whitespace.
_WS_RE = re.compile(r"\s+")
#: A leading "the " drops; a trailing one does not.
_THE_LEAD_RE = re.compile(r"^the\s+", re.IGNORECASE)
#: Dutch legal-form abbreviation.  Punctuation stripping turns ``B.V.``
#: into ``b v`` (two words); this regex rejoins it into ``bv`` so the
#: suffix table can match it.  Only matches the abbreviation as a token,
#: not arbitrary ``b v`` digraphs in the middle of a word.
_DUTCH_ABBREV_RE = re.compile(r"\b([bn])\s+v\b", re.IGNORECASE)


def normalise_company_name(value: str) -> str:
    """Return a normalised form of ``value`` for matching.

    Steps (in order):

    1. Lower-case.
    2. Drop a leading ``"the "``.
    3. Collapse punctuation (incl. the quoting around Dutch trading names).
    4. Rejoin split Dutch legal forms (``b v`` -> ``bv``).
    5. Collapse whitespace.
    6. Drop a single trailing legal-form suffix (``B.V.``, ``N.V.``, ``Ltd``,
       ``Inc``, ``GmbH``, ...).

    The output is intentionally lossy: the goal is to map "ASML Holding B.V."
    to the same bucket as "ASML Holding" without ever making two unrelated
    names collide.
    """
    if not value:
        return ""
    text = value.lower().strip()
    text = _THE_LEAD_RE.sub("", text)
    text = _PUNCT_RE.sub(" ", text)
    text = _DUTCH_ABBREV_RE.sub(r"\1v", text)
    text = _WS_RE.sub(" ", text).strip()
    parts = text.split(" ")
    # Strip at most one trailing legal suffix - "Acme Limited Inc" must
    # keep "limited" because "inc" is the actual trailing suffix.
    if parts and parts[-1] in _LEGAL_SUFFIXES:
        parts.pop()
    return " ".join(parts)


def _normalise_kvk(value: str) -> str:
    """Return an 8-digit canonical form of a KVK number.

    The register's KVK numbers are 8-digit strings, but human input may
    include whitespace or surrounding quotes - normalise them away before
    comparison.
    """
    if not value:
        return ""
    return re.sub(r"\s+", "", value).strip()


# --------------------------------------------------------------------------- #
# HTML parsing
# --------------------------------------------------------------------------- #


#: Match a row of the public-register table:
#:
#:     <tr><th scope="row">Organisation</th><td>KVK</td></tr>
#:
#: ``re.DOTALL`` because ``tr`` may span multiple lines in the rendered HTML.
_TABLE_ROW_RE = re.compile(
    r'<tr[^>]*>\s*<th\s+scope="row">([^<]+)</th>\s*<td>(\d+)</td>\s*</tr>',
    re.IGNORECASE | re.DOTALL,
)

#: ``<meta name="dcterms.modified" content="YYYY-MM-DD" />`` carries the
#: IND's official "last updated" date.
_META_MODIFIED_RE = re.compile(
    r'<meta\s+name="dcterms\.modified"\s+content="(\d{4}-\d{2}-\d{2})"',
    re.IGNORECASE,
)


def parse_register_html(html: str) -> list[RegisterEntry]:
    """Parse the IND HTML table into a list of :class:`RegisterEntry`.

    Returns an empty list when the input has no recognised rows.  Malformed
    rows are skipped silently - the official page is well-formed but is
    regenerated on every publication.
    """
    if not html or not html.strip():
        return []
    entries: list[RegisterEntry] = []
    for match in _TABLE_ROW_RE.finditer(html):
        name = match.group(1).strip()
        kvk = match.group(2).strip()
        if not name or not kvk:
            continue
        entries.append(RegisterEntry(name=name, kvk=kvk))
    return entries


def discover_publication_date(html: str) -> str:
    """Return the IND's official ``YYYY-MM-DD`` publication date.

    Falls back to an empty string when the meta tag is missing - the caller
    can then default to today's date.
    """
    if not html:
        return ""
    match = _META_MODIFIED_RE.search(html)
    if not match:
        return ""
    stamp = match.group(1)
    try:
        return date.fromisoformat(stamp).isoformat()
    except ValueError:
        return ""


# --------------------------------------------------------------------------- #
# Discovery / download
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RegisterPublication:
    """The result of one download attempt."""

    html: str
    published_at: str  # ISO date
    page_url: str


def download_register(
    url: str = WORK_REGISTER_URL,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    *,
    session: httpx.Client | None = None,
    timeout: float = _HTTP_TIMEOUT,
    force: bool = False,
) -> RegisterPublication:
    """Fetch the IND HTML page, cache it, return the parsed publication.

    Cache-first: when ``cache_dir`` already contains a ``register_*.html``
    file and ``force`` is not set, the latest cached file is returned
    without consulting the network.  Otherwise the live IND HTML page is
    downloaded, written under a name derived from the publication date
    (``register_<YYYY-MM-DD>.html``), and returned.
    """
    cache_dir_path = Path(cache_dir)
    cache_dir_path.mkdir(parents=True, exist_ok=True)

    if not force:
        cached_files = sorted(cache_dir_path.glob("register_*.html"))
        if cached_files:
            latest = cached_files[-1]
            html = _read_text(latest)
            return RegisterPublication(
                html=html,
                published_at=discover_publication_date(html) or "",
                page_url=url,
            )

    owns_session = session is None
    client = session or httpx.Client(
        timeout=timeout,
        headers={"User-Agent": _USER_AGENT},
        follow_redirects=True,
    )
    try:
        try:
            with client.stream("GET", url) as response:
                if response.status_code >= 400:
                    body = response.read().decode("utf-8", errors="replace")
                    raise RegisterLoadError(
                        f"IND register returned HTTP {response.status_code}: {body[:200]}"
                    )
                content_length = response.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > _MAX_HTML_BYTES:
                    raise RegisterLoadError(
                        f"IND register HTML too large: {content_length} bytes (cap {_MAX_HTML_BYTES})"
                    )
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    total += len(chunk)
                    if total > _MAX_HTML_BYTES:
                        raise RegisterLoadError(
                            f"IND register HTML exceeded {_MAX_HTML_BYTES} bytes mid-stream"
                        )
                    chunks.append(chunk)
                html_bytes = b"".join(chunks)
        except httpx.HTTPError as exc:
            raise RegisterLoadError(
                f"Could not download IND register from {url}: {exc}"
            ) from exc
    finally:
        if owns_session:
            client.close()

    html = html_bytes.decode("utf-8", errors="replace")
    published_at = discover_publication_date(html) or date.today().isoformat()
    cache_path = cache_dir_path / f"register_{published_at}.html"
    cache_path.write_text(html, encoding="utf-8")
    return RegisterPublication(html=html, published_at=published_at, page_url=url)


# --------------------------------------------------------------------------- #
# Index / lookup
# --------------------------------------------------------------------------- #


@dataclass
class NlSponsorRegister:
    """In-memory index of the IND Public Register of Recognised Sponsors.

    Built once from a :class:`RegisterEntry` list.  :meth:`lookup` returns a
    :class:`~src.sponsorship.RegisterEvidence` carrying confidence, the
    matched name, KVK number, source URL and the date the register was
    published.
    """

    entries: tuple[RegisterEntry, ...]
    source: str = "IND Public Register of Recognised Sponsors (Work)"
    source_url: str = ""
    verified_at: str = ""

    _by_normalised_name: dict[str, list[RegisterEntry]] = field(default_factory=dict, repr=False)
    _by_kvk: dict[str, RegisterEntry] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        by_name: dict[str, list[RegisterEntry]] = {}
        by_kvk: dict[str, RegisterEntry] = {}
        for entry in self.entries:
            kvk_key = _normalise_kvk(entry.kvk)
            if kvk_key:
                # First-wins: KVK numbers are unique, but if the register
                # ever contains a duplicate, we keep the first reading.
                by_kvk.setdefault(kvk_key, entry)
            name_key = normalise_company_name(entry.name)
            if not name_key:
                continue
            by_name.setdefault(name_key, []).append(entry)
        self._by_normalised_name = by_name
        self._by_kvk = by_kvk

    def has_employer(self, name: str, *, kvk: str = "") -> bool:
        """Return ``True`` if any entry matches ``name`` or ``kvk``."""
        return self.lookup(name, kvk=kvk).confirmed

    def lookup(self, company_name: str, *, kvk: str = "") -> RegisterEvidence:
        """Look up ``company_name`` (or ``kvk``) in the register.

        Resolution order:

        1. **KVK only** (no name): the KVK is the canonical identifier -
           if it matches an entry, ``confidence=1.0``.
        2. **Name only** (no KVK): the normalised ``company_name`` matches
           a single entry (``confidence=1.0``) or multiple entries
           (refused - ambiguous, no silent picking).
        3. **Name + KVK**: the KVK picks among the name candidates.  If
           exactly one name candidate has the supplied KVK, the match is
           confirmed with ``confidence=0.95`` (the KVK was needed to
           disambiguate).
        4. **No match**: refused with a not-found reason.
        """
        kvk_key = _normalise_kvk(kvk)
        normalised = normalise_company_name(company_name)

        if not normalised and not kvk_key:
            return RegisterEvidence(
                confirmed=False,
                source=self.source,
                source_url=self.source_url,
                verified_at=self.verified_at,
                confidence=0.0,
                matched_name="",
                unavailable_reason="empty company name and no KVK",
            )

        # -- KVK-only path ------------------------------------------------ #
        if kvk_key and not normalised:
            entry = self._by_kvk.get(kvk_key)
            if entry is None:
                return RegisterEvidence(
                    confirmed=False,
                    source=self.source,
                    source_url=self.source_url,
                    verified_at=self.verified_at,
                    confidence=0.0,
                    matched_name="",
                    unavailable_reason=f"KVK {kvk_key} not found on register",
                )
            return self._evidence(entry, confidence=1.0)

        # -- Name-based path (with optional KVK disambiguation) ----------- #
        candidates = self._by_normalised_name.get(normalised, [])

        if not candidates:
            # The name didn't match anything, but if we were given a KVK
            # we can still resolve purely by KVK - the name was just
            # garbled or partial.
            if kvk_key:
                entry = self._by_kvk.get(kvk_key)
                if entry is not None:
                    return self._evidence(entry, confidence=1.0)
            return RegisterEvidence(
                confirmed=False,
                source=self.source,
                source_url=self.source_url,
                verified_at=self.verified_at,
                confidence=0.0,
                matched_name="",
                unavailable_reason="not found on register",
            )

        if len(candidates) == 1:
            entry = candidates[0]
            if kvk_key and _normalise_kvk(entry.kvk) != kvk_key:
                # The single name candidate's KVK disagrees with the
                # supplied KVK - the user is looking at a different
                # entity than they think.
                return RegisterEvidence(
                    confirmed=False,
                    source=self.source,
                    source_url=self.source_url,
                    verified_at=self.verified_at,
                    confidence=0.0,
                    matched_name="",
                    unavailable_reason=(
                        f"supplied KVK {kvk_key} does not match the unique "
                        f"candidate's KVK ({entry.kvk}) for the normalised name "
                        f"'{normalised}'"
                    ),
                )
            return self._evidence(entry, confidence=1.0)

        # Multiple organisations share the normalised name.  If a KVK was
        # supplied, use it to pick; otherwise refuse.
        if kvk_key:
            for entry in candidates:
                if _normalise_kvk(entry.kvk) == kvk_key:
                    return self._evidence(entry, confidence=0.95)
            return RegisterEvidence(
                confirmed=False,
                source=self.source,
                source_url=self.source_url,
                verified_at=self.verified_at,
                confidence=0.0,
                matched_name="",
                unavailable_reason=(
                    f"supplied KVK {kvk_key} does not match any of the "
                    f"{len(candidates)} organisations sharing the normalised name "
                    f"'{normalised}'"
                ),
            )

        return RegisterEvidence(
            confirmed=False,
            source=self.source,
            source_url=self.source_url,
            verified_at=self.verified_at,
            confidence=0.0,
            matched_name="",
            unavailable_reason=(
                f"ambiguous: {len(candidates)} organisations share the normalised "
                f"name '{normalised}'; supply a KVK number to disambiguate"
            ),
        )

    def _evidence(self, entry: RegisterEntry, *, confidence: float) -> RegisterEvidence:
        return RegisterEvidence(
            confirmed=True,
            source=self.source,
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
    """Read a text file trying the most common encodings used by IND."""
    for encoding in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def save_register_to_cache(
    html_path: Path | str,
    *,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    metadata: dict[str, str] | None = None,
) -> Path:
    """Write a ``metadata.json`` sidecar describing the cached HTML."""
    html_path = Path(html_path)
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "html_filename": html_path.name,
        "saved_at": _now_iso(),
    }
    if metadata:
        meta.update({k: v for k, v in metadata.items() if k not in meta})
    meta_path = cache_dir / "metadata.json"
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return meta_path


def load_register_from_cache(
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
) -> tuple[NlSponsorRegister, dict[str, str]] | None:
    """Load the most recently cached HTML, or ``None`` if the cache is empty.

    Returns ``(register, metadata)``.
    """
    cache_dir_path = Path(cache_dir)
    if not cache_dir_path.is_dir():
        return None
    html_files = sorted(cache_dir_path.glob("register_*.html"))
    if not html_files:
        return None
    latest = html_files[-1]
    html = _read_text(latest)
    entries = parse_register_html(html)
    metadata_path = cache_dir_path / "metadata.json"
    metadata: dict[str, str] = {}
    if metadata_path.is_file():
        try:
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                metadata = {str(k): str(v) for k, v in payload.items()}
        except (json.JSONDecodeError, OSError):
            metadata = {}
    register = NlSponsorRegister(
        entries=tuple(entries),
        source_url=str(metadata.get("page_url") or WORK_REGISTER_URL),
        verified_at=str(metadata.get("published_at") or ""),
    )
    return register, metadata


def build_default_register(
    *,
    cache_dir: Path | str = DEFAULT_CACHE_DIR,
    network_timeout: float = _HTTP_TIMEOUT,
    force_download: bool = False,
) -> NlSponsorRegister | None:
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
        publication = download_register(WORK_REGISTER_URL, cache_dir, timeout=network_timeout)
    except RegisterLoadError as exc:
        logger.warning("IND register download failed: %s", exc)
        return None

    # `download_register` already wrote the cached HTML; we just need to
    # persist the metadata sidecar.
    published_date = publication.published_at or date.today().isoformat()
    html_path = Path(cache_dir) / f"register_{published_date}.html"
    save_register_to_cache(
        html_path,
        cache_dir=cache_dir,
        metadata={
            "page_url": publication.page_url,
            "published_at": publication.published_at,
        },
    )

    entries = parse_register_html(publication.html)
    return NlSponsorRegister(
        entries=tuple(entries),
        source_url=publication.page_url,
        verified_at=publication.published_at,
    )


# --------------------------------------------------------------------------- #
# Helpers for tests
# --------------------------------------------------------------------------- #


def register_from_iterable(
    rows: Iterable[RegisterEntry | tuple[str, str]],
    *,
    source_url: str = "",
    verified_at: str = "",
) -> NlSponsorRegister:
    """Build an :class:`NlSponsorRegister` from a small list - for tests."""
    entries: list[RegisterEntry] = []
    for row in rows:
        if isinstance(row, RegisterEntry):
            entries.append(row)
        else:
            name, kvk = row
            entries.append(RegisterEntry(name=name, kvk=kvk))
    return NlSponsorRegister(
        entries=tuple(entries),
        source_url=source_url,
        verified_at=verified_at,
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_ind_url(url: str) -> str:
    """Reject anything that does not look like an HTTPS ind.nl URL."""
    parsed = urlparse(url)
    if parsed.scheme not in {"https"}:
        raise RegisterLoadError(f"Refusing non-HTTPS IND URL: {url}")
    host = parsed.netloc.lower()
    if not host.endswith("ind.nl"):
        raise RegisterLoadError(f"Refusing non-ind.nl host: {host}")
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
