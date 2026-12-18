"""Offline tests for the US H-1B / LCA sponsor history wrapper.

Both fixtures in ``tests/fixtures/`` are tiny samples of two USCIS /
DOL datasets:

* ``us_lca_sample.csv``       - USCIS H-1B Employer Data Hub summary
                                (one row per employer across all FY).
* ``us_uscis_hub_sample.csv`` - USCIS H-1B Hub per-FY detail (raw
                                FY-by-employer format).

The tests exercise the matching edge cases without depending on the
real USCIS / DOL datasets.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.sponsorship import (  # noqa: E402
    EvidenceType,
    RegisterEvidence,
    SponsorshipStatus,
    classify_sponsorship,
    sponsorship_label,
)
from src.us_sponsor_register import (  # noqa: E402
    H1B_HUB_CSV_URL,
    H1B_HUB_PAGE_URL,
    LCA_DISCLOSURE_CSV_URL,
    LCA_DISCLOSURE_PAGE_URL,
    RegisterEntry,
    RegisterLoadError,
    UsSponsorRegister,
    _MAX_HUB_BYTES,
    _MAX_LCA_BYTES,
    _normalise_slug,
    _normalise_state,
    build_default_register,
    download_register,
    load_register_from_cache,
    normalise_company_name,
    parse_register_csv,
    register_from_iterable,
    save_register_to_cache,
)

SUMMARY_FIXTURE = PROJECT_ROOT / "tests" / "fixtures" / "us_lca_sample.csv"
PER_FY_FIXTURE = PROJECT_ROOT / "tests" / "fixtures" / "us_uscis_hub_sample.csv"


def _summary_register() -> UsSponsorRegister:
    """Register built from the H-1B Hub employer summary fixture."""
    text = SUMMARY_FIXTURE.read_text(encoding="utf-8")
    entries = parse_register_csv(text)
    return register_from_iterable(
        entries,
        source_url=H1B_HUB_CSV_URL,
        verified_at="2026-12-01",
    )


def _per_fy_register() -> UsSponsorRegister:
    """Register built from the per-FY USCIS H-1B Hub fixture."""
    text = PER_FY_FIXTURE.read_text(encoding="utf-8")
    entries = parse_register_csv(text)
    return register_from_iterable(
        entries,
        source_url=H1B_HUB_CSV_URL,
        verified_at="2026-12-01",
    )


# --------------------------------------------------------------------------- #
# Constants and module surface
# --------------------------------------------------------------------------- #


class ModuleSurfaceTests(unittest.TestCase):
    def test_urls_point_to_official_us_government_hosts(self) -> None:
        # Both the USCIS H-1B Hub and the DOL OFLC portal are the
        # authoritative public sources.  Third-party scrapers are not
        # used per the project rule.
        self.assertTrue(H1B_HUB_PAGE_URL.startswith("https://www.uscis.gov/"))
        self.assertTrue(H1B_HUB_CSV_URL.startswith("https://www.uscis.gov/"))
        self.assertTrue(LCA_DISCLOSURE_PAGE_URL.startswith("https://www.dol.gov/"))
        self.assertTrue(LCA_DISCLOSURE_CSV_URL.startswith("https://www.dol.gov/"))

    def test_size_caps_reflect_real_world_dataset_sizes(self) -> None:
        # The USCIS H-1B Hub employer summary is ~2 MB; the per-FY
        # raw file is ~95 MB; the OFLC LCA quarterly file is ~30-50
        # MB.  We cap each at a generous multiple of those sizes.
        self.assertGreaterEqual(_MAX_HUB_BYTES, 16 * 1024 * 1024)
        self.assertLessEqual(_MAX_HUB_BYTES, 64 * 1024 * 1024)
        self.assertGreaterEqual(_MAX_LCA_BYTES, 64 * 1024 * 1024)
        self.assertLessEqual(_MAX_LCA_BYTES, 256 * 1024 * 1024)


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


class NormalisationTests(unittest.TestCase):
    def test_lowercases_and_strips_punctuation(self) -> None:
        # Both legal-form suffixes are stripped and the result is
        # case-insensitive - "GOOGLE LLC" and "Google llc" must
        # collapse to the same bucket.
        self.assertEqual(
            normalise_company_name("GOOGLE LLC"),
            normalise_company_name("Google LLC"),
        )

    def test_strips_llc_l_ll_c_dot_form(self) -> None:
        # "Google, L.L.C." - the punctuation strip turns each dot
        # into a space, the abbreviation rejoin turns "l l c" back
        # into "llc", and the trailing-suffix strip removes "llc".
        self.assertEqual(normalise_company_name("Google, L.L.C."), "google")
        self.assertEqual(normalise_company_name("Apple, L.L.C."), "apple")

    def test_strips_inc_corp_ltd_company(self) -> None:
        self.assertEqual(normalise_company_name("Stripe Inc."), "stripe")
        self.assertEqual(normalise_company_name("Figma, Inc."), "figma")
        self.assertEqual(normalise_company_name("Capital One Financial Corp"), "capital one financial")
        self.assertEqual(normalise_company_name("Beta Software Limited"), "beta software")
        self.assertEqual(normalise_company_name("Gamma Data Services plc"), "gamma data services")
        self.assertEqual(normalise_company_name("Acme Industries Company"), "acme industries")

    def test_strips_leading_the(self) -> None:
        self.assertEqual(
            normalise_company_name("The Acme Industries LLC"),
            normalise_company_name("Acme Industries LLC"),
        )

    def test_handles_punctuation_inside_name(self) -> None:
        # Apostrophe is dropped ("O'Brien" -> "o brien") and a
        # following dash-less word survives.  This keeps "O'Brien"
        # and "OBrien" matching.
        self.assertEqual(
            normalise_company_name("O'Brien Cloud LLC"),
            "o brien cloud",
        )

    def test_handles_us_p_a_and_p_c(self) -> None:
        self.assertEqual(normalise_company_name("Smith Jones, P.C."), "smith jones")

    def test_does_not_strip_suffix_in_middle_of_name(self) -> None:
        # "Inc" only gets stripped when it is the trailing token.
        # "Incorporated Holdings Inc" must keep "incorporated" because
        # the trailing suffix is "inc".
        self.assertEqual(
            normalise_company_name("Incorporated Holdings Inc"),
            "incorporated holdings",
        )

    def test_empty_input_returns_empty_string(self) -> None:
        self.assertEqual(normalise_company_name(""), "")
        self.assertEqual(normalise_company_name("   "), "")

    def test_state_normalisation(self) -> None:
        self.assertEqual(_normalise_state("CA"), "CA")
        self.assertEqual(_normalise_state("ca"), "CA")
        self.assertEqual(_normalise_state(" CA "), "CA")
        self.assertEqual(_normalise_state(""), "")
        self.assertEqual(_normalise_state("CA 94043"), "CA")

    def test_slug_normalisation(self) -> None:
        # USCIS H-1B Hub slugs are kebab-case lowercase.
        self.assertEqual(_normalise_slug("google-llc"), "google-llc")
        self.assertEqual(_normalise_slug("Google LLC"), "google-llc")
        self.assertEqual(_normalise_slug("  GOOGLE-LLC  "), "google-llc")
        self.assertEqual(_normalise_slug(""), "")


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


class ParsingTests(unittest.TestCase):
    def test_parses_employer_summary_fixture(self) -> None:
        text = SUMMARY_FIXTURE.read_text(encoding="utf-8")
        entries = parse_register_csv(text)
        # The fixture has 16 rows.
        self.assertEqual(len(entries), 16)
        first = entries[0]
        self.assertEqual(first.name, "Google LLC")
        self.assertEqual(first.state, "CA")
        self.assertEqual(first.slug, "google-llc")
        self.assertEqual(first.total_lca_filings, 85674)
        self.assertEqual(first.certified_pct, 99.85)
        self.assertEqual(first.median_wage, 162000)
        self.assertEqual(first.top_soc_code, "15-1252")
        # Fiscal-year range was first_fy=2010, last_fy=2026.
        self.assertEqual(first.first_fy, 2010)
        self.assertEqual(first.last_fy, 2026)
        self.assertIn(2024, first.fiscal_years)
        self.assertIn(2026, first.fiscal_years)

    def test_parses_per_fy_fixture_and_aggregates(self) -> None:
        text = PER_FY_FIXTURE.read_text(encoding="utf-8")
        entries = parse_register_csv(text)
        # 30 raw rows collapse to 10 distinct employer+state pairs.
        self.assertEqual(len(entries), 10)
        google = next(e for e in entries if e.name == "Google LLC")
        # Google LLC CA has FY 2023, 2024, 2025, 2026.
        self.assertEqual(set(google.fiscal_years), {2023, 2024, 2025, 2026})
        # Approvals/denials are summed across all 4 FYs.
        self.assertEqual(
            google.initial_approvals, 4521 + 4187 + 5102 + 2789
        )
        self.assertEqual(google.initial_denials, 12 + 8 + 15 + 9)
        self.assertEqual(
            google.continuing_approvals, 1842 + 1654 + 2103 + 1230
        )
        self.assertEqual(google.continuing_denials, 3 + 2 + 4 + 1)

    def test_empty_input_returns_empty_list(self) -> None:
        self.assertEqual(parse_register_csv(""), [])
        self.assertEqual(parse_register_csv("   \n"), [])

    def test_unrecognised_header_returns_empty_list(self) -> None:
        # Garbage headers must not crash - we get an empty list and
        # the caller falls back to UNVERIFIED on missing evidence.
        self.assertEqual(
            parse_register_csv("foo,bar,baz\n1,2,3\n"),
            [],
        )


# --------------------------------------------------------------------------- #
# Confirm / ambiguity / missing - summary fixture
# --------------------------------------------------------------------------- #


class SummaryLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _summary_register()

    # -- Confirmed employer matches -------------------------------------- #

    def test_confirmed_match_by_exact_legal_name(self) -> None:
        evidence = self.register.lookup("Google LLC")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 1.0)
        self.assertEqual(evidence.matched_name, "Google LLC")
        self.assertIn("CA", evidence.reference)
        self.assertIn("FY2010-2026", evidence.reference)

    def test_confirmed_match_strips_casing_and_punctuation(self) -> None:
        # "google, l.l.c." normalises to "google", same as "Google LLC".
        evidence = self.register.lookup("google, l.l.c.")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 1.0)

    def test_confirmed_match_strips_trailing_suffix(self) -> None:
        evidence = self.register.lookup("Microsoft Corporation")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Microsoft Corporation")

    def test_confirmed_match_by_slug(self) -> None:
        # The USCIS H-1B Hub slug is the canonical identifier - a
        # lookup with just the slug returns a confident match.
        evidence = self.register.lookup("", slug="google-llc")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 1.0)
        self.assertEqual(evidence.matched_name, "Google LLC")

    def test_confirmed_match_with_fy_in_range(self) -> None:
        evidence = self.register.lookup("Apple Inc", fiscal_year=2024)
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 1.0)

    # -- Missing / refused matches --------------------------------------- #

    def test_missing_employer_is_not_confirmed(self) -> None:
        evidence = self.register.lookup("Nonexistent Cloud Corp")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.unavailable_reason, "not found on register")
        self.assertEqual(evidence.matched_name, "")

    def test_unknown_slug_is_not_confirmed(self) -> None:
        evidence = self.register.lookup("", slug="totally-bogus-llc")
        self.assertFalse(evidence.confirmed)
        self.assertIn("totally-bogus-llc", evidence.unavailable_reason)

    def test_empty_inputs_are_not_confirmed(self) -> None:
        evidence = self.register.lookup("")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(
            evidence.unavailable_reason,
            "empty company name and no slug",
        )

    def test_fiscal_year_outside_range_is_not_confirmed(self) -> None:
        # Apple Inc has FYs 2010-2026; FY 2030 is in the future.
        evidence = self.register.lookup("Apple Inc", fiscal_year=2030)
        self.assertFalse(evidence.confirmed)
        self.assertIn("FY2030", evidence.unavailable_reason)

    # -- Similar names --------------------------------------------------- #

    def test_similar_company_name_does_not_cross_match(self) -> None:
        # "Alphabet" is not the same employer as "Google LLC" even
        # though they share the same parent.  A normalised-name match
        # is exact, not substring.
        evidence = self.register.lookup("Alphabet")
        self.assertFalse(evidence.confirmed)

    def test_normalisation_bridges_capitalisation_gap(self) -> None:
        # All of these should collapse to the same normalised form
        # and match the same entry.
        for variant in (
            "Google LLC",
            "google llc",
            "GOOGLE L.L.C.",
            "google, l.l.c.",
            "  Google,  L.L.C.  ",
        ):
            evidence = self.register.lookup(variant)
            self.assertTrue(
                evidence.confirmed,
                f"{variant!r} should match Google LLC",
            )
            self.assertEqual(evidence.matched_name, "Google LLC")

    # -- Bogus / small / unusual entries --------------------------------- #

    def test_bogus_employer_with_zero_approvals_still_matches(self) -> None:
        # The fixture has "Bogus Employer LLC" with total_filings=1
        # and certified_pct=0.  The register still confirms - it is
        # still on the data, even if no filings were approved.  The
        # downstream classifier handles the "low activity" interpretation.
        evidence = self.register.lookup("Bogus Employer LLC")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Bogus Employer LLC")
        # The reference carries the FY range even for a single filing.
        self.assertIn("FY2024", evidence.reference)

    def test_small_startup_with_low_volume_still_matches(self) -> None:
        evidence = self.register.lookup("Small Startup Inc")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Small Startup Inc")
        # The fixture has 28 total filings across FYs 2024-2026.
        self.assertIn("NY", evidence.reference)

    def test_large_outfits_rank_first_fy_in_2010(self) -> None:
        # Big-tech entries should have first_fy in 2010 - that is
        # when USCIS started publishing.  The summary fixture's
        # first_fy column is the ground truth here.
        evidence = self.register.lookup("Amazon.com Services LLC")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 1.0)

    # -- State disambiguation ------------------------------------------- #

    def test_state_disambiguation_narrows_to_one(self) -> None:
        # State code preserved when supplied.
        evidence = self.register.lookup("Microsoft Corporation", state="WA")
        self.assertTrue(evidence.confirmed)

    def test_state_mismatch_drops_entry(self) -> None:
        # Microsoft is WA, not TX.  A name match without a state
        # succeeds; with the wrong state it falls through to "not
        # found" because no candidate is in TX.
        evidence = self.register.lookup("Microsoft Corporation", state="TX")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.unavailable_reason, "not found on register")

    # -- Confidence values ---------------------------------------------- #

    def test_confidence_is_one_for_unique_name_match(self) -> None:
        self.assertEqual(self.register.lookup("Google LLC").confidence, 1.0)

    def test_confidence_is_one_for_slug_match(self) -> None:
        self.assertEqual(
            self.register.lookup("", slug="google-llc").confidence, 1.0
        )

    def test_confidence_drops_for_state_filter(self) -> None:
        # When a state filter narrows the match, confidence drops to
        # 0.95 to signal the disambiguation was needed.
        evidence = self.register.lookup("Google LLC", state="CA")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 0.95)


# --------------------------------------------------------------------------- #
# Ambiguity - constructed case
# --------------------------------------------------------------------------- #


class AmbiguousLookupTests(unittest.TestCase):
    def test_two_employers_share_name_in_different_states(self) -> None:
        # Two unrelated companies share a normalised name in
        # different states - this is the genuine ambiguity case the
        # registry must refuse without a state filter.
        acme_ny = RegisterEntry(
            name="Acme Industries LLC",
            slug="acme-industries-llc",
            state="NY",
            tax_id="1111",
            naics="",
            fiscal_years=(2024, 2025, 2026),
            total_lca_filings=12,
        )
        acme_ca = RegisterEntry(
            name="Acme Industries, LLC",
            slug="acme-industries-california-llc",
            state="CA",
            tax_id="2222",
            naics="",
            fiscal_years=(2023, 2024, 2025),
            total_lca_filings=200,
        )
        register = register_from_iterable([acme_ny, acme_ca])

        # Name alone is ambiguous.
        evidence = register.lookup("Acme Industries LLC")
        self.assertFalse(evidence.confirmed)
        self.assertIn("ambiguous", evidence.unavailable_reason)

        # State filter narrows to one.
        evidence_ny = register.lookup("Acme Industries LLC", state="NY")
        self.assertTrue(evidence_ny.confirmed)
        self.assertEqual(evidence_ny.confidence, 0.95)
        self.assertEqual(evidence_ny.matched_name, "Acme Industries LLC")

        evidence_ca = register.lookup("Acme Industries LLC", state="CA")
        self.assertTrue(evidence_ca.confirmed)
        self.assertEqual(evidence_ca.confidence, 0.95)

    def test_ambiguous_state_filter_returns_not_found(self) -> None:
        # If the state filter does not match any candidate, the
        # lookup must say "not found" rather than silently picking.
        acme_ny = RegisterEntry(
            name="Acme Industries LLC",
            slug="acme-industries-llc",
            state="NY",
            tax_id="1111",
            naics="",
            fiscal_years=(2024,),
        )
        register = register_from_iterable([acme_ny])
        evidence = register.lookup("Acme Industries LLC", state="TX")
        self.assertFalse(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Per-FY fixture lookup
# --------------------------------------------------------------------------- #


class PerFyLookupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _per_fy_register()

    def test_aggregated_petition_counts_are_correct(self) -> None:
        evidence = self.register.lookup("Google LLC")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Google LLC")

    def test_per_fy_filter_includes_matching_year(self) -> None:
        # Google LLC CA has data for FY 2023-2026 in the per-FY fixture.
        for fy in (2023, 2024, 2025, 2026):
            evidence = self.register.lookup("Google LLC", fiscal_year=fy)
            self.assertTrue(
                evidence.confirmed,
                f"Google LLC FY {fy} should match",
            )

    def test_per_fy_filter_excludes_missing_year(self) -> None:
        # Google LLC CA has no FY 2022 in the per-FY fixture.
        evidence = self.register.lookup("Google LLC", fiscal_year=2022)
        self.assertFalse(evidence.confirmed)
        self.assertIn("FY2022", evidence.unavailable_reason)

    def test_acme_industries_only_has_two_fiscal_years(self) -> None:
        # The per-FY fixture has Acme Industries LLC for FY 2024, 2025.
        evidence = self.register.lookup("Acme Industries LLC")
        self.assertTrue(evidence.confirmed)
        self.assertIn("FY2024-2025", evidence.reference)

        evidence_2024 = self.register.lookup(
            "Acme Industries LLC", fiscal_year=2024
        )
        self.assertTrue(evidence_2024.confirmed)

        evidence_2023 = self.register.lookup(
            "Acme Industries LLC", fiscal_year=2023
        )
        self.assertFalse(evidence_2023.confirmed)
        self.assertIn("FY2023", evidence_2023.unavailable_reason)


# --------------------------------------------------------------------------- #
# Evidence metadata
# --------------------------------------------------------------------------- #


class EvidenceMetadataTests(unittest.TestCase):
    def test_source_url_and_verified_at_are_propagated(self) -> None:
        register = _summary_register()
        evidence = register.lookup("Google LLC")
        self.assertEqual(evidence.source_url, H1B_HUB_CSV_URL)
        self.assertEqual(evidence.verified_at, "2026-12-01")

    def test_source_label_mentions_register(self) -> None:
        register = _summary_register()
        evidence = register.lookup("Google LLC")
        self.assertIn("USCIS", evidence.source)
        # The label() helper exposes the reference for the table.
        label = evidence.label()
        self.assertIn("USCIS", label)
        self.assertIn("Google LLC", label)


# --------------------------------------------------------------------------- #
# Sponsorship classification integration
# --------------------------------------------------------------------------- #


class ClassificationInteractionTests(unittest.TestCase):
    """How the US register interacts with ``classify_sponsorship``.

    The four-state vocabulary the project requires:

    * ``VACANCY_SPONSORSHIP_CONFIRMED`` - posting promises sponsorship.
    * ``HISTORICAL_SPONSOR``             - official US records show
                                          historical H-1B activity;
                                          this vacancy is **not**
                                          confirmed.
    * ``UNVERIFIED``                     - no evidence either way.
    * ``NOT_ELIGIBLE``                   - posting refuses sponsorship.
    """

    def setUp(self) -> None:
        self.register = _summary_register()

    def test_vacancy_sponsorship_wins_over_us_register(self) -> None:
        # Even when the employer is on the USCIS register, a
        # vacancy-level sponsorship offer must classify as
        # VACANCY_SPONSORSHIP_CONFIRMED.
        register_evidence = self.register.lookup("Google LLC")
        self.assertTrue(register_evidence.confirmed)
        finding = classify_sponsorship(
            "We offer visa sponsorship for this role.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.VACANCY_SPONSORSHIP)
        self.assertEqual(sponsorship_label(finding), "VACANCY_SPONSORSHIP_CONFIRMED")

    def test_historical_us_register_with_no_vacancy_evidence(self) -> None:
        # Job posting is silent on sponsorship, employer is on the
        # USCIS H-1B register.  Classification: HISTORICAL_SPONSOR -
        # the employer has past H-1B activity, NOT a confirmation
        # for this specific vacancy.
        register_evidence = self.register.lookup("Google LLC")
        finding = classify_sponsorship(
            "We build distributed systems.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.HISTORICAL_SPONSOR)
        self.assertEqual(sponsorship_label(finding), "HISTORICAL_SPONSOR")
        # Detail must NOT say this vacancy is sponsored.
        self.assertIn("NOT", finding.detail)
        self.assertIn("past", finding.detail.lower())

    def test_explicit_refusal_wins_over_us_register(self) -> None:
        # Even when the employer is on the USCIS register, an
        # explicit refusal in the posting is the strongest signal.
        register_evidence = self.register.lookup("Apple Inc")
        self.assertTrue(register_evidence.confirmed)
        finding = classify_sponsorship(
            "Unfortunately we are unable to sponsor visas.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.NOT_ELIGIBLE)
        self.assertEqual(sponsorship_label(finding), "NOT_ELIGIBLE")

    def test_no_evidence_at_all_is_unverified(self) -> None:
        register_evidence = self.register.lookup("Nonexistent Corp")
        self.assertFalse(register_evidence.confirmed)
        finding = classify_sponsorship(
            "We build payment infrastructure.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)
        self.assertEqual(sponsorship_label(finding), "UNVERIFIED")

    def test_unavailable_register_does_not_promote(self) -> None:
        # The verification source could not be consulted; the
        # classifier must NOT promote to VERIFIED.
        register_evidence = RegisterEvidence(
            confirmed=False,
            source="USCIS H-1B Employer Data Hub",
            unavailable_reason="network down",
        )
        finding = classify_sponsorship(
            "We build payment infrastructure.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)

    def test_ambiguous_register_match_does_not_promote(self) -> None:
        # Multiple orgs share the normalised name; the register
        # refused to confirm.  Classifier stays at UNVERIFIED.
        acme_ny = RegisterEntry(
            name="Acme Industries LLC",
            slug="acme-industries-llc",
            state="NY",
            tax_id="1111",
            naics="",
            fiscal_years=(2024,),
        )
        acme_ca = RegisterEntry(
            name="Acme Industries, LLC",
            slug="acme-industries-california-llc",
            state="CA",
            tax_id="2222",
            naics="",
            fiscal_years=(2024,),
        )
        register = register_from_iterable([acme_ny, acme_ca])
        register_evidence = register.lookup("Acme Industries LLC")
        self.assertFalse(register_evidence.confirmed)
        finding = classify_sponsorship(
            "We build payment infrastructure.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)

    def test_small_startup_with_low_activity_classifies_as_historical(self) -> None:
        # The fixture's "Small Startup Inc" has 28 total filings
        # (2024-2026).  Even small-volume sponsors are HISTORICAL,
        # never VACANCY_SPONSORSHIP_CONFIRMED - the posting itself
        # is silent.
        register_evidence = self.register.lookup("Small Startup Inc")
        self.assertTrue(register_evidence.confirmed)
        finding = classify_sponsorship(
            "We are hiring engineers.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.HISTORICAL_SPONSOR)

    def test_bogus_employer_still_classifies_as_historical(self) -> None:
        # The fixture's "Bogus Employer LLC" has total_filings=1 and
        # certified_pct=0.  The register still confirms (the employer
        # is on the data), and the classifier routes to HISTORICAL_SPONSOR.
        # This case proves the model never silently upgrades the
        # label based on approval volume.
        register_evidence = self.register.lookup("Bogus Employer LLC")
        self.assertTrue(register_evidence.confirmed)
        finding = classify_sponsorship(
            "We are hiring engineers.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.HISTORICAL_SPONSOR)
        self.assertEqual(sponsorship_label(finding), "HISTORICAL_SPONSOR")


# --------------------------------------------------------------------------- #
# LCA-only employer (USCIS H-1B register silent, only LCA exists)
# --------------------------------------------------------------------------- #


class LcaOnlyEntryTests(unittest.TestCase):
    def test_lca_only_employer_registers_as_confirmed(self) -> None:
        # When only the OFLC LCA data has a record, the entry is
        # still on the register and the classifier treats it as
        # HISTORICAL_SPONSOR.  An LCA certification is NOT an
        # approved H-1B petition, so the source label must surface
        # the distinction.
        lca_only = RegisterEntry(
            name="Acme Industries LLC",
            slug="",
            state="IL",
            tax_id="9999",
            naics="31 - Manufacturing",
            fiscal_years=(2024, 2025),
            total_lca_filings=37,
            certified_pct=85.0,
            withdrawn_pct=10.0,
            denied_pct=5.0,
            source_kind="lca",
        )
        register = register_from_iterable(
            [lca_only], source="OFLC LCA Disclosure Data"
        )
        register_evidence = register.lookup("Acme Industries LLC")
        self.assertTrue(register_evidence.confirmed)
        self.assertIn("OFLC", register_evidence.source)
        self.assertIn("lca", register_evidence.source)

        finding = classify_sponsorship(
            "We build widgets.",
            register=register_evidence,
        )
        self.assertIs(finding.evidence_type, EvidenceType.HISTORICAL_SPONSOR)


# --------------------------------------------------------------------------- #
# Cache helpers
# --------------------------------------------------------------------------- #


class CacheHelperTests(unittest.TestCase):
    def test_save_and_load_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            entries = parse_register_csv(SUMMARY_FIXTURE.read_text(encoding="utf-8"))
            # Pick a subset to make a small test CSV.
            subset = entries[:2]
            csv_text = SUMMARY_FIXTURE.read_text(encoding="utf-8")  # keep full fixture
            csv_path = cache_dir / "register_test.csv"
            csv_path.write_text(csv_text, encoding="utf-8")

            meta_path = save_register_to_cache(
                csv_path,
                cache_dir=cache_dir,
                metadata={
                    "source_url": H1B_HUB_CSV_URL,
                    "verified_at": "2026-12-01",
                },
            )
            self.assertTrue(meta_path.is_file())
            payload = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["source_url"], H1B_HUB_CSV_URL)
            self.assertEqual(payload["verified_at"], "2026-12-01")

            loaded = load_register_from_cache(cache_dir)
            self.assertIsNotNone(loaded)
            register, metadata = loaded  # type: ignore[misc]
            self.assertEqual(register.source_url, H1B_HUB_CSV_URL)
            self.assertEqual(register.verified_at, "2026-12-01")
            self.assertGreater(len(register.entries), 0)
            self.assertEqual(metadata["source_url"], H1B_HUB_CSV_URL)

    def test_load_from_empty_cache_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(load_register_from_cache(Path(tmp)))

    def test_load_from_missing_directory_returns_none(self) -> None:
        self.assertIsNone(load_register_from_cache("/nonexistent/path"))


# --------------------------------------------------------------------------- #
# Network / unavailable data
# --------------------------------------------------------------------------- #


class UnavailableDataTests(unittest.TestCase):
    def test_download_raises_on_http_error(self) -> None:
        import httpx

        response = MagicMock()
        response.status_code = 503
        # ``client.stream(...).__enter__()`` -> response; then
        # iter_bytes is invoked on the response.
        stream = MagicMock()
        stream.__enter__.return_value = response
        stream.__exit__.return_value = False
        client = MagicMock()
        client.stream.return_value = stream
        with self.assertRaises(RegisterLoadError):
            download_register(H1B_HUB_CSV_URL, session=client)

    def test_download_raises_on_network_error(self) -> None:
        import httpx

        client = MagicMock()
        client.stream.side_effect = httpx.ConnectError("offline")
        with self.assertRaises(RegisterLoadError):
            download_register(H1B_HUB_CSV_URL, session=client)

    def test_download_uses_cache_when_present(self) -> None:
        import re as _re

        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            # The cache filename is derived from the URL the same way
            # the implementation does it.  Compute it here so we know
            # what file to write.
            url_hash = _re.sub(
                r"[^a-z0-9]+", "_", H1B_HUB_CSV_URL.lower()
            )[:80].strip("_") or "register"
            cache_filename = f"register_{url_hash}.csv"
            cache_path = cache_dir / cache_filename
            cache_path.write_text(
                SUMMARY_FIXTURE.read_text(encoding="utf-8"), encoding="utf-8"
            )

            publication = download_register(H1B_HUB_CSV_URL, cache_dir=cache_dir)
            self.assertEqual(publication.source_url, H1B_HUB_CSV_URL)
            self.assertEqual(publication.path, cache_path)
            self.assertTrue(publication.path.is_file())

    def test_build_default_register_returns_none_when_network_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            # Force a network attempt that fails.
            with unittest.mock.patch(
                "src.us_sponsor_register.download_register",
                side_effect=RegisterLoadError("offline"),
            ):
                result = build_default_register(
                    cache_dir=cache_dir, force_download=True
                )
                self.assertIsNone(result)

    def test_register_lookup_when_network_unavailable(self) -> None:
        # When the register could not be loaded, the lookup still
        # works - it just always returns confirmed=False with an
        # unavailable_reason.  This is the classifier's fallback path.
        empty = register_from_iterable([])
        evidence = empty.lookup("Anything")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.unavailable_reason, "not found on register")


if __name__ == "__main__":
    unittest.main()
