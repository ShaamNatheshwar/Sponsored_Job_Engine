"""Target roles, the candidate stack and the matching heuristics.

This module owns the *preference* side of the search:

* which roles to look for (and how they are queried at JobDataLake),
* which of the candidate's technical skills a posting covers,
* how well a posting's required experience fits a candidate with 3+ years.

It performs no I/O - the role menu is pure so it can be unit tested.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Sequence

__all__ = [
    "ALL_ROLES_KEY",
    "CANDIDATE_EXPERIENCE_YEARS",
    "CANDIDATE_STACK",
    "ExperienceFit",
    "ExperienceRequirement",
    "InvalidRoleChoiceError",
    "ROLES",
    "Role",
    "RoleChoiceError",
    "StackMatch",
    "display_role_menu",
    "match_stack",
    "parse_role_choice",
    "parse_required_experience",
]


class RoleChoiceError(Exception):
    """Base class for role selection problems."""


class InvalidRoleChoiceError(RoleChoiceError):
    """The entered role selection could not be understood."""


@dataclass(frozen=True)
class Role:
    """A target role and the keyword used to query JobDataLake."""

    key: str
    label: str
    query: str
    #: Extra keywords that identify the role inside a posting.
    keywords: tuple[str, ...] = ()

    def __str__(self) -> str:
        return self.label


ROLES: tuple[Role, ...] = (
    Role("devops", "DevOps Engineer", "DevOps Engineer", ("devops", "ci/cd", "cicd")),
    Role("cloud", "Cloud Engineer", "Cloud Engineer", ("cloud", "aws", "azure", "gcp")),
    Role(
        "sre",
        "Site Reliability Engineer",
        "Site Reliability Engineer",
        ("sre", "site reliability", "on-call", "oncall"),
    ),
    Role(
        "platform",
        "Platform Engineer",
        "Platform Engineer",
        ("platform", "internal developer platform", "developer productivity"),
    ),
)

ALL_ROLES_KEY = "all"

#: The menu shown to the user - keys are what the user types.
ROLE_MENU_ITEMS: tuple[tuple[str, str], ...] = (
    ("1", "DevOps Engineer"),
    ("2", "Cloud Engineer"),
    ("3", "Site Reliability Engineer"),
    ("4", "Platform Engineer"),
    ("5", "All four roles"),
)

#: The candidate's technical stack (CLAUDE.md).
CANDIDATE_STACK: tuple[str, ...] = (
    "AWS",
    "Kubernetes",
    "EKS",
    "Terraform",
    "Linux",
    "Ansible",
    "Docker",
    "Jenkins",
    "GitHub Actions",
    "Python",
    "Bash",
)

#: Years of professional experience the candidate has.
CANDIDATE_EXPERIENCE_YEARS = 3

#: Canonical skill -> regex alternatives.  Kept explicit so a match is always
#: explainable; no fuzzy or semantic matching happens here.
_STACK_PATTERNS: dict[str, re.Pattern[str]] = {
    "AWS": re.compile(r"\baws\b|\bamazon web services\b", re.IGNORECASE),
    "Kubernetes": re.compile(r"\bkubernetes\b|\bk8s\b", re.IGNORECASE),
    "EKS": re.compile(r"\bamazon eks\b|\beks\b|\belastic container service\b", re.IGNORECASE),
    "Terraform": re.compile(r"\bterraform\b", re.IGNORECASE),
    "Linux": re.compile(r"\blinux\b", re.IGNORECASE),
    "Ansible": re.compile(r"\bansible\b", re.IGNORECASE),
    "Docker": re.compile(r"\bdocker(?:file)?\b", re.IGNORECASE),
    "Jenkins": re.compile(r"\bjenkins\b", re.IGNORECASE),
    "GitHub Actions": re.compile(r"\bgithub actions?\b|\bgh actions?\b", re.IGNORECASE),
    "Python": re.compile(r"\bpython3\b|\bpython\b", re.IGNORECASE),
    "Bash": re.compile(r"\bgnu bash\b|\bbash\b|\bshell script(?:ing|s)?\b", re.IGNORECASE),
}


@dataclass(frozen=True)
class StackMatch:
    """The candidate stack skills covered by a posting."""

    matched: tuple[str, ...]
    total: int

    @property
    def score(self) -> int:
        return len(self.matched)

    @property
    def ratio(self) -> float:
        return self.score / self.total if self.total else 0.0

    def summary(self) -> str:
        if not self.matched:
            return f"0/{self.total} matched"
        return f"{self.score}/{self.total} matched: " + ", ".join(self.matched)


def match_stack(text: str, stack: Sequence[str] = CANDIDATE_STACK) -> StackMatch:
    """Return the candidate skills mentioned in ``text``."""
    if not text:
        return StackMatch(matched=(), total=len(stack))
    haystack = text.lower()
    matched = tuple(
        skill for skill in stack if _STACK_PATTERNS[skill].search(haystack)
    )
    return StackMatch(matched=matched, total=len(stack))


class ExperienceFit(str, Enum):
    """How well a posting's experience requirement fits the candidate."""

    GOOD = "GOOD FIT"
    STRETCH = "STRETCH"
    MISMATCH = "MISMATCH"
    UNKNOWN = "UNKNOWN"

    @property
    def rank(self) -> int:
        return {"GOOD FIT": 0, "STRETCH": 1, "UNKNOWN": 2, "MISMATCH": 3}[self.value]


