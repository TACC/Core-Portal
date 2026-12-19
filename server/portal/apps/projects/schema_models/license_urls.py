"""Canonical license-deed URLs for the publish form's license `select`, shared by schema.org/Croissant `license`
and DataCite `rightsList` so they can't drift.
"""

from django.conf import settings

# Deed URLs for DPMP's form labels (schema.org/Croissant and DataCite need URLs). Other portals add labels via
# PORTAL_PUBLICATION_LICENSE_URLS (and _SPDX_IDS); unmapped labels are logged and omitted.
LICENSE_URLS = {
    "ODC-BY 1.0": "https://opendatacommons.org/licenses/by/1-0/",
    "CC BY 4.0": "https://creativecommons.org/licenses/by/4.0/",
}

# SPDX ids for DataCite's `rightsIdentifier`. Optional: labels without one are sent without it.
LICENSE_SPDX_IDS = {
    "ODC-BY 1.0": "ODC-By-1.0",
    "CC BY 4.0": "CC-BY-4.0",
}

SPDX_SCHEME_URI = "https://spdx.org/licenses/"


def get_license_urls() -> dict[str, str]:
    """LICENSE_URLS, extended/overridden by the portal's PORTAL_PUBLICATION_LICENSE_URLS."""

    return {**LICENSE_URLS, **(getattr(settings, "PORTAL_PUBLICATION_LICENSE_URLS", None) or {})}


def get_license_spdx_ids() -> dict[str, str]:
    """LICENSE_SPDX_IDS, extended/overridden by the portal's PORTAL_PUBLICATION_LICENSE_SPDX_IDS."""

    return {**LICENSE_SPDX_IDS, **(getattr(settings, "PORTAL_PUBLICATION_LICENSE_SPDX_IDS", None) or {})}


def resolve_license_url(license_value: str | None) -> str | None:
    """Resolve a stored license to its deed URL: URLs pass through, labels map via get_license_urls(). Returns None
    for both unset and unmapped values; callers check `license_value` to tell them apart.
    """

    if not license_value:
        return None
    if license_value.startswith("http://") or license_value.startswith("https://"):
        return license_value
    return get_license_urls().get(license_value)


def resolve_license_spdx_id(license_value: str | None) -> str | None:
    """SPDX id for a stored license (a known label or its mapped URL), or None."""

    if not license_value:
        return None
    spdx_ids = get_license_spdx_ids()
    if license_value in spdx_ids:
        return spdx_ids[license_value]
    for label, url in get_license_urls().items():
        if license_value == url:
            return spdx_ids.get(label)
    return None
