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
project_route = rf"^{published_prefix}\.(?P<project_id>{id_prefix}-[0-9]+)"
any_version_route = rf"^{published_prefix}\.{id_prefix}-[0-9]+(?:v[0-9]+)?"

urlpatterns = [
    # `vN` is non-capturing so reverse() can build it.
    re_path(
        rf"{project_route}(?:v(?P<revision>[0-9]+))?/?$",
        IndexView.as_view(),
        name="index",
    ),
    # Bare project id: Scholar needs citation_pdf_url in the landing page's directory. Filenames may hold newlines.
    re_path(
        rf"{project_route}/files/(?P<path>[\s\S]+)$",
        PublicationFileDownloadView.as_view(),
        name="file_download",
    ),
    re_path(
        rf"{project_route}/cover-image$",
        PublicationCoverImageView.as_view(),
        name="cover_image",
    ),
    re_path(
        rf"{project_route}/archive\.zip$",
        PublicationArchiveView.as_view(),
        name="archive",
    ),
    re_path(
        rf"{project_route}/croissant\.json$",
        PublicationCroissantView.as_view(),
        name="croissant",
    ),
    # DPMP client entity pages; no named groups, since a `project_id` kwarg would redirect to the landing page.
    re_path(
        rf"{any_version_route}/[A-Za-z0-9_]+/[0-9A-Fa-f-]{{36}}/?$",
        IndexView.as_view(),
        name="entity_fallback",
    ),
    # Any other path under a project id is a real 404. Must precede `index_fallback`.
    re_path(
        rf"{any_version_route}/",
        PublicationSubpathNotFoundView.as_view(),
        name="subpath_not_found",
    ),
    re_path(r"^.*$", IndexView.as_view(), name="index_fallback"),
]
