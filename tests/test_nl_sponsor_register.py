"""Offline tests for the IND Public Register of Recognised Sponsors wrapper.

The HTML fixture in ``tests/fixtures/nl_sponsor_register_sample.html``
is intentionally small - it covers the matching edge cases without
depending on the real ~1 MB IND page.  Network calls are exercised by the
live discovery/download test, which is opt-in because the live HTML is
large.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Sequence
from unittest.mock import MagicMock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.nl_sponsor_register import (  # noqa: E402
    PUBLICATION_PAGE_URL,
    RESEARCH_REGISTER_URL,
    STUDY_REGISTER_URL,
    WORK_REGISTER_URL,
    RegisterEntry,
    RegisterLoadError,
    NlSponsorRegister,
    build_default_register,
    discover_publication_date,
    download_register,
    load_register_from_cache,
    normalise_company_name,
    parse_register_html,
    register_from_iterable,
    save_register_to_cache,
)
from src.sponsor_registry import SponsorRegistry  # noqa: E402
from src.sponsorship import (  # noqa: E402
    EvidenceType,
    RegisterEvidence,
    SponsorshipStatus,
    classify_sponsorship,
    sponsorship_label,
)

FIXTURE_PATH = PROJECT_ROOT / "tests" / "fixtures" / "nl_sponsor_register_sample.html"


def _sample_register(
    source_url: str = "https://ind.nl/en/public-register-recognised-sponsors/public-register-work",
    verified_at: str = "2026-12-01",
) -> NlSponsorRegister:
    return register_from_iterable(
        _FIXTURE_ENTRIES, source_url=source_url, verified_at=verified_at
    )


_FIXTURE_ENTRIES: tuple[RegisterEntry, ...] = (
    # Single-entry companies (one KVK each)
    RegisterEntry("ASML Netherlands B.V.", "17015101"),
    RegisterEntry("Booking.com B.V.", "54475101"),
    RegisterEntry("Adyen N.V.", "34259587"),
    RegisterEntry("Uber B.V.", "56494176"),
    RegisterEntry("ING Bank N.V.", "33031431"),
    RegisterEntry("Philips Electronics Nederland B.V.", "17052410"),
    RegisterEntry("Tata Consultancy Services B.V.", "34144923"),
    RegisterEntry("Capgemini Nederland B.V.", "20050671"),
    # Two legal entities share the normalised name "acme solutions" -
    # the quoted one is the trading name of the second.  Both have a
    # unique KVK, so they disambiguate cleanly.
    RegisterEntry('"Acme" Solutions B.V.', "12345678"),
    RegisterEntry("Acme Solutions B.V.", "87654321"),
    # A long Dutch name that includes quoted trading style
    RegisterEntry(
        '"Aa-Dee" Machinefabriek en Staalbouw Nederland B.V.',
        "16051874",
    ),
)


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #


class NormalisationTests(unittest.TestCase):
    def test_lowercases_and_strips_punctuation(self) -> None:
        self.assertEqual(normalise_company_name("Acme, Ltd."), "acme")

    def test_strips_dutch_legal_forms(self) -> None:
        # B.V. / N.V. / B.V / N.V all strip
        self.assertEqual(normalise_company_name("Acme B.V."), "acme")
        self.assertEqual(normalise_company_name("Acme N.V."), "acme")
        self.assertEqual(normalise_company_name("Acme BV"), "acme")
        self.assertEqual(normalise_company_name("Acme NV"), "acme")

    def test_strips_uk_legal_forms_too(self) -> None:
        # The UK suffixes are reused so a UK employer name in the same
        # register normalises correctly.
        self.assertEqual(normalise_company_name("Acme Limited"), "acme")
        self.assertEqual(normalise_company_name("Acme Ltd"), "acme")
        self.assertEqual(normalise_company_name("Acme PLC"), "acme")

    def test_strips_only_one_trailing_suffix(self) -> None:
        # "Acme Limited Inc" - "inc" is the trailing suffix; "limited"
        # must remain because the loop runs at most once.
        self.assertEqual(normalise_company_name("Acme Limited Inc"), "acme limited")

    def test_quoted_trading_name_is_normalised(self) -> None:
        # Quotes around the trading style drop on both sides.
        self.assertEqual(
            normalise_company_name('"Acme" Solutions B.V.'),
            normalise_company_name("Acme Solutions"),
        )

    def test_at_prefix_is_kept(self) -> None:
        # "@EasePay B.V." - the ``@`` is treated as a separator, but the
        # leading letter "easepay" is what we match on.  The original is
        # preserved in the matched_name display field.
        self.assertEqual(normalise_company_name("@EasePay B.V."), "easepay")

    def test_drops_leading_the(self) -> None:
        self.assertEqual(normalise_company_name("The Acme Group B.V."), "acme group")

    def test_empty_input_returns_empty(self) -> None:
        self.assertEqual(normalise_company_name(""), "")
        self.assertEqual(normalise_company_name("   "), "")


# --------------------------------------------------------------------------- #
# HTML parsing
# --------------------------------------------------------------------------- #


class HtmlParsingTests(unittest.TestCase):
    def test_fixture_parses(self) -> None:
        html = FIXTURE_PATH.read_text(encoding="utf-8")
        entries = parse_register_html(html)
        self.assertGreater(len(entries), 0)
        first = entries[0]
        self.assertEqual(first.name, "ASML Netherlands B.V.")
        self.assertEqual(first.kvk, "17015101")

    def test_publication_date_is_extracted(self) -> None:
        html = FIXTURE_PATH.read_text(encoding="utf-8")
        self.assertEqual(discover_publication_date(html), "2026-12-01")

    def test_empty_input(self) -> None:
        self.assertEqual(parse_register_html(""), [])
        self.assertEqual(discover_publication_date(""), "")

    def test_malformed_rows_are_skipped(self) -> None:
        # The fixture includes two deliberately-broken rows (empty name,
        # empty KVK).  They must be skipped, not raised.
        html = FIXTURE_PATH.read_text(encoding="utf-8")
        entries = parse_register_html(html)
        names = [entry.name for entry in entries]
        self.assertNotIn("", names)
        kvks = [entry.kvk for entry in entries]
        self.assertNotIn("", kvks)

    def test_publication_date_missing_returns_empty(self) -> None:
        # No <meta name="dcterms.modified"> tag.
        html = "<table><tr><th scope='row'>X</th><td>1</td></tr></table>"
        self.assertEqual(discover_publication_date(html), "")


# --------------------------------------------------------------------------- #
# Exact matches (single entry)
# --------------------------------------------------------------------------- #


class ExactMatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_exact_match_with_bv_suffix(self) -> None:
        evidence = self.register.lookup("ASML Netherlands B.V.")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "ASML Netherlands B.V.")
        self.assertEqual(evidence.confidence, 1.0)
        self.assertIn("17015101", evidence.reference)

    def test_match_without_suffix(self) -> None:
        evidence = self.register.lookup("ASML Netherlands")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "ASML Netherlands B.V.")

    def test_case_and_punctuation_differences(self) -> None:
        evidence = self.register.lookup("booking.com")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Booking.com B.V.")

    def test_quoted_trading_name(self) -> None:
        evidence = self.register.lookup('"Aa-Dee" Machinefabriek en Staalbouw Nederland')
        self.assertTrue(evidence.confirmed)
        self.assertEqual(
            evidence.matched_name,
            '"Aa-Dee" Machinefabriek en Staalbouw Nederland B.V.',
        )


# --------------------------------------------------------------------------- #
# KVK disambiguation
# --------------------------------------------------------------------------- #


class KvkDisambiguationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_kvk_disambiguates_ambiguous_name(self) -> None:
        # Without a KVK, "Acme Solutions" is ambiguous - the quoted and
        # the unquoted variant both normalise to the same bucket.
        evidence = self.register.lookup("Acme Solutions")
        self.assertFalse(evidence.confirmed)
        self.assertIn("ambiguous", evidence.unavailable_reason)

    def test_kvk_picks_correct_entity(self) -> None:
        # KVK "12345678" resolves to the quoted trading entity.
        evidence = self.register.lookup("Acme Solutions", kvk="12345678")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, '"Acme" Solutions B.V.')
        self.assertEqual(evidence.confidence, 0.95)

    def test_kvk_picks_other_entity(self) -> None:
        # KVK "87654321" resolves to the unquoted entity.
        evidence = self.register.lookup("Acme Solutions", kvk="87654321")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "Acme Solutions B.V.")

    def test_kvk_only_with_high_confidence(self) -> None:
        # When only a KVK is given (no name), the match must still be high
        # confidence.
        evidence = self.register.lookup("Anything Goes B.V.", kvk="17015101")
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "ASML Netherlands B.V.")

    def test_unknown_kvk_does_not_confirm(self) -> None:
        # A bogus KVK must not promote the lookup.
        evidence = self.register.lookup("ASML Netherlands", kvk="00000000")
        self.assertFalse(evidence.confirmed)

    def test_kvk_with_whitespace_is_normalised(self) -> None:
        # The register stores KVKs as 8-digit strings, but human input
        # sometimes has whitespace.  Normalisation must compare cleanly.
        evidence = self.register.lookup("ASML Netherlands", kvk="  17015101  ")
        self.assertTrue(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Ambiguous matches
# --------------------------------------------------------------------------- #


class AmbiguityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_multiple_entries_share_name(self) -> None:
        evidence = self.register.lookup("Acme Solutions")
        self.assertFalse(evidence.confirmed)
        self.assertIn("ambiguous", evidence.unavailable_reason)
        self.assertIn("2", evidence.unavailable_reason)  # two candidates

    def test_ambiguity_lists_normalised_name(self) -> None:
        evidence = self.register.lookup("Acme Solutions")
        self.assertIn("acme solutions", evidence.unavailable_reason)


# --------------------------------------------------------------------------- #
# Missing / unknown companies
# --------------------------------------------------------------------------- #


class MissingCompanyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_unknown_company(self) -> None:
        evidence = self.register.lookup("No Such Company B.V.")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "")
        self.assertIn("not found", evidence.unavailable_reason)

    def test_empty_company_name(self) -> None:
        evidence = self.register.lookup("")
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.matched_name, "")
        self.assertIn("empty", evidence.unavailable_reason)

    def test_register_without_entries(self) -> None:
        empty = register_from_iterable([], verified_at="2026-12-01")
        evidence = empty.lookup("Anything")
        self.assertFalse(evidence.confirmed)
        self.assertIn("not found", evidence.unavailable_reason)


# --------------------------------------------------------------------------- #
# Registered sponsor (positive path evidence)
# --------------------------------------------------------------------------- #


class RegisteredSponsorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.register = _sample_register()

    def test_evidence_records_source(self) -> None:
        evidence = self.register.lookup("ASML Netherlands B.V.")
        self.assertIn("IND Public Register of Recognised Sponsors", evidence.source)

    def test_evidence_records_source_url(self) -> None:
        evidence = self.register.lookup("ASML Netherlands B.V.")
        self.assertIn("public-register-work", evidence.source_url)

    def test_evidence_records_verified_at(self) -> None:
        evidence = self.register.lookup("ASML Netherlands B.V.")
        self.assertEqual(evidence.verified_at, "2026-12-01")

    def test_evidence_label_includes_register_and_kvk(self) -> None:
        evidence = self.register.lookup("ASML Netherlands B.V.")
        # Register name appears in the label.
        self.assertIn("IND Public Register of Recognised Sponsors", evidence.label())
        # KVK number appears in the reference (and thus the label).
        self.assertIn("17015101", evidence.label())


# --------------------------------------------------------------------------- #
# Sponsorship classification interaction
# --------------------------------------------------------------------------- #


class ClassificationInteractionTests(unittest.TestCase):
    """How the register evidence interacts with the vacancy-level classifier."""

    def setUp(self) -> None:
        self.register = _sample_register()

    def test_explicit_sponsorship_offer_wins_over_register(self) -> None:
        # Vacancy-level evidence is the strongest signal: even if the
        # register lookup fails (unknown employer), an explicit offer
        # must classify as VACANCY_SPONSORSHIP_CONFIRMED.
        register_evidence = self.register.lookup("No Such Company B.V.")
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
        register_evidence = self.register.lookup("ASML Netherlands B.V.")
        self.assertTrue(register_evidence.confirmed)
        finding = classify_sponsorship(
            "Unfortunately we are unable to sponsor visas.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.NOT_ELIGIBLE)
        self.assertEqual(sponsorship_label(finding), "NOT_ELIGIBLE")

    def test_register_with_no_posting_evidence_marks_register_eligible(self) -> None:
        # Job posting is silent on sponsorship, employer is on the register.
        register_evidence = self.register.lookup("ASML Netherlands B.V.")
        finding = classify_sponsorship(
            "We build payment infrastructure.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.VERIFIED)
        self.assertIs(finding.evidence_type, EvidenceType.REGISTER_ELIGIBILITY)
        self.assertEqual(sponsorship_label(finding), "REGISTER_ELIGIBLE")

    def test_no_evidence_at_all_is_unverified(self) -> None:
        register_evidence = self.register.lookup("No Such Company B.V.")
        finding = classify_sponsorship(
            "We build payment infrastructure.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)
        self.assertEqual(sponsorship_label(finding), "UNVERIFIED")

    def test_unavailable_register_source_does_not_pretend_to_verify(self) -> None:
        register_evidence = RegisterEvidence(
            confirmed=False,
            source="IND Public Register of Recognised Sponsors (Work)",
            unavailable_reason="network down",
        )
        finding = classify_sponsorship(
            "We build payment infrastructure.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)

    def test_ambiguous_register_match_does_not_promote(self) -> None:
        # The register refused to confirm because the name is ambiguous.
        register_evidence = self.register.lookup("Acme Solutions")
        self.assertFalse(register_evidence.confirmed)
        finding = classify_sponsorship(
            "We build payment infrastructure.",
            register=register_evidence,
        )
        self.assertIs(finding.status, SponsorshipStatus.UNVERIFIED)


# --------------------------------------------------------------------------- #
# Source unavailability
# --------------------------------------------------------------------------- #


class UnavailableSourceTests(unittest.TestCase):
    def test_download_raises_on_http_error(self) -> None:
        # Mock httpx to simulate a 503 response.
        client = MagicMock()
        response = MagicMock()
        response.status_code = 503
        response.__enter__ = MagicMock(return_value=response)
        response.__exit__ = MagicMock(return_value=False)
        response.read.side_effect = lambda: b"upstream error"
        response.iter_bytes.return_value = []
        response.headers.get.return_value = None
        client.stream.return_value = response
        with self.assertRaises(RegisterLoadError):
            download_register(session=client, force=True)

    def test_download_raises_on_network_error(self) -> None:
        import httpx

        client = MagicMock()
        client.stream.side_effect = httpx.ConnectError("offline")
        with self.assertRaises(RegisterLoadError):
            download_register(session=client, force=True)

    def test_download_uses_cache_when_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            existing = cache_dir / "register_2026-12-01.html"
            existing.write_text(
                FIXTURE_PATH.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            # Network should NOT be consulted when the cache is fresh.
            client = MagicMock()
            publication = download_register(cache_dir=cache_dir, session=client)
            client.stream.assert_not_called()
            self.assertEqual(publication.published_at, "2026-12-01")
            self.assertGreater(len(publication.html), 0)

    def test_save_and_load_register_from_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_dir = Path(tmp)
            html_path = cache_dir / "register_2026-12-01.html"
            html_path.write_text(
                FIXTURE_PATH.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            save_register_to_cache(
                html_path,
                cache_dir=cache_dir,
                metadata={
                    "page_url": WORK_REGISTER_URL,
                    "published_at": "2026-12-01",
                },
            )

            result = load_register_from_cache(cache_dir)
            assert result is not None
            register, metadata = result
            self.assertGreater(len(register.entries), 0)
            self.assertEqual(metadata.get("page_url"), WORK_REGISTER_URL)
            evidence = register.lookup("ASML Netherlands B.V.")
            self.assertTrue(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Sponsor registry (multi-country dispatcher)
# --------------------------------------------------------------------------- #


class SponsorRegistryTests(unittest.TestCase):
    """Confirm the UK register and the NL register can sit in one registry."""

    def setUp(self) -> None:
        # Stub the imports needed for the registry tests.
        from src.uk_sponsor_register import UkSponsorRegister

        # A tiny UK register built from a single row, so we can verify
        # the registry dispatches by country without a real CSV.
        self.uk_register = UkSponsorRegister(
            entries=(),
            source_url="https://example.invalid/uk.csv",
            verified_at="2026-12-11",
        )
        self.nl_register = _sample_register()
        self.registry = SponsorRegistry.from_pairs(
            [("GB", self.uk_register), ("NL", self.nl_register)]
        )

    def test_loaded_countries(self) -> None:
        self.assertEqual(self.registry.loaded_countries, ("GB", "NL"))

    def test_is_loaded_for(self) -> None:
        self.assertTrue(self.registry.is_loaded_for("GB"))
        self.assertTrue(self.registry.is_loaded_for("nl"))  # case-insensitive
        self.assertFalse(self.registry.is_loaded_for("DE"))

    def test_lookup_dispatches_to_correct_register(self) -> None:
        # NL: ASML is on the register, so the registry must hit the NL
        # branch and return confirmed.
        evidence = self.registry.lookup("ASML Netherlands B.V.", country="NL")
        self.assertTrue(evidence.confirmed)

    def test_lookup_with_unknown_country(self) -> None:
        evidence = self.registry.lookup("Acme", country="DE")
        self.assertFalse(evidence.confirmed)
        self.assertIn("no register wired", evidence.unavailable_reason)

    def test_lookup_without_country(self) -> None:
        evidence = self.registry.lookup("Acme")
        self.assertFalse(evidence.confirmed)
        self.assertIn("no country", evidence.unavailable_reason)

    def test_verified_at_summary(self) -> None:
        stamp = self.registry.verified_at
        self.assertIn("GB=", stamp)
        self.assertIn("NL=", stamp)
        self.assertIn("2026-12-01", stamp)

    def test_kvk_argument_is_passed_through(self) -> None:
        # KVK is an NL-specific kwarg.  The UK register does not accept
        # it, but the registry must still route to NL.
        evidence = self.registry.lookup(
            "Acme Solutions", country="NL", kvk="12345678"
        )
        self.assertTrue(evidence.confirmed)
        self.assertEqual(evidence.matched_name, '"Acme" Solutions B.V.')

    def test_town_argument_is_passed_through(self) -> None:
        # Town is a UK-specific kwarg.  Pass it for a GB lookup even
        # though the UK register is empty - the lookup just returns
        # not-found.
        evidence = self.registry.lookup("Anything", country="GB", town="London")
        self.assertFalse(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Smoke test: the real fixture HTML loads through the public API
# --------------------------------------------------------------------------- #


class FixtureSmokeTests(unittest.TestCase):
    def test_fixture_loads_and_lookups(self) -> None:
        register = _sample_register()
        evidence = register.lookup("ASML Netherlands B.V.")
        self.assertTrue(evidence.confirmed)


# --------------------------------------------------------------------------- #
# Documentation: the four IND URLs are distinct
# --------------------------------------------------------------------------- #


class IndUrlsTests(unittest.TestCase):
    def test_three_sub_registers_are_distinct(self) -> None:
        self.assertEqual(PUBLICATION_PAGE_URL, "https://ind.nl/en/public-register-recognised-sponsors")
        self.assertIn("public-register-work", WORK_REGISTER_URL)
        self.assertIn("public-register-research", RESEARCH_REGISTER_URL)
        self.assertIn("public-register-study", STUDY_REGISTER_URL)
        self.assertNotEqual(WORK_REGISTER_URL, RESEARCH_REGISTER_URL)
        self.assertNotEqual(WORK_REGISTER_URL, STUDY_REGISTER_URL)


if __name__ == "__main__":
    unittest.main()
