"""Country selection engine for the Global Job Search Engine.

Scope
-----
This module owns exactly one responsibility: deciding *where* to look for
jobs.  It loads the supported / excluded country lists from
``config/countries.json`` and resolves user input (country names or ISO
codes) into a validated, de-duplicated list of ISO country codes.

The job-search layer (MCP clients, job provider APIs) is deliberately **not**
implemented here.  The selection engine simply returns the ISO codes that the
future search module will consume, which keeps the two concerns separate.

Only the Python standard library is used.
"""

from __future__ import annotations

import difflib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

__all__ = [
    "Country",
    "CountryCatalog",
    "CatalogError",
    "CountrySelectionError",
    "EmptySelectionError",
    "ExcludedCountryError",
    "InvalidMenuChoiceError",
    "InvalidSelectionError",
    "UnknownCountryError",
    "display_menu",
    "display_selection",
    "display_supported",
    "iso_codes",
    "load_catalog",
    "main",
    "normalise",
    "parse_menu_choice",
    "prompt_multiple",
    "prompt_single",
    "run_selection",
    "select_all",
    "select_multiple",
    "select_single",
]


# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "countries.json"

MENU_TITLE = "GLOBAL JOB SEARCH ENGINE"

MENU_SINGLE = "1"
MENU_MULTIPLE = "2"
MENU_ALL = "3"
MENU_EXIT = "4"

MENU_ITEMS: tuple[tuple[str, str], ...] = (
    (MENU_SINGLE, "Single Country"),
    (MENU_MULTIPLE, "Multiple Countries"),
    (MENU_ALL, "All Supported Countries"),
    (MENU_EXIT, "Exit"),
)

VALID_CHOICES = frozenset(key for key, _ in MENU_ITEMS)

#: Keyword that makes the interactive prompts list the supported countries.
LIST_KEYWORD = "list"

#: Alternative spellings mapped onto a canonical ISO code.  These are *input*
#: conveniences only - the authoritative list stays in ``config/countries.json``.
INPUT_ALIASES: dict[str, str] = {
    "uk": "GB",
    "great britain": "GB",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "uae": "AE",
    "usa": "US",
    "nz": "NZ",
}


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class CountrySelectionError(Exception):
    """Base class for every error raised by the selection engine."""


class CatalogError(CountrySelectionError):
    """The country configuration file is missing or malformed."""


class EmptySelectionError(CountrySelectionError):
    """The user supplied no input."""


class UnknownCountryError(CountrySelectionError):
    """The supplied country is not part of the supported list."""


class ExcludedCountryError(CountrySelectionError):
    """The supplied country is explicitly excluded by configuration."""


class InvalidSelectionError(CountrySelectionError):
    """One or more entries of a multi-country selection were invalid."""


class InvalidMenuChoiceError(CountrySelectionError):
    """The menu selection could not be understood."""


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Country:
    """A country with its ISO 3166-1 alpha-2 code and search region."""

    name: str
    code: str
    region: str = ""

    def __str__(self) -> str:
        return f"{self.name} ({self.code})"


def normalise(text: str) -> str:
    """Normalise user input so lookups are forgiving.

    Lower-cases the value, collapses internal whitespace and removes dots so
    that ``"  United  Kingdom "`` and ``"united kingdom"`` compare equal.
    """
    if text is None:
        return ""
    cleaned = " ".join(str(text).split()).lower()
    return cleaned.replace(".", "")


