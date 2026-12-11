"""Helpers shared by the publish workflow and the public landing pages."""

import datetime
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse

# First archive app version that writes sha256 manifests (Croissant checksums) and supports checksumOnly.
ARCHIVE_APP_CHECKSUM_MIN_VERSION = (0, 0, 3)

# First archive app version that writes the CSV/TSV header manifest (manifest-columns.txt) for `recordSet`.
ARCHIVE_APP_COLUMNS_MIN_VERSION = (0, 0, 4)


def archive_app_version_at_least(minimum):
    """Whether PORTAL_PUBLICATION_ARCHIVE_APP_VERSION is at least `minimum` (int tuple); False if unset or invalid."""

    try:
        version = tuple(int(part) for part in (settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION or "").split("."))
    except ValueError:
        return False
    return version >= minimum


def get_publisher_name():
    """PORTAL_PUBLICATION_PUBLISHER trimmed, or None if unset/blank. A portal can still override settings.py's
    PORTAL_NAMESPACE default with None or "", which would render as `null`/"None" and be rejected by DataCite.
    """

    return (settings.PORTAL_PUBLICATION_PUBLISHER or "").strip() or None


def get_stored_publication_date(base_meta):
    """The stored publication date, unparsed: `publicationDate`, or `publication_date` on older publications."""

    return base_meta.get("publicationDate") or base_meta.get("publication_date")


def get_publication_date(base_meta):
    """The "YYYY-MM-DD" publication date, or None if unusable; shared by DataCite Issued and `datePublished`.

    Stored as `publicationDate` (datetime in memory, ISO string once saved), or `publication_date` on older ones.
    """

    stored = get_stored_publication_date(base_meta)
    if isinstance(stored, (datetime.date, datetime.datetime)):
        return stored.isoformat()[:10]
    if isinstance(stored, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", stored[:10]):
        return stored[:10]
    return None


def get_landing_namespace():
    """URL namespace landing pages (and their links) are canonical under: "publications" (/published-datasets/) when
    PORTAL_PUBLICATION_DATACITE_URL_PREFIX points there (DPMP), else "public" (/public-data/), which Camino always
    routes.
    """

    prefix_path = urlsplit(settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX or "").path.rstrip("/")
    return "publications" if prefix_path == reverse("publications:index_fallback").rstrip("/") else "public"


def is_publication_license_required():
    """Whether the portal's EDIT_PROJECT_ADDON form marks `license` required (as DPMP's does), in which case the
    views refuse to submit, publish or republish without one, matching the client.
    """

    form = (getattr(settings, "FORMS", None) or {}).get("EDIT_PROJECT_ADDON") or {}
    return any(
        field.get("name") == "license" and (field.get("validation") or {}).get("required")
        for field in form.get("form_fields") or []
    )


def get_published_workspace_id(project_id, version):
    """A version's published workspace id, `{project_id}` for v1 (or None) or `{project_id}v{version}`: its Tapis
    system suffix and its directory under PORTAL_PROJECTS_PUBLISHED_ROOT_DIR and in archive paths.
    """

    suffix = f"v{version}" if version and version > 1 else ""
    return f"{project_id}{suffix}"


def get_published_system_id(project_id, version):
    """A version's published Tapis system id: `{PORTAL_PROJECTS_PUBLISHED_SYSTEM_PREFIX}.{workspace id}`."""

    return f"{settings.PORTAL_PROJECTS_PUBLISHED_SYSTEM_PREFIX}.{get_published_workspace_id(project_id, version)}"


def get_archive_zip_path(workspace_id):
    """Path of a workspace's ZIP relative to PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME (and the web mirror). Its
    files are under a top-level `{workspace_id}/` folder.
    """

    return f"archive/{workspace_id}/{workspace_id}_archive.zip"


def get_archive_croissant_path(workspace_id):
    """Path of the static croissant.json beside the workspace's ZIP, relative to the root system (and mirror)."""

    return f"archive/{workspace_id}/croissant.json"


def get_landing_page_path(project_id, version):
    """Landing-page path for the current version: the `index` route at `{prefix}.{workspace id}`. The client reads
    the system id from it, so it must name the version's own system, not v1's.
    """

    kwargs = {"project_id": project_id}
    if version and version > 1:
        kwargs["revision"] = version
    return reverse(f"{get_landing_namespace()}:index", kwargs=kwargs)


def get_publication_file_objs(publication):
    """Every file object on a Publication: root `value.fileObjs` plus each `tree` entity node's. Returns the stored
    dicts (mutable in place), not deduplicated.
    """

    file_objs = list(publication.value.get("fileObjs") or [])
    for node in (publication.tree or {}).get("nodes", []):
        file_objs.extend((node.get("value") or {}).get("fileObjs") or [])
    return file_objs
