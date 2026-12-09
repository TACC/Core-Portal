"""Helpers shared by the publish workflow and the public landing pages."""

import datetime
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import reverse

# The first archive app (PORTAL_PUBLICATION_ARCHIVE_APP_ID) version that writes the sha256 manifests the
# landing page's Croissant checksums come from, and that supports checksumOnly.
ARCHIVE_APP_CHECKSUM_MIN_VERSION = (0, 0, 3)

# The first archive app version that also writes the CSV/TSV header manifest the Croissant `recordSet`
# is built from (manifest-columns.txt).
ARCHIVE_APP_COLUMNS_MIN_VERSION = (0, 0, 4)


def archive_app_version_at_least(minimum):
    """Whether PORTAL_PUBLICATION_ARCHIVE_APP_VERSION is `minimum` (a tuple of ints) or later. False
    when it's unset or isn't a dotted version of integers."""

    try:
        version = tuple(int(part) for part in (settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION or "").split("."))
    except ValueError:
        return False
    return version >= minimum


def get_publisher_name():
    """PORTAL_PUBLICATION_PUBLISHER, trimmed, or None when it's unset or blank. settings.py
    defaults it to PORTAL_NAMESPACE, but a portal can still set it to None or "", and a nameless
    publisher would otherwise render as a JSON-LD `"name": null` or a `content="None"` meta tag, and
    be rejected by DataCite.
    """

    return (settings.PORTAL_PUBLICATION_PUBLISHER or "").strip() or None


def get_publication_date(base_meta):
    """Return a publication's "YYYY-MM-DD" publication date, or None when it has no usable one.

    publish_project stores it as `publicationDate`: a datetime in memory, or an ISO string (possibly
    with a time) once saved (DjangoJSONEncoder). Older publications may use `publication_date`.
    DataCite's Issued date and the landing page's `datePublished` both use this, so they always agree.
    """

    stored = base_meta.get("publicationDate") or base_meta.get("publication_date")
    if isinstance(stored, (datetime.date, datetime.datetime)):
        return stored.isoformat()[:10]
    if isinstance(stored, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", stored[:10]):
        return stored[:10]
    return None


def get_landing_namespace():
    """The URL namespace (portal/urls.py) a publication's landing page, and the files and documents
    it links to, are canonical under. "publications" (/published-datasets/) when
    PORTAL_PUBLICATION_DATACITE_URL_PREFIX points there, as DPMP's does; otherwise "public"
    (/public-data/), the mount Camino routes to the portal for every deployment.
    """

    prefix_path = urlsplit(settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX or "").path.rstrip("/")
    return "publications" if prefix_path == reverse("publications:index_fallback").rstrip("/") else "public"


def is_publication_license_required():
    """Whether the portal's project form (settings_forms.py's EDIT_PROJECT_ADDON, kept per deployment
    in Core-Portal-Deployments) marks `license` as required, as DPMP's does. The publication views
    then refuse to submit, publish or republish a project without one, matching the client's check.
    Portals whose form doesn't require it publish without a license as before.
    """

    form = (getattr(settings, "FORMS", None) or {}).get("EDIT_PROJECT_ADDON") or {}
    return any(
        field.get("name") == "license" and (field.get("validation") or {}).get("required")
        for field in form.get("form_fields") or []
    )


def get_published_workspace_id(project_id, version):
    """Return the `{project_id}` / `{project_id}v{version}` id publish_project
    (project_publish_operations.py) gives a version's published workspace: the suffix of its Tapis
    system id, its directory under PORTAL_PROJECTS_PUBLISHED_ROOT_DIR, and its directory in the
    archive job's paths. Version 1 (or no version) has no suffix; every republish gets its own
    `v{version}` workspace.
    """

    suffix = f"v{version}" if version and version > 1 else ""
    return f"{project_id}{suffix}"


def get_archive_zip_path(workspace_id):
    """Return the path, relative to PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME (and so to its web
    mirror), of the whole-publication ZIP the archive job builds for a published workspace
    (get_published_workspace_id). Every file in it is under a top-level `{workspace_id}/` folder.
    """

    return f"archive/{workspace_id}/{workspace_id}_archive.zip"


def get_archive_croissant_path(workspace_id):
    """Return the path, relative to PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME (and so to its web
    mirror), of the static Croissant JSON-LD written beside the archive job's ZIP
    (write_publication_croissant_file).
    """

    return f"archive/{workspace_id}/croissant.json"


def get_landing_page_path(project_id, version):
    """Return the landing-page path for a publication's current version: public_data/urls.py's
    `index` route, under get_landing_namespace()'s mount, at
    `{prefix}.{get_published_workspace_id(project_id, version)}`. The client app
    reads the published system id from this path, so it must name the version's own system: the
    bare `{prefix}.{project_id}` is version 1's system and would show version 1's files.
    """

    kwargs = {"project_id": project_id}
    if version and version > 1:
        kwargs["revision"] = version
    return reverse(f"{get_landing_namespace()}:index", kwargs=kwargs)


def get_publication_file_objs(publication):
    """Every file object stored on a Publication: root-level `value.fileObjs` plus each entity
    node's `value.fileObjs` in `tree`, the networkx node_link_data that publish_project's
    _add_values_to_tree fills in. The returned dicts are the ones stored on the publication, so
    callers can update them in place. Not deduplicated: a path can appear more than once.
    """

    file_objs = list(publication.value.get("fileObjs") or [])
    for node in (publication.tree or {}).get("nodes", []):
        file_objs.extend((node.get("value") or {}).get("fileObjs") or [])
    return file_objs