class CountryCatalog:
    """Supported and excluded countries loaded from ``countries.json``."""

    def __init__(
        self,
        supported: Iterable[Country],
        excluded: Iterable[Country] = (),
    ) -> None:
        self.supported: tuple[Country, ...] = tuple(supported)
        self.excluded: tuple[Country, ...] = tuple(excluded)

        self._supported_by_name: dict[str, Country] = {}
        self._supported_by_code: dict[str, Country] = {}
        for country in self.supported:
            self._supported_by_name[normalise(country.name)] = country
            self._supported_by_code[country.code.strip().upper()] = country

        self._excluded_by_name: dict[str, Country] = {}
        self._excluded_by_code: dict[str, Country] = {}
        for country in self.excluded:
            self._excluded_by_name[normalise(country.name)] = country
            self._excluded_by_code[country.code.strip().upper()] = country

    # -- construction ------------------------------------------------------ #

    @classmethod
    def from_payload(cls, payload: object) -> "CountryCatalog":
        """Build a catalog from a parsed ``countries.json`` payload."""
        if not isinstance(payload, dict):
            raise CatalogError("Country configuration must be a JSON object.")

        regions = payload.get("regions")
        if not isinstance(regions, dict) or not regions:
            raise CatalogError(
                "Country configuration is missing a non-empty 'regions' object."
            )

        supported: list[Country] = []
        seen_codes: set[str] = set()
        for region, entries in regions.items():
            if not isinstance(entries, list):
                raise CatalogError(
                    f"Region '{region}' must map to a list of country entries."
                )
            for entry in entries:
                if not isinstance(entry, dict):
                    raise CatalogError(
                        f"Region '{region}' contains a malformed country entry: {entry!r}"
                    )
                name = str(entry.get("name", "")).strip()
                code = str(entry.get("code", "")).strip().upper()
                if not name or not code:
                    raise CatalogError(
                        f"Country entry in region '{region}' is missing a name or code: {entry!r}"
                    )
                if code in seen_codes:
                    raise CatalogError(
                        f"Duplicate ISO code '{code}' found in country configuration."
                    )
                seen_codes.add(code)
                supported.append(Country(name=name, code=code, region=str(region)))

        excluded: list[Country] = []
        raw_excluded = payload.get("excluded") or []
        if not isinstance(raw_excluded, list):
            raise CatalogError("The 'excluded' section must be a list of country entries.")
        for entry in raw_excluded:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name", "")).strip()
            code = str(entry.get("code", "")).strip().upper()
            if not name or not code:
                continue
            excluded.append(Country(name=name, code=code, region="EXCLUDED"))

        return cls(supported, excluded)

    # -- lookups ----------------------------------------------------------- #

    def resolve(self, token: str) -> Country:
        """Resolve a country name or ISO code into a :class:`Country`.

        Matching is case-insensitive and whitespace tolerant.  Excluded
        countries are rejected before supported ones are considered, so a
        country can never sneak into a selection through the alias table.
        """
        key = normalise(token)
        if not key:
            raise EmptySelectionError(
                "No country entered. Please provide a country name or ISO code."
            )

        alias_code = INPUT_ALIASES.get(key)
        if alias_code:
            aliased = self._supported_by_code.get(alias_code.upper())
            if aliased is not None:
                return aliased

        excluded_country = self._excluded_by_name.get(key) or self._excluded_by_code.get(
            key.upper()
        )
        if excluded_country is not None:
            raise ExcludedCountryError(
                f"'{str(token).strip()}' ({excluded_country.code}) is excluded from this search."
            )

        country = self._supported_by_name.get(key) or self._supported_by_code.get(
            key.upper()
        )
        if country is not None:
            return country

        raise UnknownCountryError(self._unknown_message(token))

    def is_excluded(self, country: Country) -> bool:
        """Return ``True`` when the country is on the excluded list."""
        return country.code.strip().upper() in self._excluded_by_code

    def all_supported(self) -> list[Country]:
        """Return every supported country, never an excluded one."""
        excluded_codes = {c.code.strip().upper() for c in self.excluded}
        return [
            c for c in self.supported if c.code.strip().upper() not in excluded_codes
        ]

    def _unknown_message(self, token: str) -> str:
        message = f"'{str(token).strip()}' is not a supported country."
        pool = [normalise(c.name) for c in self.supported]
        pool += [c.code.lower() for c in self.supported]
        close = difflib.get_close_matches(normalise(token), pool, n=3, cutoff=0.6)
        if close:
            message += " Did you mean: " + ", ".join(close) + "?"
        return message


# --------------------------------------------------------------------------- #
# Configuration loading
# --------------------------------------------------------------------------- #


def load_catalog(path: Path | str = DEFAULT_CONFIG_PATH) -> CountryCatalog:
    """Load the supported/excluded country lists from the JSON config file."""
    config_path = Path(path)
    try:
        raw = config_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise CatalogError(f"Country configuration not found at {config_path}.") from exc
    except OSError as exc:
        raise CatalogError(
            f"Could not read country configuration at {config_path}: {exc}"
        ) from exc

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CatalogError(
            f"Country configuration at {config_path} is not valid JSON: {exc}"
        ) from exc

    return CountryCatalog.from_payload(payload)


# --------------------------------------------------------------------------- #
# Selection logic (pure - no I/O)
# --------------------------------------------------------------------------- #


def select_single(catalog: CountryCatalog, raw: str) -> list[Country]:
    """Select exactly one country from raw user input."""
    token = (raw or "").strip()
    if not token:
        raise EmptySelectionError(
            "No country entered. Please provide a country name or ISO code."
        )
    return [catalog.resolve(token)]


def select_multiple(catalog: CountryCatalog, raw: str) -> list[Country]:
    """Select one or more countries from a comma separated string.

    Every entry is validated; duplicates are removed while preserving the
    order of first appearance.  If any entry is invalid the whole selection
    is rejected.
    """
    tokens = [part.strip() for part in (raw or "").split(",")]
    tokens = [part for part in tokens if part]
    if not tokens:
        raise EmptySelectionError(
            "No countries entered. Please provide one or more country names or ISO codes."
        )

    resolved: list[Country] = []
    seen: set[str] = set()
    problems: list[str] = []
    for token in tokens:
        try:
            country = catalog.resolve(token)
        except CountrySelectionError as exc:
            problems.append(str(exc))
            continue
        if country.code in seen:
            continue
        seen.add(country.code)
        resolved.append(country)

    if problems:
        raise InvalidSelectionError(
            "Selection rejected - the following entries are invalid:\n"
            + "\n".join(f"    - {problem}" for problem in problems)
        )
    return resolved


