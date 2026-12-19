"""Absolute URLs for a publication's landing page and everything it links to, all on one origin."""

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
    """The origin for all publication URLs: an absolute PORTAL_PUBLICATION_DATACITE_URL_PREFIX's host, else the
    request's, else VANITY_BASE_URL.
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
    """Percent-encoded URL for `path` on the PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL mirror, or None without one."""

    base_url = settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL
    if not base_url:
        return None
    return f"{base_url.rstrip('/')}/{quote(path.lstrip('/'))}"


def get_static_croissant_url(project_id, version):
    """The version's static croissant.json URL on the web mirror (or None), for `subjectOf` and rel="alternate"."""

    return get_published_web_url(get_archive_croissant_path(get_published_workspace_id(project_id, version)))


def get_cover_image_url(base_meta, project_id, request):
    """Absolute PublicationCoverImageView URL for og:image and the JSON-LD `image`, or None without a cover."""

    if not (base_meta.get("coverImage") or "").lstrip("/"):
        return None
    if not settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME:
        return None

    url_path = reverse(f"{get_landing_namespace()}:cover_image", kwargs={"project_id": project_id})
    return f"{get_publication_origin(request)}{url_path}"


def get_catalog_url(request):
    """Absolute URL of the catalog page, for `includedInDataCatalog.url`."""

    return f"{get_publication_origin(request)}{reverse(f'{get_landing_namespace()}:index_fallback')}"


def get_landing_page_url(project_id, version, request):
    """Absolute landing-page URL for `version`, reversed from the `index` route."""

    return f"{get_publication_origin(request)}{get_landing_page_path(project_id, version)}"


def get_publication_file_url(project_id, path, request):
    """URL of a published file under the bare project id, as Scholar requires of citation_pdf_url. `path` must be raw;
    None (logged) if the route can't express it.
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
