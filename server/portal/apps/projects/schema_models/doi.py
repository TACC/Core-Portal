"""Normalization of related-publication DOIs, shared by schema.org `citation.identifier` and DataCite
`relatedIdentifiers`.

The form takes free text: "10.1234/abc", "doi:10.1234/abc" or a resolver URL. Used as-is, a URL became
"https://doi.org/https://doi.org/..." in JSON-LD and a non-DOI `relatedIdentifier` in DataCite.
"""

import re
from urllib.parse import unquote

DOI_URL_PREFIX = "https://doi.org/"

# Optional "doi:" or (dx.)doi.org resolver prefix, then "10.", a registrant code (e.g. "10.1000.10"), "/" and a
# non-empty, whitespace-free suffix.
_DOI_RE = re.compile(
    r"(?:doi:\s*|(?:https?://)?(?:www\.|dx\.)?doi\.org/)?(10\.\d+(?:\.\d+)*/\S+)",
    re.IGNORECASE,
)


def normalize_doi(value: str | None) -> str | None:
    """Bare "10.1234/abc" DOI, or None if unset or not a DOI. Resolver URLs are percent-decoded."""

    value = (value or "").strip()
    match = _DOI_RE.fullmatch(value)
    if not match:
        return None
    doi = match.group(1)
    return unquote(doi) if "://" in value else doi


def doi_url(value: str | None) -> str | None:
    """Canonical https://doi.org/<DOI> URL for a stored DOI, or None."""

    doi = normalize_doi(value)
    return f"{DOI_URL_PREFIX}{doi}" if doi else None
