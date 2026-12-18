"""Sponsorship evidence classification.

Every job found by the search is classified into one of three states:

``VERIFIED``      the posting itself promises visa sponsorship or relocation
                  support, **or** the employer was independently confirmed as
                  eligible on an official sponsor register.
``UNVERIFIED``    nothing in the posting proves sponsorship.
``NOT ELIGIBLE``  the posting refuses sponsorship or requires an existing,
                  unrestricted work authorisation.

The two kinds of ``VERIFIED`` evidence are deliberately **different**
evidence types, because they are not equally strong:

* ``vacancy_sponsorship`` - the employer says, for this posting, that it will
  sponsor you.  This is what you can act on.
* ``register_eligibility`` - the employer appears on an official sponsor
  register.  That makes sponsorship *possible*, it does not mean this
  vacancy is sponsored.  It is always labelled separately.

Nothing in this module invents evidence: a classification is only ever
``VERIFIED`` when a matching phrase exists in the text that was retrieved
from the job description.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Sequence

from .textutils import sentence_containing

__all__ = [
    "EvidenceType",
    "RegisterEvidence",
    "SponsorshipFinding",
    "SponsorshipStatus",
    "classify_sponsorship",
    "sponsorship_label",
]


class SponsorshipStatus(str, Enum):
    """The three states a job can be in.

    The four-state vocabulary requested by the project
    (``VACANCY_SPONSORSHIP_CONFIRMED``, ``REGISTER_ELIGIBLE``, ``UNVERIFIED``,
    ``NOT_ELIGIBLE``) is exposed via :func:`sponsorship_label`.  The two
    ``VERIFIED`` flavours are not separate enum values because they are
    sub-classifications backed by the same :class:`EvidenceType`.
    """

    VERIFIED = "VERIFIED"
    UNVERIFIED = "UNVERIFIED"
    NOT_ELIGIBLE = "NOT ELIGIBLE"

    @property
    def rank(self) -> int:
        """Lower sorts first (best first)."""
        return {"VERIFIED": 0, "UNVERIFIED": 1, "NOT ELIGIBLE": 2}[self.value]


class EvidenceType(str, Enum):
    """What kind of proof backs a ``VERIFIED`` classification.

    ``VACANCY_SPONSORSHIP`` is the strongest evidence: the posting itself
    promises sponsorship.  ``REGISTER_ELIGIBILITY`` only proves that the
    employer *may* sponsor (UK Sponsor Licence, IND Public Register) - it
    does not mean the vacancy is sponsored.  ``HISTORICAL_SPONSOR`` is the
    equivalent for US records: official USCIS H-1B / DOL LCA history shows
    the employer has sponsored in the past, which is **not** a promise that
    this specific vacancy is sponsored.
    """

    NONE = "none"
    VACANCY_SPONSORSHIP = "vacancy_sponsorship"
    REGISTER_ELIGIBILITY = "register_eligibility"
    HISTORICAL_SPONSOR = "historical_sponsor"


@dataclass(frozen=True)
class RegisterEvidence:
    """Independent confirmation that an employer is on a sponsor register.

    New fields are appended with defaults so existing callers keep working -
    the dataclass is positional-first (``confirmed`` is still required), then
    keyword-only additions fill themselves in.
    """

    confirmed: bool
    #: e.g. "UK Register of Licensed Sponsors" - must name the actual register.
    source: str = ""
    #: The register entry (company name / licence number) that was checked.
    reference: str = ""
    #: Direct URL to the register evidence (CSV row or company page).
    source_url: str = ""
    #: ISO date the register was published (``YYYY-MM-DD``).
    verified_at: str = ""
    #: Match confidence in [0.0, 1.0].  Below 1.0 means the match is
    #: ambiguous (e.g. multiple orgs share the normalised name and no town
    #: filter was given).
    confidence: float = 0.0
    #: The actual organisation name as it appears on the register, after
    #: matching.  Empty when the lookup failed.
    matched_name: str = ""
    #: When non-empty: the verification source could not be consulted (for
    #: example network down).  ``confirmed`` stays False in that case so the
    #: classification falls back to UNVERIFIED / NOT_ELIGIBLE as appropriate.
    unavailable_reason: str = ""

    def label(self) -> str:
        if not self.confirmed:
            return ""
        parts = [f"sponsor register: {self.source or 'unnamed register'}"]
        if self.reference:
            parts.append(self.reference)
        return " - ".join(parts)


@dataclass(frozen=True)
class SponsorshipFinding:
    """The result of analysing one job description."""

    status: SponsorshipStatus
    evidence_type: EvidenceType
    #: The exact phrase / quote that triggered the classification.
    evidence: str = ""
    #: A short human readable explanation.
    detail: str = ""

    @property
    def is_verified(self) -> bool:
        return self.status is SponsorshipStatus.VERIFIED


# --------------------------------------------------------------------------- #
# Phrase tables
# --------------------------------------------------------------------------- #

#: Unambiguous refusals: the employer will not sponsor anybody.
_REFUSAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("no sponsorship", re.compile(r"\bno\s+(?:visa\s+)?sponsorship\b", re.IGNORECASE)),
    ("not able to sponsor", re.compile(r"\bnot\s+able\s+to\s+sponsor\b", re.IGNORECASE)),
    ("unable to sponsor", re.compile(r"\bunable\s+to\s+sponsor\b", re.IGNORECASE)),
    ("cannot sponsor", re.compile(r"\bcannot\s+(?:be\s+)?sponsor\b", re.IGNORECASE)),
    ("does not sponsor", re.compile(r"\bdoes\s+not\s+(?:offer\s+)?sponsor\b", re.IGNORECASE)),
    ("do not sponsor", re.compile(r"\bdo\s+not\s+(?:offer\s+)?sponsor\b", re.IGNORECASE)),
    ("sponsorship not available", re.compile(r"\bsponsorship\s+(?:is\s+)?not\s+available\b", re.IGNORECASE)),
    ("not provide sponsorship", re.compile(r"\b(?:does\s+not|do\s+not)\s+provide\s+(?:visa\s+)?sponsorship\b", re.IGNORECASE)),
    ("not offer sponsorship", re.compile(r"\b(?:does\s+not|do\s+not)\s+offer\s+(?:visa\s+)?sponsorship\b", re.IGNORECASE)),
    ("not eligible for sponsorship", re.compile(r"\bnot\s+eligible\s+for\s+sponsorship\b", re.IGNORECASE)),
    ("no visa sponsorship offered", re.compile(r"\bno\s+visa\s+sponsorship\s+(?:is\s+)?(?:offered|provided|available)\b", re.IGNORECASE)),
)

#: The employer requires an existing, unrestricted work authorisation.
_AUTHORIZATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "requires existing work authorization",
        re.compile(
            r"\b(?:must|need\s+to|should)\s+(?:already\s+)?(?:have|possess|hold)\s+"
            r"(?:a\s+|the\s+)?(?:valid\s+)?(?:existing\s+|current\s+|unrestricted\s+)?"
            r"(?:work\s+authori[sz]ation|right\s+to\s+work|work\s+permit)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "requires existing work authorization",
        re.compile(
            r"\b(?:existing|current|valid|unrestricted)\s+work\s+authori[sz]ation\s+"
            r"(?:is\s+)?(?:required|is\s+needed|must)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "requires existing work authorization",
        re.compile(
            r"\bmust\s+be\s+(?:legally\s+)?authori[sz]ed\s+to\s+work\b",
            re.IGNORECASE,
        ),
    ),
    (
        "requires existing work authorization",
        re.compile(
            r"\bwithout\s+(?:a\s+)?(?:valid\s+)?(?:work\s+authori[sz]ation|right\s+to\s+work)\b",
            re.IGNORECASE,
        ),
    ),
)

#: Explicit, vacancy-level sponsorship or relocation support.
_SPONSORSHIP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "visa sponsorship offered",
        re.compile(
            r"\b(?:visa\s+sponsorship|sponsorship\s+(?:is\s+)?(?:available|offered|provided))"
            r"\b",
            re.IGNORECASE,
        ),
    ),
    (
        "visa sponsorship offered",
        re.compile(
            r"\b(?:we|company|employer)\s+(?:can\s+|will\s+)?sponsor\b|\b(?:offer|provide|support)\s+"
            r"(?:you\s+with\s+)?(?:a\s+)?(?:work\s+|visa\s+)?sponsorship\b",
            re.IGNORECASE,
        ),
    ),
    (
        "visa sponsorship offered",
        re.compile(
            r"\b(?:work|visa|temporary\s+work)\s+visas?\b(?!\s*(?:are\s+)?(?:not|n't)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "visa sponsorship offered",
        re.compile(
            r"\beligible\s+for\s+(?:visa\s+)?sponsorship\b|\bsponsorship\s+for\s+(?:this|successful|the)\s+",
            re.IGNORECASE,
        ),
    ),
    (
        "visa sponsorship offered",
        re.compile(
            r"\b(?:h-?1b|l-1|tier\s*2|skilled\s+worker|blue\s+badge|blue\s+card|"
            r"global\s+business\s+mobility|gbm|global\s+mobility)\b[^.\n]{0,80}\b(?:visa|sponsorship)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "relocation support offered",
        re.compile(
            r"\brelocation\s+(?:support|package|assistance|benefit|allowance)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "relocation support offered",
        re.compile(
            r"\b(?:support|help\s+with|assist\s+with)\s+(?:you\s+)?(?:relocat(?:e|ing|ion))\b",
            re.IGNORECASE,
        ),
    ),
    (
        "relocation support offered",
        re.compile(
            r"\bvisa\s+(?:support|assistance|application\s+support)\b",
            re.IGNORECASE,
        ),
    ),
)


@dataclass(frozen=True)
class _Hit:
    label: str
    quote: str


def _first_hit(text: str, patterns: Sequence[tuple[str, re.Pattern[str]]]) -> _Hit | None:
    """Return the earliest matching phrase, with the sentence that contains it."""
    best: _Hit | None = None
    best_position = -1
    for label, pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        if best is None or match.start() < best_position:
            quote = sentence_containing(text, match.group(0)) or match.group(0)
            best = _Hit(label=label, quote=quote.strip())
            best_position = match.start()
    return best


def classify_sponsorship(
    description: str,
    *,
    register: RegisterEvidence | None = None,
    title: str = "",
) -> SponsorshipFinding:
    """Classify the sponsorship status of one job description.

    ``register`` carries an *independent* confirmation that the employer is on
    an official sponsor register.  It is never inferred from the posting - it
    has to be supplied by whatever checked the register.
    """
    text = description or ""
    if not text.strip() and title:
        text = title

    refusal = _first_hit(text, _REFUSAL_PATTERNS)
    positive = _first_hit(text, _SPONSORSHIP_PATTERNS)
    authorization = _first_hit(text, _AUTHORIZATION_PATTERNS)

    if refusal is not None:
        return SponsorshipFinding(
            status=SponsorshipStatus.NOT_ELIGIBLE,
            evidence_type=EvidenceType.NONE,
            evidence=refusal.quote,
            detail=f"Posting refuses sponsorship: '{refusal.label}'.",
        )

    if positive is not None:
        conflict = ""
        if authorization is not None:
            conflict = (
                " NOTE: the posting also asks for existing work authorisation - "
                "review the full description before applying."
            )
        return SponsorshipFinding(
            status=SponsorshipStatus.VERIFIED,
            evidence_type=EvidenceType.VACANCY_SPONSORSHIP,
            evidence=positive.quote,
            detail=f"Vacancy-level sponsorship claimed in the posting: '{positive.label}'.{conflict}",
        )

    if register is not None and register.confirmed:
        # Pick the evidence sub-type based on the register's source.  USCIS
        # H-1B / DOL LCA records show *historical* sponsorship activity for
        # an employer - that is a weaker and qualitatively different claim
        # than "appears on a sponsor register" (UK Sponsor Licence, IND).
        # Both prove the employer *may* sponsor, neither proves the vacancy
        # is sponsored, so the textual detail must say so.
        source_lc = (register.source or "").lower()
        if "uscis" in source_lc or "h-1b" in source_lc or "lca" in source_lc:
            evidence_type = EvidenceType.HISTORICAL_SPONSOR
            detail = (
                "Official USCIS / DOL records show historical H-1B or LCA "
                "activity for this employer. That establishes *past* "
                "sponsorship activity, NOT sponsorship of this vacancy."
            )
        else:
            evidence_type = EvidenceType.REGISTER_ELIGIBILITY
            detail = (
                "Employer is on an official sponsor register. That establishes "
                "eligibility to sponsor, NOT sponsorship of this vacancy."
            )
        return SponsorshipFinding(
            status=SponsorshipStatus.VERIFIED,
            evidence_type=evidence_type,
            evidence=register.label(),
            detail=detail,
        )

    if authorization is not None:
        return SponsorshipFinding(
            status=SponsorshipStatus.NOT_ELIGIBLE,
            evidence_type=EvidenceType.NONE,
            evidence=authorization.quote,
            detail="Posting requires existing work authorisation: no sponsorship path.",
        )

    return SponsorshipFinding(
        status=SponsorshipStatus.UNVERIFIED,
        evidence_type=EvidenceType.NONE,
        evidence="",
        detail="No sponsorship or relocation statement found in the posting.",
    )


def sponsorship_label(finding: SponsorshipFinding) -> str:
    """Short label used in the results table.

    The label exposes the four-state vocabulary the project requires:

    * ``VACANCY_SPONSORSHIP_CONFIRMED`` - the posting itself promises
      sponsorship or relocation for this role.
    * ``REGISTER_ELIGIBLE`` - the employer appears on a sponsor register
      (UK Sponsor Licence, IND); this vacancy is **not** confirmed as
      sponsored.
    * ``HISTORICAL_SPONSOR`` - official USCIS / DOL records show historical
      H-1B or LCA activity; this vacancy is **not** confirmed as sponsored.
    * ``UNVERIFIED`` - no evidence either way.
    * ``NOT_ELIGIBLE`` - the posting refuses sponsorship or requires
      unrestricted work authorisation.
    """
    if finding.status is SponsorshipStatus.VERIFIED:
        if finding.evidence_type is EvidenceType.HISTORICAL_SPONSOR:
            return "HISTORICAL_SPONSOR"
        if finding.evidence_type is EvidenceType.REGISTER_ELIGIBILITY:
            return "REGISTER_ELIGIBLE"
        return "VACANCY_SPONSORSHIP_CONFIRMED"
    if finding.status is SponsorshipStatus.NOT_ELIGIBLE:
        return "NOT_ELIGIBLE"
    return "UNVERIFIED"
