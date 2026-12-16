"""ORCID iD normalization shared by schema.org `creator.sameAs` and DataCite `nameIdentifiers`, so both emit the
same canonical URL or both omit it.

`orcid_id` comes unvalidated from TAS profiles (via get_project_user) or from AddOrcidModal (which allows a
lowercase "x"); seen forms include bare iDs, orcid.org URLs and unhyphenated iDs.
"""

import re

ORCID_URL_PREFIX = "https://orcid.org/"

# Optional orcid.org URL prefix, then 15 digits and a digit or "X", hyphenated in fours or not at all. Matched
# case-insensitively, then uppercased.
_ORCID_RE = re.compile(
    r"(?:(?:https?://)?(?:www\.)?orcid\.org/)?(\d{4})-?(\d{4})-?(\d{4})-?(\d{3}[\dX])/?",
    re.IGNORECASE,
)


def _checksum_char(base_digits: str) -> str:
    """ISO 7064 MOD 11-2 check character for an ORCID iD's first 15 digits."""

    total = 0
    for digit in base_digits:
        total = (total + int(digit)) * 2
    result = (12 - total % 11) % 11
    return "X" if result == 10 else str(result)


def normalize_orcid_id(value: str | None) -> str | None:
    """Canonical "0000-0002-1825-0097" form, or None if unset or invalid (bad shape, non-orcid.org host, or failed
    checksum), so a malformed iD is never published."""

    match = _ORCID_RE.fullmatch((value or "").strip())
    if not match:
        return None
    orcid = "-".join(match.groups()).upper()
    digits = orcid.replace("-", "")
    if _checksum_char(digits[:15]) != digits[15]:
        return None
    return orcid


def orcid_url(value: str | None) -> str | None:
    """Canonical https://orcid.org/<iD> URL (ORCID's recommended display form), or None."""

    orcid = normalize_orcid_id(value)
    return f"{ORCID_URL_PREFIX}{orcid}" if orcid else None