@dataclass(frozen=True)
class ExperienceRequirement:
    """The experience a posting asks for, and how it fits the candidate."""

    min_years: int | None
    max_years: int | None
    seniority: str
    source: str  # "job description" | "listing metadata" | "not specified"
    fit: ExperienceFit

    def summary(self) -> str:
        if self.min_years is not None:
            if self.max_years and self.max_years != self.min_years:
                span = f"{self.min_years}-{self.max_years} yrs"
            else:
                span = f"{self.min_years}+ yrs"
            source = self.source
        elif self.seniority:
            span = self.seniority
            source = self.source
        else:
            span = "not specified"
            source = ""
        suffix = f" ({source})" if source else ""
        return f"{span}{suffix} - {self.fit.value}"


_YEARS_RANGE_RE = re.compile(
    r"(\d{1,2})\s*(?:-|–|—|to)\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.IGNORECASE
)
_YEARS_MIN_RE = re.compile(
    r"(?:minimum|min\.?|at least|atleast|over|more than|about|around)?\s*"
    r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EXPERIENCE_RE = re.compile(r"\bexperience\b|\bexp\b\.?", re.IGNORECASE)

_SENIORITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Internship", re.compile(r"\bintern(ship)?\b|\bintern\b", re.IGNORECASE)),
    ("Entry", re.compile(r"\bentry\b|\bjunior\b|\bgraduate\b|\btrainee\b", re.IGNORECASE)),
    ("Mid Level", re.compile(r"\bmid[\s-]?level\b|\bintermediate\b", re.IGNORECASE)),
    ("Senior", re.compile(r"\bsenior\b|\bsr\.?\b", re.IGNORECASE)),
    ("Staff", re.compile(r"\bstaff\b", re.IGNORECASE)),
    ("Principal", re.compile(r"\bprincipal\b", re.IGNORECASE)),
    ("Lead", re.compile(r"\blead\b|\bleading\b", re.IGNORECASE)),
    ("Manager", re.compile(r"\bmanager\b|\bmanagement\b", re.IGNORECASE)),
    ("Director", re.compile(r"\bdirector\b|\bhead of\b", re.IGNORECASE)),
)

#: Ordering used when a posting lists several seniority levels at once
#: ("Mid Level, Senior" means the role is open at either level).
_SENIORITY_ORDER: tuple[str, ...] = (
    "Internship",
    "Entry",
    "Mid Level",
    "Senior",
    "Lead",
    "Staff",
    "Principal",
    "Manager",
    "Director",
)


def normalise_seniority(value: str) -> str:
    """Reduce a seniority field to a single level.

    ``"Mid Level, Senior"`` becomes ``"Mid Level"`` - the least demanding
    level the posting is open to.  Unknown values return an empty string.
    """
    if not value:
        return ""
    parts = [part.strip() for part in re.split(r"[,/|]| or ", value) if part.strip()]
    known = [part for part in parts if part in _SENIORITY_ORDER]
    if not known:
        return ""
    return min(known, key=_SENIORITY_ORDER.index)


def detect_seniority(*texts: str) -> str:
    """Return the seniority implied by the given texts ("" when unknown).

    Only the *title* is inspected by the search layer: body text mentions
    such as "mentor junior engineers" would otherwise produce a wrong
    "Entry level" reading.
    """
    blob = " ".join(text for text in texts if text)
    if not blob:
        return ""
    found = [
        label
        for label, pattern in _SENIORITY_PATTERNS
        if pattern.search(blob)
    ]
    if not found:
        return ""
    return min(found, key=_SENIORITY_ORDER.index)


def _years_near_experience(text: str, match: re.Match[str]) -> bool:
    """True when a year figure sits close to the word 'experience'."""
    window = text[max(0, match.start() - 60) : match.end() + 60]
    return bool(_EXPERIENCE_RE.search(window))


