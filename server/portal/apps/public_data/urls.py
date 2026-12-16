"""
.. module:: portal.apps.public_data.urls
   :synopsis: Public Data URLs
"""

import re

from django.conf import settings
from django.urls import re_path

from portal.apps.public_data.views import (
    IndexView,
    PublicationArchiveView,
    PublicationCoverImageView,
    PublicationCroissantView,
    PublicationFileDownloadView,
    PublicationSubpathNotFoundView,
)

app_name = "public_data"

published_prefix = re.escape(settings.PORTAL_PROJECTS_PUBLISHED_SYSTEM_PREFIX or "")
id_prefix = re.escape(settings.PORTAL_PROJECTS_ID_PREFIX or "")
# A published system id with its bare project id captured; `any_version_route` matches any version, uncaptured.
project_route = rf"^{published_prefix}\.(?P<project_id>{id_prefix}-[0-9]+)"
any_version_route = rf"^{published_prefix}\.{id_prefix}-[0-9]+(?:v[0-9]+)?"

urlpatterns = [
    # Non-capturing `vN` so reverse() can build the versioned form; Django can't reverse a capturing group wrapping
    # a named one.
    re_path(
        rf"{project_route}(?:v(?P<revision>[0-9]+))?/?$",
        IndexView.as_view(),
        name="index",
    ),
    # Under the bare project id, so files share every version's landing-page directory (Scholar requires this of
    # citation_pdf_url). `path` is [\s\S]+ since filenames may contain newlines. This and the routes below must
    # precede `index_fallback`, which would swallow them.
    re_path(
        rf"{project_route}/files/(?P<path>[\s\S]+)$",
        PublicationFileDownloadView.as_view(),
        name="file_download",
    ),
    # og:image/twitter:image.
    re_path(
        rf"{project_route}/cover-image$",
        PublicationCoverImageView.as_view(),
        name="cover_image",
    ),
    # The whole-publication ZIP `distribution` entry.
    re_path(
        rf"{project_route}/archive\.zip$",
        PublicationArchiveView.as_view(),
        name="archive",
    ),
    # Standalone JSON-LD for Croissant loaders that fetch by URL.
    re_path(
        rf"{project_route}/croissant\.json$",
        PublicationCroissantView.as_view(),
        name="croissant",
    ),
    # DPMP client entity pages (`:system/:entity_type/:entity_id`; entity_id is the node id's UUID). Served the app
    # like `index_fallback`, without named groups, since a `project_id` kwarg would redirect to the landing page.
    re_path(
        rf"{any_version_route}/[A-Za-z0-9_]+/[0-9A-Fa-f-]{{36}}/?$",
        IndexView.as_view(),
        name="entity_fallback",
    ),
    # Any other path under a project id (e.g. `...vN/files/...`) is a real 404, not a soft-404 app shell. Must follow
    # every route above and precede `index_fallback`.
    re_path(
        rf"{any_version_route}/",
        PublicationSubpathNotFoundView.as_view(),
        name="subpath_not_found",
    ),
    re_path(r"^.*$", IndexView.as_view(), name="index_fallback"),
]
