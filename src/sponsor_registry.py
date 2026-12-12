"""Multi-country sponsor register dispatcher.

The job-search layer needs to look up an employer against the right
country's register without caring which countries are wired up.  This
module owns that routing:

* :class:`SponsorRegistry` holds a mapping of ``country_code -> register``.
* :meth:`SponsorRegistry.lookup` dispatches to the right register by the
  ISO country code of the listing.

Each underlying register (e.g. :class:`~src.uk_sponsor_register.UkSponsorRegister`,
:class:`~src.nl_sponsor_register.NlSponsorRegister`) is responsible for
matching on its own terms - the registry just routes.

The interface contract for a register is intentionally tiny:

* ``register.lookup(company_name: str, **kwargs) -> RegisterEvidence``
* ``register.verified_at: str``
* ``register.source_url: str``

The registry passes through any keyword arguments, so a register can
expose its own knobs (the UK register accepts ``town=``, the NL register
accepts ``kvk=``) without the dispatcher having to know about them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Mapping

from .sponsorship import RegisterEvidence

__all__ = ["SponsorRegistry", "has_register_interface"]


@dataclass
class SponsorRegistry:
    """Routes lookups to the country-specific register.

    Construction accepts either a mapping or an iterable of pairs; entries
    with empty ISO codes are ignored.
    """

    registers: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        normalised: dict[str, object] = {}
        for code, register in self.registers.items():
            key = str(code).strip().upper()
            if not key or register is None:
                continue
            normalised[key] = register
        self.registers = normalised

    @classmethod
    def from_pairs(cls, pairs: Iterable[tuple[str, object]]) -> "SponsorRegistry":
        """Build a registry from ``(country_code, register)`` pairs."""
        return cls(registers=dict(pairs))

    # -- introspection ---------------------------------------------------- #

    @property
    def loaded_countries(self) -> tuple[str, ...]:
        """ISO codes for which a register is currently loaded."""
        return tuple(sorted(self.registers.keys()))

    def is_loaded_for(self, country: str) -> bool:
        """Return ``True`` when ``country`` has a register wired in."""
        return str(country or "").strip().upper() in self.registers

    @property
    def verified_at(self) -> str:
        """Comma-separated publication dates for every loaded register.

        Returns an empty string when nothing is loaded.  Useful for the
        status line printed before a search.
        """
        parts: list[str] = []
        for code in self.loaded_countries:
            register = self.registers[code]
            stamp = str(getattr(register, "verified_at", "") or "")
            if stamp:
                parts.append(f"{code}={stamp}")
        return ", ".join(parts)

    # -- routing ---------------------------------------------------------- #

    def lookup(self, company_name: str, *, country: str = "", **kwargs) -> RegisterEvidence:
        """Look up ``company_name`` in the register for ``country``.

        Returns a not-confirmed :class:`RegisterEvidence` with an
        ``unavailable_reason`` when:

        * ``country`` is empty
        * no register is loaded for ``country``
        * the underlying register raises
        """
        key = str(country or "").strip().upper()
        if not key:
            return RegisterEvidence(
                confirmed=False,
                source="Sponsor registry",
                unavailable_reason="no country supplied",
            )
        register = self.registers.get(key)
        if register is None:
            return RegisterEvidence(
                confirmed=False,
                source=f"Sponsor registry ({key})",
                unavailable_reason=f"no register wired for country '{key}'",
            )
        try:
            return register.lookup(company_name, **kwargs)
        except Exception as exc:  # pragma: no cover - defensive
            return RegisterEvidence(
                confirmed=False,
                source=str(getattr(register, "source", "Sponsor registry")),
                source_url=str(getattr(register, "source_url", "") or ""),
                verified_at=str(getattr(register, "verified_at", "") or ""),
                unavailable_reason=f"register lookup failed: {exc}",
            )


def has_register_interface(obj: object) -> bool:
    """Return ``True`` when ``obj`` looks like a usable register."""
    return callable(getattr(obj, "lookup", None))