def parse_required_experience(
    description: str,
    *,
    seniority: str = "",
    title: str = "",
    candidate_years: int = CANDIDATE_EXPERIENCE_YEARS,
) -> ExperienceRequirement:
    """Work out the experience a posting requires and how it fits the candidate.

    The years figure is only trusted when it appears close to the word
    "experience", so that sentences such as "20 years of history" are not
    mistaken for a requirement.
    """
    text = description or ""
    min_years: int | None = None
    max_years: int | None = None
    source = "not specified"

    for match in _YEARS_RANGE_RE.finditer(text):
        if not _years_near_experience(text, match):
            continue
        low, high = int(match.group(1)), int(match.group(2))
        if low > high:
            low, high = high, low
        if 0 < low <= 25 and high <= 30:
            min_years = low if min_years is None else min(min_years, low)
            max_years = high if max_years is None else max(max_years, high)
            source = "job description"

    if min_years is None:
        for match in _YEARS_MIN_RE.finditer(text):
            if not _years_near_experience(text, match):
                continue
            years = int(match.group(1))
            if 0 < years <= 25:
                min_years = years if min_years is None else min(min_years, years)
                source = "job description"
                break

    detected_seniority = normalise_seniority(seniority) or detect_seniority(title)
    if normalise_seniority(seniority):
        seniority_source = "listing metadata"
    elif detected_seniority:
        seniority_source = "posting title"
    else:
        seniority_source = "not specified"

    if min_years is not None:
        if min_years <= candidate_years:
            fit = ExperienceFit.GOOD
        elif min_years <= candidate_years + 2:
            fit = ExperienceFit.STRETCH
        else:
            fit = ExperienceFit.MISMATCH
    elif detected_seniority:
        seniority = detected_seniority
        if detected_seniority in {"Internship", "Entry", "Mid Level"}:
            fit = ExperienceFit.GOOD
        elif detected_seniority in {"Senior", "Lead"}:
            fit = ExperienceFit.STRETCH
        else:
            fit = ExperienceFit.MISMATCH
        source = seniority_source
    else:
        fit = ExperienceFit.UNKNOWN

    return ExperienceRequirement(
        min_years=min_years,
        max_years=max_years,
        seniority=detected_seniority,
        source=source,
        fit=fit,
    )


# --------------------------------------------------------------------------- #
# Role menu
# --------------------------------------------------------------------------- #

_ROLE_BY_KEY = {role.key: role for role in ROLES}
_ROLE_BY_LABEL = {role.label.lower(): role for role in ROLES}
_ROLE_BY_INDEX = {str(index): role for index, role in enumerate(ROLES, start=1)}
_VALID_CHOICES = frozenset(key for key, _ in ROLE_MENU_ITEMS)


def display_role_menu(stream=None) -> None:
    """Print the target role menu."""
    import sys

    stream = stream or sys.stdout
    print("", file=stream)
    print("Select target role(s):", file=stream)
    for key, label in ROLE_MENU_ITEMS:
        print(f"  {key}. {label}", file=stream)
    print("  (Enter several numbers, e.g. '1,3', to search multiple roles)", file=stream)
    print("", file=stream)


def _resolve_role(token: str) -> Role:
    key = token.strip().lower()
    if key in _ROLE_BY_INDEX:
        return _ROLE_BY_INDEX[key]
    if key in _ROLE_BY_KEY:
        return _ROLE_BY_KEY[key]
    if key in _ROLE_BY_LABEL:
        return _ROLE_BY_LABEL[key]
    if key in {"sre", "site reliability"}:
        return _ROLE_BY_KEY["sre"]
    raise InvalidRoleChoiceError(
        f"'{token.strip()}' is not a valid role. Please enter 1-5 "
        "(or a comma separated list such as '1,3')."
    )


def parse_role_choice(raw: str) -> list[Role]:
    """Validate a role selection and return the chosen roles.

    Accepts a single menu number, a comma separated list of numbers, role
    labels/keys, or ``5`` / ``all`` for every target role.
    """
    value = (raw or "").strip()
    if not value:
        raise InvalidRoleChoiceError(
            "No role selected. Please enter a number between 1 and 5."
        )

    if value.lower() in {ALL_ROLES_KEY, "all four", "all roles", "5"}:
        return list(ROLES)

    tokens = [part.strip() for part in value.split(",")]
    tokens = [part for part in tokens if part]
    if not tokens:
        raise InvalidRoleChoiceError(
            "No role selected. Please enter a number between 1 and 5."
        )

    selected: list[Role] = []
    seen: set[str] = set()
    for token in tokens:
        role = _resolve_role(token)
        if role.key in seen:
            continue
        seen.add(role.key)
        selected.append(role)

    if not selected:
        raise InvalidRoleChoiceError(
            f"'{value}' does not select a valid role. Please enter 1-5."
        )
    return selected


def roles_to_labels(roles: Iterable[Role]) -> str:
    """Render a list of roles for display."""
    return ", ".join(role.label for role in roles)
