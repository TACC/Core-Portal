"""Absolute URLs for a publication's landing page and the files, cover image, Croissant document and catalog page
it links to, all on one origin (get_publication_origin) so JSON-LD, citation tags, sitemap and views agree.
"""

import logging
from urllib.parse import quote

from django.conf import settings
from django.urls import NoReverseMatch, reverse

from portal.apps.public_data.origin import get_configured_origin
from portal.apps.publications.utils import (
    get_archive_croissant_path,
    get_landing_namespace,
    get_landing_page_path,
    get_published_workspace_id,
)

logger = logging.getLogger(__name__)


def get_publication_origin(request):
    """The "scheme://host" for all publication URLs, so files and `url`/`identifier`/`citeAs` share a host.

    An absolute PORTAL_PUBLICATION_DATACITE_URL_PREFIX may name a different (e.g. public) host than the one serving
    the request; otherwise falls back to the request's own. Only the host is guaranteed here; Scholar's
    same-subdirectory rule is handled by get_publication_file_url. With no `request` (Celery, management commands),
    falls back to VANITY_BASE_URL as get_datacite_url does.
    """

    origin = get_configured_origin()
    if origin:
        return origin
    if request is None:
        if not settings.VANITY_BASE_URL:
            raise ValueError(
                "Neither PORTAL_PUBLICATION_DATACITE_URL_PREFIX (as an absolute URL) nor VANITY_BASE_URL "
                "is configured, so there's no origin to build publication URLs on outside a request."
            )
        return settings.VANITY_BASE_URL.rstrip("/")
    return request.build_absolute_uri("/").rstrip("/")


def get_published_web_url(path):
    """Public URL for `path` on the PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL mirror, or None without one. Segments are
    percent-encoded so a stored path can't change the host or add a query/fragment.
    """

    base_url = settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL
    if not base_url:
        return None
    return f"{base_url.rstrip('/')}/{quote(path.lstrip('/'))}"


def get_static_croissant_url(project_id, version):
    """The version's static croissant.json URL on the web mirror (or None), for `subjectOf` and rel="alternate"."""

    return get_published_web_url(get_archive_croissant_path(get_published_workspace_id(project_id, version)))


def get_cover_image_url(base_meta, project_id, request):
    """Absolute cover image URL for og:image/twitter:image and the JSON-LD `image`, or None if there isn't one.

    Points at PublicationCoverImageView, since unfurlers expect image bytes, not the datafiles route's JSON postit
    envelope. The view reads the stored path, so only project_id is needed.
    """

    if not (base_meta.get("coverImage") or "").lstrip("/"):
        return None
    if not settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME:
        return None

    url_path = reverse(f"{get_landing_namespace()}:cover_image", kwargs={"project_id": project_id})
    return f"{get_publication_origin(request)}{url_path}"


def get_catalog_url(request):
    """Absolute URL of the catalog page (the landing pages' mount root, `index_fallback`) for
    `includedInDataCatalog.url`.
    """

    return f"{get_publication_origin(request)}{reverse(f'{get_landing_namespace()}:index_fallback')}"


def get_landing_page_url(project_id, version, request):
    """Absolute landing-page URL for `version`.

    The path is reversed from the `index` route (under get_landing_namespace()) so it can't drift;
    PORTAL_PUBLICATION_DATACITE_URL_PREFIX is unreliable for paths. Only the origin is configurable (see
    get_publication_origin). Republishes carry a `vN` suffix (see get_landing_page_path).
    """

    return f"{get_publication_origin(request)}{get_landing_page_path(project_id, version)}"


def get_publication_file_url(project_id, path, request):
    """URL of a published file via the `file_download` route: `<mount>/<prefix>.<project id>/files/<path>`.

    Always the bare project id, so it's in the landing page's directory for any version (as Scholar requires of
    citation_pdf_url) and serves the current version's file. Used for citation_pdf_url and `contentUrl`.

    `path` must be raw: reverse() percent-encodes it. Returns None (logged) if the route can't express `path`, so
    one bad file can't fail the page's JSON-LD; this guards against future pattern changes.
    """

    try:
        url_path = reverse(f"{get_landing_namespace()}:file_download", kwargs={"project_id": project_id, "path": path})
    except NoReverseMatch:
        logger.warning(f"Publication {project_id}: no file_download URL for {path!r}; omitting that file.")
        return None
    return f"{get_publication_origin(request)}{url_path}"


def get_croissant_url(project_id, request):
    """Absolute URL of the standalone JSON-LD (`croissant` route), linked via <link rel="alternate">."""

    url_path = reverse(f"{get_landing_namespace()}:croissant", kwargs={"project_id": project_id})
    return f"{get_publication_origin(request)}{url_path}"
