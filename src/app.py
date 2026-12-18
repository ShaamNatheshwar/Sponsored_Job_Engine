"""Phase 1 application: country selection -> role selection -> real job search.

Run it with::

    python -m src.app                 # interactive
    python src/app.py                 # interactive (same thing)
    python -m src.app --countries DE,NL --roles "1,4" --yes --no-save

The country selection menu is the one that already shipped in
``src/main.py`` - this module only adds what comes after it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from src import main as country_engine  # noqa: E402
from src.env_loader import load_env, require_secret  # noqa: E402
from src.jobdatalake import (  # noqa: E402
    JOBDATALAKE_API_KEY_ENV,
    JOBDATALAKE_MCP_URL,
    JobDataLakeClient,
    build_mcp_client,
)
from src.mcp_client import MCPClient, MCPError  # noqa: E402
from src.nl_sponsor_register import build_default_register as build_nl_register  # noqa: E402
from src.roles import (  # noqa: E402
    InvalidRoleChoiceError,
    Role,
    display_role_menu,
    parse_role_choice,
)
from src.search import SearchPlan, render_results, run_search, save_verified_jobs  # noqa: E402
from src.sponsor_registry import SponsorRegistry  # noqa: E402
from src.uk_sponsor_register import build_default_register as build_uk_register
from src.us_sponsor_register import build_default_register as build_us_register  # noqa: E402

DEFAULT_MARKDOWN = _PROJECT_ROOT / "sponsored_jobs.md"
DEFAULT_INDEX = _PROJECT_ROOT / "data" / "sponsored_jobs_index.json"

DEFAULT_MAX_RESULTS = 5
DEFAULT_MAX_DETAILS = 15

#: ISO codes for which we have a sponsor register wired up.  Add new
#: countries here as we wire more registers.
_REGISTER_SCOPE: dict[str, tuple[str, Callable]] = {
    # code: (human-readable name, build_default_register callable)
    "GB": ("UK", build_uk_register),
    "NL": ("NL", build_nl_register),
    "US": ("US", build_us_register),
}


# --------------------------------------------------------------------------- #
# Argument parsing
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sponsored-job-engine",
        description="Search sponsored jobs across the selected countries.",
    )
    parser.add_argument(
        "--countries",
        help="Comma separated country names or ISO codes (skips the menu).",
    )
    parser.add_argument(
        "--roles",
        help="Role selection: 1-5, a comma separated list such as '1,3', or 'all'.",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=DEFAULT_MAX_RESULTS,
        help=f"Results per country and role (default {DEFAULT_MAX_RESULTS}).",
    )
    parser.add_argument(
        "--max-details",
        type=int,
        default=DEFAULT_MAX_DETAILS,
        help=(
            "Maximum get_job calls used to fetch descriptions for sponsorship "
            f"analysis (default {DEFAULT_MAX_DETAILS})."
        ),
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="Do not write verified jobs to sponsored_jobs.md.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the confirmation prompt before running billed searches.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the search plan without calling JobDataLake.",
    )
    parser.add_argument(
        "--semantic",
        action="store_true",
        help=(
            "Use JobDataLake's semantic search instead of the keyword search. "
            "Matches the posting body, so it tends to surface postings that "
            "talk about sponsorship."
        ),
    )
    return parser


# --------------------------------------------------------------------------- #
# Selection helpers
# --------------------------------------------------------------------------- #


def select_countries(catalog, raw: str | None):
    """Resolve the countries to search.

    Returns a list of :class:`~src.main.Country` objects, or ``None`` when the
    user left the menu.
    """
    if raw:
        return country_engine.select_multiple(catalog, raw)
    codes = country_engine.run_selection(catalog)
    if not codes:
        return None
    return [catalog.resolve(code) for code in codes]


def select_roles(raw: str | None) -> list[Role]:
    """Resolve the roles to search."""
    if raw:
        return parse_role_choice(raw)

    while True:
        display_role_menu(sys.stdout)
        answer = input("Select target role(s) (1-5): ")
        try:
            return parse_role_choice(answer)
        except InvalidRoleChoiceError as exc:
            print(f"  ! {exc}", file=sys.stdout)


def build_plan(
    catalog,
    countries,
    roles,
    max_results: int,
    max_details: int,
    use_semantic: bool = False,
) -> SearchPlan:
    names = {country.code: country.name for country in catalog.all_supported()}
    return SearchPlan(
        countries=tuple(country.code for country in countries),
        country_names=names,
        roles=tuple(roles),
        max_results=max(1, max_results),
        max_details=max(0, max_details),
        use_semantic=use_semantic,
    )


def confirm(prompt: str) -> bool:
    answer = input(f"{prompt} [y/N]: ").strip().lower()
    return answer in {"y", "yes"}


def _maybe_load_register(plan: SearchPlan):
    """Load every sponsor register whose country is in the plan.

    Returns a :class:`~src.sponsor_registry.SponsorRegistry` wrapping all
    loaded registers, or ``None`` when none are relevant / all failed.
    Each register's loader is best-effort: a missing register is the
    expected state when offline, and the classifier then falls back to
    vacancy-level evidence or UNVERIFIED.  A failure to load one register
    does not stop the others.
    """
    pairs: list[tuple[str, object]] = []
    for code, (label, builder) in _REGISTER_SCOPE.items():
        if code not in plan.countries:
            continue
        try:
            register = builder()
        except Exception as exc:  # pragma: no cover - defensive
            print(
                f"  ! {label} sponsor register could not be loaded "
                f"({exc}) - register checks disabled for {code}.",
                file=sys.stdout,
            )
            continue
        if register is None:
            print(
                f"  ! {label} sponsor register unavailable - register "
                f"checks disabled for {code}.",
                file=sys.stdout,
            )
            continue
        pairs.append((code, register))
        if register.verified_at:
            print(
                f"  {label} sponsor register loaded (published "
                f"{register.verified_at}).",
                file=sys.stdout,
            )
    if not pairs:
        return None
    return SponsorRegistry.from_pairs(pairs)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    load_env()
    try:
        catalog = country_engine.load_catalog()
    except country_engine.CatalogError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    # -- countries ------------------------------------------------------- #
    try:
        countries = select_countries(catalog, args.countries)
    except country_engine.CountrySelectionError as exc:
        print(f"  ! {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled - goodbye!", file=sys.stdout)
        return 130

    if not countries:
        print("Goodbye!", file=sys.stdout)
        return 0

    country_engine.display_selection(countries, sys.stdout)

    # -- roles ----------------------------------------------------------- #
    try:
        roles = select_roles(args.roles)
    except InvalidRoleChoiceError as exc:
        print(f"  ! {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled - goodbye!", file=sys.stdout)
        return 130

    plan = build_plan(
        catalog,
        countries,
        roles,
        args.max_results,
        args.max_details,
        use_semantic=args.semantic,
    )

    print("", file=sys.stdout)
    print("SEARCH PLAN", file=sys.stdout)
    print("-" * 78, file=sys.stdout)
    print(plan.describe(), file=sys.stdout)
    print("", file=sys.stdout)

    if args.dry_run:
        print("Dry run - no JobDataLake calls were made.", file=sys.stdout)
        return 0

    if not args.yes and not confirm("Run this plan? Each search is billed."):
        print("Cancelled - no searches were run.", file=sys.stdout)
        return 0

    # -- UK sponsor register -------------------------------------------- #
    register = _maybe_load_register(plan)

    # -- MCP bridge ------------------------------------------------------ #
    try:
        api_key = require_secret(JOBDATALAKE_API_KEY_ENV)
    except RuntimeError as exc:
        print(f"  ! {exc}", file=sys.stderr)
        return 1

    print("\nConnecting to the JobDataLake MCP server...", file=sys.stdout)
    mcp: MCPClient | None = None
    try:
        mcp = build_mcp_client(api_key, url=JOBDATALAKE_MCP_URL)
        mcp.connect()
        client = JobDataLakeClient(mcp)
        print("Connected.", file=sys.stdout)

        print("\nSearching...", file=sys.stdout)
        outcome = run_search(plan, client, register=register)
    except MCPError as exc:
        print(f"  ! JobDataLake MCP error: {exc}", file=sys.stderr)
        return 1
    finally:
        if mcp is not None:
            mcp.close()

    render_results(outcome, stream=sys.stdout)

    # -- persistence ----------------------------------------------------- #
    verified = outcome.verified_jobs()
    if args.no_save:
        if verified:
            print(
                f"\n{len(verified)} verified job(s) were not saved (--no-save).",
                file=sys.stdout,
            )
        return 0

    if not verified:
        print("\nNo confirmed-sponsorship jobs to save.", file=sys.stdout)
        return 0

    if not args.yes and not confirm(
        f"Save {len(verified)} verified job(s) to {DEFAULT_MARKDOWN.name}?"
    ):
        print("Nothing was saved.", file=sys.stdout)
        return 0

    written = save_verified_jobs(
        outcome, markdown_path=DEFAULT_MARKDOWN, index_path=DEFAULT_INDEX
    )
    print(
        f"\nSaved {len(written)} job(s) to {DEFAULT_MARKDOWN} "
        f"(skipped {len(verified) - len(written)} duplicate(s)).",
        file=sys.stdout,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
