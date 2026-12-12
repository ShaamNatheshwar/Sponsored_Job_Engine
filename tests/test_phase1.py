"""Phase 1 test suite.

Run the offline tests with::

    python -m unittest discover -s tests -v

The live MCP test is opt-in because every JobDataLake call is billed::

    RUN_LIVE_TESTS=1 python -m unittest tests.test_phase1 -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import main as country_engine  # noqa: E402
from src.env_loader import parse_env_file  # noqa: E402
from src.jobdatalake import (  # noqa: E402
    JOBDATALAKE_API_KEY_ENV,
    JOBDATALAKE_MCP_URL,
    build_mcp_client,
    parse_job_details,
    parse_search_results,
)
from src.roles import (  # noqa: E402
    CANDIDATE_STACK,
    ExperienceFit,
    InvalidRoleChoiceError,
    ROLES,
    match_stack,
    parse_required_experience,
    parse_role_choice,
)
from src.search import SearchPlan, save_verified_jobs  # noqa: E402
from src.sponsorship import (  # noqa: E402
    EvidenceType,
    RegisterEvidence,
    SponsorshipStatus,
    classify_sponsorship,
)

SAMPLE_SEARCH_OUTPUT = """Found 625 jobs (showing 2):

1. **Senior Platform Engineer (DevEx) (m/f/d)** at Redcare Pharmacy
   Berlin, BE, de | hybrid | Not disclosed
   Skills: Kubernetes, Terraform, Go, Python, GitHub Actions, DevOps
   Apply: https://jobs.example.invalid/redcare/744000165936280
   ID: redcare-senior-platform-engineer-ed7s5

2. **Senior Cloud Software Engineer SOCEUR** at CACI International
   International - Germany | on_site | $116k - $254k
   Skills: Python, Bash, Docker, Kubernetes, Jenkins
   Apply: https://search.example.invalid/caci/1443154919922
   ID: caci-senior-cloud-software-engineer-zonp0
"""

SAMPLE_JOB_OUTPUT = """**Senior Platform Engineer (DevEx) (m/f/d)** at Redcare Pharmacy

Location: Berlin, BE, de
Salary: Not disclosed
Seniority: Senior
Skills: Kubernetes, Terraform, Go, Python, GitHub Actions
Type: full_time
Apply: https://jobs.example.invalid/redcare/744000165936280

---