def select_all(catalog: CountryCatalog) -> list[Country]:
    """Select every supported country; excluded countries are never included."""
    return catalog.all_supported()


def iso_codes(countries: Iterable[Country]) -> list[str]:
    """Return the ISO country codes for the selected countries."""
    return [country.code for country in countries]


# --------------------------------------------------------------------------- #
# Presentation
# --------------------------------------------------------------------------- #


def display_menu(stream=sys.stdout) -> None:
    """Print the main menu."""
    print("", file=stream)
    print(MENU_TITLE, file=stream)
    print("", file=stream)
    for key, label in MENU_ITEMS:
        print(f"  {key}. {label}", file=stream)
    print("", file=stream)


def display_supported(catalog: CountryCatalog, stream=sys.stdout) -> None:
    """Print every supported country with its ISO code."""
    print("", file=stream)
    print("Supported countries:", file=stream)
    for country in catalog.supported:
        print(f"  - {country.name} ({country.code})  [{country.region}]", file=stream)
    print("", file=stream)


def display_selection(countries: Sequence[Country], stream=sys.stdout) -> None:
    """Print the selected countries, their ISO codes and the total."""
    print("", file=stream)
    print("Selected countries:", file=stream)
    for country in countries:
        print(f"  - {country.name} ({country.code})  [{country.region}]", file=stream)
    print("", file=stream)
    print(f"Total selected countries: {len(countries)}", file=stream)
    print("ISO codes: " + ", ".join(iso_codes(countries)), file=stream)


# --------------------------------------------------------------------------- #
# Interactive layer
# --------------------------------------------------------------------------- #


def parse_menu_choice(raw: str) -> str:
    """Validate a menu selection and return the chosen option key."""
    value = (raw or "").strip()
    if not value:
        raise InvalidMenuChoiceError(
            "No option selected. Please enter a number between 1 and 4."
        )
    if value not in VALID_CHOICES:
        raise InvalidMenuChoiceError(
            f"'{value}' is not a valid option. Please enter a number between 1 and 4."
        )
    return value


def prompt_single(
    catalog: CountryCatalog,
    input_fn: Callable[[str], str] | None = None,
    stream=sys.stdout,
) -> list[Country]:
    """Prompt until a single valid country has been selected."""
    input_fn = input_fn or input
    while True:
        raw = input_fn(
            f"Enter a country name or ISO code "
            f"(or '{LIST_KEYWORD}' to list supported countries): "
        )
        if normalise(raw) == LIST_KEYWORD:
            display_supported(catalog, stream)
            continue
        try:
            return select_single(catalog, raw)
        except CountrySelectionError as exc:
            print(f"  ! {exc}", file=stream)


def prompt_multiple(
    catalog: CountryCatalog,
    input_fn: Callable[[str], str] | None = None,
    stream=sys.stdout,
) -> list[Country]:
    """Prompt until a valid multi-country selection has been made."""
    input_fn = input_fn or input
    while True:
        raw = input_fn(
            "Enter comma-separated country names or ISO codes "
            "(e.g. Germany, Netherlands, Singapore): "
        )
        if normalise(raw) == LIST_KEYWORD:
            display_supported(catalog, stream)
            continue
        try:
            return select_multiple(catalog, raw)
        except CountrySelectionError as exc:
            print(f"  ! {exc}", file=stream)


def run_selection(
    catalog: CountryCatalog,
    input_fn: Callable[[str], str] | None = None,
    stream=sys.stdout,
) -> list[str] | None:
    """Run the interactive menu.

    Returns the selected ISO country codes, or ``None`` when the user exits.
    The returned codes are the hand-off point for the future job-search
    module - this function never talks to a job provider.
    """
    input_fn = input_fn or input
    while True:
        display_menu(stream)
        raw = input_fn("Select an option (1-4): ")
        try:
            choice = parse_menu_choice(raw)
        except InvalidMenuChoiceError as exc:
            print(f"  ! {exc}", file=stream)
            continue

        if choice == MENU_EXIT:
            return None
        if choice == MENU_SINGLE:
            countries = prompt_single(catalog, input_fn, stream)
        elif choice == MENU_MULTIPLE:
            countries = prompt_multiple(catalog, input_fn, stream)
        else:
            countries = select_all(catalog)

        display_selection(countries, stream)
        return iso_codes(countries)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the country selection engine."""
    try:
        catalog = load_catalog()
    except CatalogError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    try:
        selected = run_selection(catalog)
    except KeyboardInterrupt:
        print("\nSelection cancelled - goodbye!", file=sys.stdout)
        return 130
    except EOFError:
        print("\nNo further input available - goodbye!", file=sys.stdout)
        return 0

    if selected is None:
        print("Goodbye!", file=sys.stdout)
        return 0

    print("\nSelected ISO country codes: " + ", ".join(selected), file=sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
