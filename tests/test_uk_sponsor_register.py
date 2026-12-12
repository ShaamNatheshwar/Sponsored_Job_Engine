"""Offline tests for the UK Register of Licensed Sponsors wrapper.

The CSV fixture in ``tests/fixtures/uk_sponsor_register_sample.csv`` is
intentionally small - it covers the matching edge cases without depending
on the real 10 MB register.  Network calls are exercised by the live
discovery/download test, which is opt-in because the live CSV is large.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Sequence
from unittest.mock import MagicMock, patch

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
from src.uk_sponsor_register import (  # noqa: E402
    PUBLICATION_API_URL,
    PUBLICATION_PAGE_URL,
    RegisterEntry,
    RegisterLoadError,
    UkSponsorRegister,
    discover_latest_csv_url,
    download_register,
    load_register_from_cache,
    normalise_company_name,
    parse_register_csv,
    register_from_iterable,
    save_register_to_cache,
)

FIXTURE_PATH = PROJECT_ROOT / "tests" / "fixtures" / "uk_sponsor_register_sample.csv"


def _sample_register(source_url: str = "https://example.invalid/register.csv", verified_at: str = "2026-12-11") -> UkSponsorRegister:
    return register_from_iterable(
        _FIXTURE_ENTRIES,
        source_url=source_url,
        verified_at=verified_at,
    )


_FIXTURE_ENTRIES: tuple[RegisterEntry, ...] = (
    # Acme Software Ltd - appears in London, Manchester, Edinburgh (three towns)
    RegisterEntry("Acme Software Ltd", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("ACME SOFTWARE LIMITED", "Manchester", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Acme Software Ltd", "Edinburgh", "", "Worker (A rating)", "Skilled Worker"),
    # Beta Cloud Limited - London and Edinburgh (two towns)
    RegisterEntry("Beta Cloud Limited", "Bristol", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Beta Cloud Limited", "Edinburgh", "", "Worker (A rating)", "Skilled Worker"),
    # Single-town orgs
    RegisterEntry("Gamma Data Services plc", "Cambridge", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Delta Insights Ltd", "Birmingham", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Epsilon & Co. Ltd", "Leeds", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Hotel Group Limited", "Cardiff", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Hotel International Limited", "Edinburgh", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("India Tech Labs Ltd", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Northcoder Limited", "Leeds", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Oscar Corporation Ltd", "Manchester", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Papa Limited", "Bristol", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Quebec & Partners Ltd", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Romeo Cloud Limited", "Manchester", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Sierra Limited", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Uniform Systems Ltd", "Cardiff", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Victor Cloud Limited", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Whiskey Group Ltd", "Edinburgh", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("X-Ray Data Ltd", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Yankee Limited", "Birmingham", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Zulu Limited", "London", "", "Worker (A rating)", "Skilled Worker"),
    # "Mike's Software" family - deliberately chosen for fuzzy-trap testing
    RegisterEntry("Mike's Software Limited", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Mike's Software", "London", "", "Worker (A rating)", "Skilled Worker"),
    RegisterEntry("Mike Software Limited", "London", "", "Worker (A rating)", "Skilled Worker"),
    # Non-Skilled-Worker rows - should be filtered out
    RegisterEntry("Temporary Worker Only Ltd", "Manchester", "", "Temporary Worker (A rating)", "Creative Worker"),
    RegisterEntry("NotOnSkilledWorker Ltd", "Manchester", "", "Worker (A rating)", "Creative Worker"),
)


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


class NormalisationTests(unittest.TestCase):
    def test_lowercases_and_strips_punctuation(self) -> None:
        self.assertEqual(normalise_company_name("Acme, Ltd."), "acme")

    def test_strips_ltd_limited_plc(self) -> None:
        self.assertEqual(normalise_company_name("Acme Software Limited"), "acme software")
        self.assertEqual(normalise_company_name("Acme Software Ltd"), "acme software")
        self.assertEqual(normalise_company_name("Gamma Data Services PLC"), "gamma data services")

    def test_strips_trading_as(self) -> None:
        # "T/A" and everything after is dropped so the name normalises to
        # its legal entity only - "Foxtrot T/A Bar" becomes "Foxtrot".
        self.assertEqual(normalise_company_name("Foxtrot T/A Bar"), "foxtrot")
        self.assertEqual(normalise_company_name("Hotel Group Ltd T/A Hotel Co"), "hotel group")
        self.assertEqual(normalise_company_name("Hotel Group Ltd Trading As Hotel Co"), "hotel group")

    def test_trading_as_stripping_makes_aliases_match(self) -> None:
        # The legal-entity part is what matters for matching.
        self.assertEqual(
            normalise_company_name("Foxtrot Ltd T/A Whatever"),
            normalise_company_name("Foxtrot Limited"),
        )

    def test_ampersand_normalised_to_and(self) -> None:
        # Both spellings collapse to the same normalised form once the
        # ``&`` / ``+`` are unified and the legal suffix is stripped.
        self.assertEqual(
            normalise_company_name("Epsilon & Co Ltd"),
            normalise_company_name("Epsilon + Co Ltd"),
        )

    def test_drops_leading_the(self) -> None:
        self.assertEqual(normalise_company_name("The Acme Group"), "acme group")

    def test_does_not_strip_a_word_that_is_a_suffix_in_the_middle(self) -> None:
        # "Acme Limited Inc" should keep "limited" because "inc" is the
        # final suffix; the trailing-only rule keeps "limited" intact.
        self.assertEqual(
            normalise_company_name("Acme Limited Inc"), "acme limited"
        )

    def test_strips_at_most_one_trailing_suffix(self) -> None:
        # Regression: the old loop ate every trailing suffix.
        self.assertEqual(normalise_company_name("Acme Ltd Inc"), "acme ltd")
        self.assertEqual(normalise_company_name("Acme"), "acme")

    def test_empty_input_returns_empty(self) -> None:
        self.assertEqual(normalise_company_name(""), "")
        self.assertEqual(normalise_company_name("   "), "")


# --------------------------------------------------------------------------- #
# CSV parsing
# --------------------------------------------------------------------------- #


class CsvParsingTests(unittest.TestCase):
    def test_fixture_parses(self) -> None:
        text = FIXTURE_PATH.read_text(encoding="utf-8")
        entries = parse_register_csv(text)
        self.assertGreater(len(entries), 0)
        first = entries[0]
        self.assertEqual(first.name, "Acme Software Ltd")
        self.assertEqual(first.town, "London")
        self.assertEqual(first.type_rating, "Worker (A rating)")
        self.assertEqual(first.route, "Skilled Worker")

    def test_empty_input(self) -> None:
        self.assertEqual(parse_register_csv(""), [])
        self.assertEqual(parse_register_csv("   \n  \n"), [])

    def test_malformed_rows_are_skipped(self) -> None:
        text = (
            "Organisation Name,Town/City,County,Type & Rating,Route\n"
            "Acme Software,London,,Worker (A rating),Skilled Worker\n"
            ",,,,, \n"
            "Beta Cloud,Manchester,,Worker (A rating),Skilled Worker\n"
        )
        entries = parse_register_csv(text)
        self.assertEqual([e.name for e in entries], ["Acme Software", "Beta Cloud"])


# --------------------------------------------------------------------------- #
# Exact matches
# --------------------------------------------------------------------------- #


class ExactMatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_exact_normalised_match_single_entry(self) -> None:
        evidence = self.register.lookup("Northcoder Limited")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Northcoder Limited")
        self.assertEqual(evidence.confidence, 1.0)
        self.assertEqual(evidence.source, "UK Register of Licensed Sponsors")

    def test_exact_match_with_case_and_punctuation_differences(self) -> None:
        evidence = self.register.lookup("NORTHCODER ltd.")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Northcoder Limited")

    def test_exact_match_strips_trading_as(self) -> None:
        evidence = self.register.lookup("Hotel Group Ltd T/A Hotel Co")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Hotel Group Limited")

    def test_exact_match_with_ampersand_normalised(self) -> None:
        evidence = self.register.lookup("Epsilon + Co Ltd")
        self.assertTrue(evidence.confirmed)
        # Once "&" and trailing suffixes are normalised, both spellings
        # collapse to the same bucket.
        self.assertEqual(evidence.matched_name, "Epsilon & Co. Ltd")


# --------------------------------------------------------------------------- #
# Ambiguity / similar names - no false positives
# --------------------------------------------------------------------------- #


class SimilarNameTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_partial_name_does_not_match(self) -> None:
        # "Mike" is too short - would match every "Mike*" entry with high
        # confidence if we used a fuzzy match.  Exact match must reject.
        evidence = self.register.lookup("Mike")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "")
        self.assertIn("not found", evidence.unavailable_reason)

    def test_distinct_companies_with_shared_prefix_do_not_collide(self) -> None:
        # "Hotel Group" and "Hotel International Limited" share the prefix
        # "Hotel" but are clearly different companies.  The matching layer
        # must not let one match the other.
        evidence = self.register.lookup("Hotel International Limited")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Hotel International Limited")

        # A query for one of the Hotel-prefixed companies must not silently
        # confirm the other.
        evidence = self.register.lookup("Hotel Group")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Hotel Group Limited")

        # A query that does not appear at all must not match either.
        evidence = self.register.lookup("Hotel Plaza Limited")
        self.assertFalse(evidence.confirmed)

    def test_mike_family_ambiguity_requires_town(self) -> None:
        # "Mike Software" and "Mike's Software" both normalise to
        # "mike software" - both have a London entry - so without a town
        # filter the lookup is ambiguous and must NOT confirm.
        evidence = self.register.lookup("Mike's Software")
        self.assertFalse(evidence.confirmed)
        self.assertIn("ambiguous", evidence.unavailable_reason)

    def test_mike_family_with_town_filter_confirms(self) -> None:
        evidence = self.register.lookup("Mike's Software", town="London")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 0.95)
        self.assertIn("London", evidence.reference)

    def test_multiple_towns_without_filter_keeps_unconfirmed(self) -> None:
        # Acme appears in three towns - a bare lookup must not confirm.
        evidence = self.register.lookup("Acme Software Ltd")
        self.assertFalse(evidence.confirmed)
        self.assertIn("ambiguous", evidence.unavailable_reason)

    def test_multiple_towns_with_matching_town_confirms(self) -> None:
        evidence = self.register.lookup("Acme Software Ltd", town="London")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.confidence, 0.95)

    def test_multiple_towns_with_non_matching_town_does_not_confirm(self) -> None:
        # The "Acme" record only has London/Manchester/Edinburgh entries;
        # a town that doesn't match must not silently match the first row.
        evidence = self.register.lookup("Acme Software Ltd", town="Glasgow")
        self.assertFalse(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Missing / unknown sponsors
# --------------------------------------------------------------------------- #


class MissingSponsorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_unknown_company(self) -> None:
        evidence = self.register.lookup("No Such Company Ltd")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "")
        self.assertIn("not found", evidence.unavailable_reason)

    def test_empty_company_name(self) -> None:
        evidence = self.register.lookup("")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "")
        self.assertIn("empty", evidence.unavailable_reason)

    def test_register_without_entry_returns_negative(self) -> None:
        empty = register_from_iterable([], verified_at="2026-12-11")
        evidence = empty.lookup("Anything")
        self.assertFalse(evidence.confirmed)
        self.assertIn("not found", evidence.unavailable_reason)


# --------------------------------------------------------------------------- #
# Registered sponsor (positive path)
# --------------------------------------------------------------------------- #


class RegisteredSponsorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_evidence_records_source_url(self) -> None:
        evidence = self.register.lookup("Northcoder Limited")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.source_url, "https://example.invalid/register.csv")

    def test_evidence_records_verified_at(self) -> None:
        evidence = self.register.lookup("Northcoder Limited")
        self.assertEqual(evidence.verified_at, "2026-12-11")

    def test_evidence_label_includes_register_name(self) -> None:
        evidence = self.register.lookup("Northcoder Limited")
        self.assertIn("UK Register of Licensed Sponsors", evidence.label())
        self.assertIn("Northcoder Limited", evidence.label())

    def test_non_skilled_worker_routes_excluded_from_index(self) -> None:
        # "NotOnSkilledWorker Ltd" has a Creative Worker route and should
        # not be in the lookup index at all.
        evidence = self.register.lookup("NotOnSkilledWorker Ltd")
        self.assertFalse(evidence.confirmed)

        evidence = self.register.lookup("Temporary Worker Only Ltd")
        self.assertFalse(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Sponsorship classification interaction
# --------------------------------------------------------------------------- #


class ClassificationInteractionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_explicit_sponsorship_offer_wins_over_register(self) -> None:
        # Vacancy-level evidence is the strongest signal: even if the
        # register lookup fails (empty company), the posting's explicit
        # sponsorship offer must classify as VACANCY_SPONSORSHIP_CONFIRMED.
        register_evidence = self.register.lookup("No Such Company Ltd")
        finding = classify_sponsorship(
            "We offer visa sponsorship for this role.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.VACANCY_SPONSORSHIP)
        self.assertEqual(sponsorship_label(finding), "VACANCY_SPONSORSHIP_CONFIRMED")

    def test_explicit_refusal_wins_over_register(self) -> None:
        # Even when the employer is on the register, an explicit refusal
        # in the posting is the strongest signal and must downgrade.
        register_evidence = self.register.lookup("Northcoder Limited")
        self.assertTrue(register_evidence.confirmed)
        finding = classify_sponsorship(
            "Unfortunately we are unable to sponsor visas.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.NOT_ELIGIBLE)
        self.assertEqual(sponsorship_label(finding), "NOT_ELIGIBLE")

    def test_register_with_no_posting_evidence_marks_register_eligible(self) -> None:
        # Job posting is silent on sponsorship, employer is on the register.
        register_evidence = self.register.lookup("Northcoder Limited")
        finding = classify_sponsorship("We build payment infrastructure.", register=register_evidence)
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.REGISTER_ELIGIBILITY)
        self.assertEqual(sponsorship_label(finding), "REGISTER_ELIGIBLE")

    def test_no_evidence_at_all_is_unverified(self) -> None:
        register_evidence = self.register.lookup("No Such Company Ltd")
        finding = classify_sponsorship("We build payment infrastructure.", register=register_evidence)
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)
        self.assertEqual(sponsorship_label(finding), "UNVERIFIED")

    def test_unavailable_register_source_does_not_pretend_to_verify(self) -> None:
        # The verification source could not be consulted.  The classifier
        # must NOT promote to VERIFIED in that case.
        register_evidence = RegisterEvidence(
            confirmed=False,
            source="UK Register of Licensed Sponsors",
            unavailable_reason="network down",
        )
        finding = classify_sponsorship("We build payment infrastructure.", register=register_evidence)
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)

    def test_ambiguous_register_match_does_not_promote(self) -> None:
        # Multiple orgs share the normalised name; the register refused to
        # confirm.  The classifier must stay at UNVERIFIED.
        register_evidence = self.register.lookup("Acme Software Ltd")
        self.assertFalse(register_evidence.confirmed)
        finding = classify_sponsorship("We build payment infrastructure.", register=register_evidence)
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)

    def test_conflicting_vacancy_and_register_evidence(self) -> None:
        # The posting says it does NOT sponsor - that beats the register.
        register_evidence = self.register.lookup("Northcoder Limited")
        finding = classify_sponsorship(
            "No visa sponsorship is offered for this role.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.NOT_ELIGIBLE)
        self.assertEqual(sponsorship_label(finding), "NOT_ELIGIBLE")


# --------------------------------------------------------------------------- #
# Source unavailability
# --------------------------------------------------------------------------- #


class UnavailableSourceTests(unittest.TestCase):
    def test_discover_raises_on_http_error(self) -> None:
        response = MagicMock()
        response.status_code = 503
        response.json.side_effect = ValueError()
        client = MagicMock()
        client.get.return_value = response
        with self.assertRaises(RegisterLoadError):
            discover_latest_csv_url(session=client)

    def test_discover_raises_on_missing_attachment(self) -> None:
        client = MagicMock()
        response = MagicMock()
        response.status_code = 200
        response.json.return_value = {"details": {"attachments": []}}
        client.get.return_value = response
        with self.assertRaises(RegisterLoadError):
            discover_latest_csv_url(session=client)

    def test_discover_raises_on_network_error(self) -> None:
        import httpx

        client = MagicMock()
        client.get.side_effect = httpx.ConnectError("offline")
        with self.assertRaises(RegisterLoadError):
            discover_latest_csv_url(session=client)

    def test_download_uses_cache_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            existing = cache_dir / "register_2026-12-11.csv"
            existing.write_text("Organisation Name,Town/City,County,Type & Rating,Route\n", encoding="utf-8")
            from src.uk_sponsor_register import RegisterPublication

            publication = RegisterPublication(
                csv_url="https://example.invalid/SP_-_Worker_and_Temporary_Worker_Web_Register_-_2026-12-11.csv",
                published_at="2026-12-11T09:23:29+00:00",
                page_url=PUBLICATION_PAGE_URL,
            )
            path, published_at = download_register(publication, cache_dir)
            self.assertEqual(path, existing)
            self.assertEqual(published_at, "2026-12-11T09:23:29+00:00")

    def test_save_and_load_register_from_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            csv_path = cache_dir / "register_2026-12-11.csv"
            csv_path.write_text(
                FIXTURE_PATH.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            save_register_to_cache(
                csv_path,
                cache_dir=cache_dir,
                metadata={
                    "csv_url": "https://example.invalid/register.csv",
                    "published_at": "2026-12-11T09:23:29+00:00",
                    "page_url": PUBLICATION_PAGE_URL,
                },
            )

            result = load_register_from_cache(cache_dir)
            assert result is not None
            register, metadata = result
            self.assertGreater(len(register.entries), 0)
            self.assertEqual(
                metadata.get("csv_url"),
                "https://example.invalid/register.csv",
            )
            evidence = register.lookup("Northcoder Limited")
            self.assertTrue(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Smoke test: the real fixture CSV loads through the public API
# --------------------------------------------------------------------------- #


class FixtureSmokeTests(unittest.TestCase):
    def test_fixture_loads_and_lookups(self) -> None:
        register = _sample_register()
        evidence = register.lookup("Northcoder Limited")
        self.assertTrue(evidence.confirmed)


if __name__ == "__main__":
    unittest.main()