<h1>Senior Platform Engineer</h1><p>We offer visa sponsorship for this role and support relocation to Berlin.</p><ul><li>5+ years of experience with Kubernetes</li></ul>
"""


# --------------------------------------------------------------------------- #
# Country selection (existing engine must keep working)
# --------------------------------------------------------------------------- #


class CountrySelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = country_engine.load_catalog()

    def test_single_country_by_name(self) -> None:
        selected = country_engine.select_single(self.catalog, "germany")
        self.assertEqual([c.code for c in selected], ["DE"])

    def test_single_country_by_iso_code(self) -> None:
        selected = country_engine.select_single(self.catalog, "nl")
        self.assertEqual([c.code for c in selected], ["NL"])

    def test_alias_is_accepted(self) -> None:
        selected = country_engine.select_single(self.catalog, "uk")
        self.assertEqual([c.code for c in selected], ["GB"])

    def test_multiple_countries(self) -> None:
        selected = country_engine.select_multiple(
            self.catalog, "Germany, Netherlands, SG"
        )
        self.assertEqual([c.code for c in selected], ["DE", "NL", "SG"])

    def test_multiple_countries_deduplicates(self) -> None:
        selected = country_engine.select_multiple(self.catalog, "Germany, DE, de")
        self.assertEqual([c.code for c in selected], ["DE"])

    def test_excluded_country_is_rejected(self) -> None:
        with self.assertRaises(country_engine.ExcludedCountryError):
            country_engine.select_single(self.catalog, "India")

    def test_unknown_country_is_rejected(self) -> None:
        with self.assertRaises(country_engine.UnknownCountryError):
            country_engine.select_single(self.catalog, "Atlantis")

    def test_invalid_multi_selection_is_rejected(self) -> None:
        with self.assertRaises(country_engine.InvalidSelectionError):
            country_engine.select_multiple(self.catalog, "Germany, Atlantis")

    def test_empty_selection_is_rejected(self) -> None:
        with self.assertRaises(country_engine.EmptySelectionError):
            country_engine.select_single(self.catalog, "   ")

    def test_all_supported_excludes_excluded_countries(self) -> None:
        codes = {c.code for c in country_engine.select_all(self.catalog)}
        self.assertIn("DE", codes)
        self.assertNotIn("IN", codes)
        self.assertNotIn("CN", codes)

    def test_invalid_menu_choice(self) -> None:
        with self.assertRaises(country_engine.InvalidMenuChoiceError):
            country_engine.parse_menu_choice("9")

    def test_menu_choice_is_validated(self) -> None:
        self.assertEqual(country_engine.parse_menu_choice("3"), "3")


# --------------------------------------------------------------------------- #
# Role selection
# --------------------------------------------------------------------------- #


class RoleSelectionTests(unittest.TestCase):
    def test_single_role_by_number(self) -> None:
        roles = parse_role_choice("1")
        self.assertEqual([r.label for r in roles], ["DevOps Engineer"])

    def test_all_four_roles(self) -> None:
        roles = parse_role_choice("5")
        self.assertEqual(len(roles), 4)
        self.assertEqual([r.key for r in roles], ["devops", "cloud", "sre", "platform"])

    def test_multiple_roles(self) -> None:
        roles = parse_role_choice("1,3")
        self.assertEqual([r.key for r in roles], ["devops", "sre"])

    def test_role_by_label_and_key(self) -> None:
        self.assertEqual(parse_role_choice("Site Reliability Engineer")[0].key, "sre")
        self.assertEqual(parse_role_choice("platform")[0].key, "platform")

    def test_duplicate_roles_are_removed(self) -> None:
        roles = parse_role_choice("1,1,devops")
        self.assertEqual(len(roles), 1)

    def test_invalid_role_is_rejected(self) -> None:
        with self.assertRaises(InvalidRoleChoiceError):
            parse_role_choice("9")

    def test_empty_role_is_rejected(self) -> None:
        with self.assertRaises(InvalidRoleChoiceError):
            parse_role_choice("   ")


# --------------------------------------------------------------------------- #
# Stack matching and experience
# --------------------------------------------------------------------------- #


class StackMatchTests(unittest.TestCase):
    def test_matching_skills(self) -> None:
        text = "You will use Kubernetes, Terraform and AWS with Python."
        matched = match_stack(text)
        self.assertEqual(
            set(matched.matched), {"Kubernetes", "Terraform", "AWS", "Python"}
        )
        self.assertEqual(matched.total, len(CANDIDATE_STACK))

    def test_word_boundaries_are_respected(self) -> None:
        self.assertEqual(match_stack("AWSome and Pythons").matched, ())

    def test_no_match(self) -> None:
        self.assertEqual(match_stack("Marketing role, no tech.").matched, ())

    def test_multi_word_skill(self) -> None:
        self.assertIn("GitHub Actions", match_stack("CI built with GitHub Actions").matched)

    def test_eks_is_distinct_from_aws(self) -> None:
        matched = match_stack("Runs on EKS")
        self.assertIn("EKS", matched.matched)
        self.assertNotIn("AWS", matched.matched)


class ExperienceTests(unittest.TestCase):
    def test_years_near_experience(self) -> None:
        requirement = parse_required_experience("We need 5+ years of experience.")
        self.assertEqual(requirement.min_years, 5)
        self.assertEqual(requirement.fit, ExperienceFit.STRETCH)

    def test_three_years_is_a_good_fit(self) -> None:
        requirement = parse_required_experience("3+ years of experience in DevOps")
        self.assertEqual(requirement.min_years, 3)
        self.assertEqual(requirement.fit, ExperienceFit.GOOD)

    def test_many_years_is_a_mismatch(self) -> None:
        requirement = parse_required_experience("8 years of experience required")
        self.assertEqual(requirement.fit, ExperienceFit.MISMATCH)

    def test_range(self) -> None:
        requirement = parse_required_experience("3-5 years of experience")
        self.assertEqual(requirement.min_years, 3)
        self.assertEqual(requirement.max_years, 5)
        self.assertEqual(requirement.fit, ExperienceFit.GOOD)

    def test_seniority_fallback(self) -> None:
        requirement = parse_required_experience("", seniority="Senior")
        self.assertEqual(requirement.fit, ExperienceFit.STRETCH)

    def test_company_history_is_not_a_requirement(self) -> None:
        requirement = parse_required_experience("Founded 20 years ago we build tools")
        self.assertIsNone(requirement.min_years)
        self.assertEqual(requirement.fit, ExperienceFit.UNKNOWN)

    def test_multiple_seniority_levels_take_the_least_demanding(self) -> None:
        requirement = parse_required_experience("", seniority="Mid Level, Senior")
        self.assertEqual(requirement.seniority, "Mid Level")
        self.assertEqual(requirement.fit, ExperienceFit.GOOD)

    def test_seniority_comes_from_the_title(self) -> None:
        requirement = parse_required_experience(
            "You will mentor junior engineers on the team.",
            title="Senior Platform Engineer",
        )
        self.assertEqual(requirement.seniority, "Senior")
        self.assertEqual(requirement.fit, ExperienceFit.STRETCH)


# --------------------------------------------------------------------------- #
# Sponsorship classification
# --------------------------------------------------------------------------- #


class SponsorshipTests(unittest.TestCase):
    def test_explicit_sponsorship_is_verified(self) -> None:
        finding = classify_sponsorship("We offer visa sponsorship for this role.")
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.VACANCY_SPONSORSHIP)

    def test_relocation_support_is_verified(self) -> None:
        finding = classify_sponsorship("We offer relocation support to Berlin.")
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)

    def test_refusal_is_not_eligible(self) -> None:
        finding = classify_sponsorship("Unfortunately we are unable to sponsor visas.")
        self.assertIs(finding.status, SponsorshipStatus.NOT_ELIGIBLE)

    def test_existing_authorization_is_not_eligible(self) -> None:
        finding = classify_sponsorship(
            "You must have the right to work in the UK before applying."
        )
        self.assertIs(finding.status, SponsorshipStatus.NOT_ELIGIBLE)

    def test_no_evidence_is_unverified(self) -> None:
        finding = classify_sponsorship("We build payment infrastructure.")
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)
        self.assertEqual(finding.evidence, "")

    def test_register_eligibility_is_labelled_separately(self) -> None:
        finding = classify_sponsorship(
            "Nothing about visas here.",
            register=RegisterEvidence(True, "UK licensed sponsor list", "ACME-00123"),
        )
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.REGISTER_ELIGIBILITY)
        self.assertIn("eligibility", finding.detail.lower())

    def test_vacancy_evidence_wins_over_register(self) -> None:
        finding = classify_sponsorship(
            "We sponsor skilled worker visas.",
            register=RegisterEvidence(True, "UK licensed sponsor list"),
        )
        self.assertIs(finding.evidence_type, EvidenceType.VACANCY_SPONSORSHIP)


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


class ParsingTests(unittest.TestCase):
    def test_search_output_is_parsed(self) -> None:
        listings = parse_search_results(SAMPLE_SEARCH_OUTPUT)
        self.assertEqual(len(listings), 2)
        first = listings[0]
        self.assertEqual(first.title, "Senior Platform Engineer (DevEx) (m/f/d)")
        self.assertEqual(first.company, "Redcare Pharmacy")
        self.assertEqual(first.location, "Berlin, BE, de")
        self.assertEqual(first.remote_type, "hybrid")
        self.assertEqual(first.salary, "Not disclosed")
        self.assertIn("Kubernetes", first.skills)
        self.assertEqual(
            first.apply_url, "https://jobs.example.invalid/redcare/744000165936280"
        )
        self.assertEqual(first.job_id, "redcare-senior-platform-engineer-ed7s5")

    def test_job_details_are_parsed(self) -> None:
        listing = parse_job_details(SAMPLE_JOB_OUTPUT)
        self.assertIsNotNone(listing)
        assert listing is not None
        self.assertEqual(listing.company, "Redcare Pharmacy")
        self.assertEqual(listing.seniority, "Senior")
        self.assertEqual(listing.employment_type, "full_time")
        self.assertIn("visa sponsorship", listing.description_text.lower())
        self.assertNotIn("<h1>", listing.description_text)

    def test_empty_input_is_handled(self) -> None:
        self.assertEqual(parse_search_results(""), [])
        self.assertIsNone(parse_job_details(""))


# --------------------------------------------------------------------------- #
# Persistence
# --------------------------------------------------------------------------- #


class PersistenceTests(unittest.TestCase):
    def _build_outcome(self):
        from src.jobdatalake import JobListing
        from src.roles import StackMatch
        from src.search import AnalysedJob
        from src.sponsorship import SponsorshipFinding

        def job(url: str, status: SponsorshipStatus) -> AnalysedJob:
            listing = JobListing(
                job_id=url.rsplit("/", 1)[-1],
                title="Platform Engineer",
                company="Example GmbH",
                location="Berlin, DE",
                skills=("Kubernetes", "Terraform"),
                apply_url=url,
                matched_roles=["Platform Engineer"],
                matched_countries=["DE"],
            )
            return AnalysedJob(
                listing=listing,
                stack=StackMatch(matched=("Kubernetes", "Terraform"), total=11),
                experience=parse_required_experience("3+ years of experience"),
                sponsorship=SponsorshipFinding(
                    status=status,
                    evidence_type=(
                        EvidenceType.VACANCY_SPONSORSHIP
                        if status is SponsorshipStatus.VERIFIED
                        else EvidenceType.NONE
                    ),
                    evidence="We offer visa sponsorship."
                    if status is SponsorshipStatus.VERIFIED
                    else "",
                ),
                country="Germany (DE)",
            )

        from src.search import SearchOutcome

        outcome = SearchOutcome()
        outcome.jobs = [
            job("https://jobs.example.invalid/a/1", SponsorshipStatus.VERIFIED),
            job("https://jobs.example.invalid/a/2", SponsorshipStatus.UNVERIFIED),
            job("https://jobs.example.invalid/a/3", SponsorshipStatus.NOT_ELIGIBLE),
        ]
        return outcome

    def test_only_verified_jobs_are_saved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            markdown = Path(tmp) / "sponsored_jobs.md"
            index = Path(tmp) / "index.json"
            written = save_verified_jobs(
                self._build_outcome(), markdown_path=markdown, index_path=index
            )
            self.assertEqual(len(written), 1)
            content = markdown.read_text(encoding="utf-8")
            self.assertIn("Example GmbH", content)
            self.assertEqual(content.count("https://jobs.example.invalid/a/"), 1)
            self.assertIn("VACANCY_SPONSORSHIP_CONFIRMED", content)

    def test_duplicates_are_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            markdown = Path(tmp) / "sponsored_jobs.md"
            index = Path(tmp) / "index.json"
            outcome = self._build_outcome()
            save_verified_jobs(outcome, markdown_path=markdown, index_path=index)
            again = save_verified_jobs(outcome, markdown_path=markdown, index_path=index)
            self.assertEqual(again, [])
            content = markdown.read_text(encoding="utf-8")
            self.assertEqual(content.count("Example GmbH"), 1)

    def test_index_sidecar_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            markdown = Path(tmp) / "sponsored_jobs.md"
            index = Path(tmp) / "index.json"
            save_verified_jobs(self._build_outcome(), markdown_path=markdown, index_path=index)
            payload = json.loads(index.read_text(encoding="utf-8"))
            self.assertEqual(len(payload["jobs"]), 1)
            self.assertEqual(payload["jobs"][0]["job_id"], "1")


# --------------------------------------------------------------------------- #
# Environment handling
# --------------------------------------------------------------------------- #


class EnvLoaderTests(unittest.TestCase):
    def test_env_file_is_parsed_without_executing_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "# comment\n"
                "export KEY='quoted value'\n"
                "OTHER=value # trailing comment\n"
                "not a pair\n",
                encoding="utf-8",
            )
            values = parse_env_file(path)
            self.assertEqual(values["KEY"], "quoted value")
            self.assertEqual(values["OTHER"], "value")
            self.assertNotIn("not a pair", values)

    def test_missing_env_file_is_not_an_error(self) -> None:
        self.assertEqual(parse_env_file("/nonexistent/.env"), {})


# --------------------------------------------------------------------------- #
# Live MCP integration (opt-in - every call is billed)
# --------------------------------------------------------------------------- #


@unittest.skipUnless(
    os.environ.get("RUN_LIVE_TESTS") == "1",
    "set RUN_LIVE_TESTS=1 to run the billed JobDataLake MCP test",
)
class LiveMcpTests(unittest.TestCase):
    def test_search_and_get_job(self) -> None:
        from src.env_loader import load_env, require_secret
        from src.jobdatalake import JobDataLakeClient

        load_env()
        key = require_secret(JOBDATALAKE_API_KEY_ENV)
        mcp = build_mcp_client(key, url=JOBDATALAKE_MCP_URL)
        try:
            mcp.connect()
            names = {tool["name"] for tool in mcp.list_tools()}
            self.assertIn("search_jobs", names)
            self.assertIn("get_job", names)

            client = JobDataLakeClient(mcp)
            listings = client.search_jobs(query="DevOps Engineer", countries="DE", per_page=1)
            self.assertTrue(listings, "expected at least one job for DE")
            self.assertTrue(listings[0].job_id)
        finally:
            mcp.close()


if __name__ == "__main__":
    unittest.main()
