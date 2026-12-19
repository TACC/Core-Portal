"""Public origin ("scheme://host") shared by landing-page URLs and DOI registration, so a DOI can't resolve to a
different host than the page claims.
"""

from urllib.parse import urlsplit

from django.conf import settings


def get_configured_origin() -> str | None:
    """Origin of an absolute PORTAL_PUBLICATION_DATACITE_URL_PREFIX, else None; callers choose the fallback (request
    host in views, VANITY_BASE_URL in tasks).
    """

    parsed = urlsplit(settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX or "")
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return None
