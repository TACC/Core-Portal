import base64
import csv
import json
import logging
import posixpath
import re
from functools import partial
from io import StringIO

import networkx as nx
from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction

from portal.apps.projects.models.project_metadata import ProjectMetadata
from portal.apps.projects.schema_models import constants
from portal.apps.projects.workspace_operations.datacite_operations import (
    get_datacite_json,
    get_datacite_url,
    is_doi_under_shoulder,
    publish_datacite_doi,
    upsert_datacite_json,
)
from portal.apps.projects.workspace_operations.graph_operations import remove_trash_nodes
from portal.apps.projects.workspace_operations.shared_workspace_operations import remove_user
from portal.apps.publications.models import Publication, PublicationRequest
from portal.apps.publications.utils import (
    ARCHIVE_APP_CHECKSUM_MIN_VERSION,
    archive_app_version_at_least,
    get_archive_croissant_path,
    get_archive_zip_path,
    get_publication_file_objs,
    get_published_system_id,
    get_published_workspace_id,
)
from portal.apps.search.tasks import index_publication
from portal.libs.agave.utils import service_account, user_account

logger = logging.getLogger(__name__)

# The archive job hashes every published file on the storage system (no bytes pass through the portal) and writes
# `sha256sum` output here, relative to PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME. From app 0.0.3 it's written only
# if every file hashed, so an existing manifest is complete.
_SHA256_MANIFEST_PATH = "archive/{workspace_id}/manifest-sha256.txt"

# From app 0.0.3 the job also writes the ZIP's sha256 beside it as `<ZIP name>.sha256`, only if the ZIP built.

# One `sha256sum` line: digest, space, mode flag (" " or "*"), path. GNU prefixes "\\" if it escaped the path.
_SHA256_MANIFEST_LINE = re.compile(r"(\\?)([0-9a-fA-F]{64}) [ *](.+)")

# From app 0.0.4 the job also writes each CSV/TSV header here as `<base64 path> <base64 header>` lines, so
# `recordSet` can name columns without reading the files.
_COLUMNS_MANIFEST_PATH = "archive/{workspace_id}/manifest-columns.txt"

# Wider headers aren't stored: every column becomes a JSON-LD field on every render.
MAX_STORED_COLUMNS = 500

_COLUMN_DELIMITERS = {".csv": ",", ".tsv": "\t"}

_TERMINAL_JOB_STATES = ("FINISHED", "CANCELLED", "FAILED")
ARCHIVE_JOB_POLL_SECONDS = 60
# The app's limit is 120 minutes (maxMinutes), plus time queued.
_ARCHIVE_JOB_MAX_POLLS = 6 * 60


def _transfer_files(client, source_system_id, dest_system_id):

    service_client = service_account()

    source_system_files = client.files.listFiles(systemId=source_system_id, path="/")

    # Filter out the trash folder
    filtered_files = [file for file in source_system_files if file.name != settings.TAPIS_DEFAULT_TRASH_NAME]

    transfer_elements = [
        {"sourceURI": file.url, "destinationURI": f"tapis://{dest_system_id}/{file.path}"} for file in filtered_files
    ]

    transfer = service_client.files.createTransferTask(elements=transfer_elements)
    return transfer


def _transfer_cover_image(source_system_id, dest_system_id, cover_image_path):

    if not cover_image_path:
        logger.info("No cover image found for project, skipping transfer.")
        return None

    service_client = service_account()

    # Transfer the cover image to the destination system
    transfer_elements = [
        {
            "sourceURI": f"tapis://{source_system_id}/{cover_image_path}",
            "destinationURI": f"tapis://{dest_system_id}/{cover_image_path}",
        }
    ]

    transfer = service_client.files.createTransferTask(elements=transfer_elements)
    logger.info(f"Transfer task created for cover image: {transfer.uuid}")
    return transfer


def _check_transfer_status(service_client, transfer_task_id):
    transfer_details = service_client.files.getTransferTask(transferTaskId=transfer_task_id)
    return transfer_details.status


def _add_values_to_tree(project_id):
    project_meta = ProjectMetadata.get_project_by_id(project_id)
    prj_entities = ProjectMetadata.get_entities_by_project_id(project_id)

    entity_map = {entity.uuid: entity for entity in prj_entities}

    publication_tree: nx.DiGraph = nx.node_link_graph(project_meta.project_graph.value)

    publication_tree = remove_trash_nodes(publication_tree)

    for node_id in publication_tree:
        uuid = publication_tree.nodes[node_id]["uuid"]
        if uuid is not None:
            publication_tree.nodes[node_id]["value"] = entity_map[uuid].value
            publication_tree.nodes[node_id]["uuid"] = None  # Clear the uuid field

    return publication_tree


def publish_project_callback(
    review_project_id, published_project_id, archive_project_id, project_id=None, version=None
):
    service_client = service_account()
    try:
        update_and_cleanup_review_project(review_project_id, PublicationRequest.Status.APPROVED)
    except (ProjectMetadata.DoesNotExist, PublicationRequest.DoesNotExist):
        # A retried callback may find this already done; every step below is idempotent, so continue.
        logger.warning(f"Review project {review_project_id} was already approved and cleaned up; continuing.")

    # Make system public for listing
    service_client.systems.shareSystemPublic(systemId=published_project_id)

    # Files are in place, so the landing page and DOI can move to this version. Polls queued before this step
    # existed (no `project_id`) were already switched by publish_project. The page becomes indexable once the DOI
    # is findable (immediately under DEBUG, where DOIs stay drafts).
    if project_id and _switch_publication_to_version(project_id, version, published_project_id):
        if settings.DEBUG:
            _mark_publication_indexable(project_id, version)
        else:
            _queue_publish_publication_doi(project_id, version)

    # Create the ZIP (and sha256 manifest) in a separately retried task, so a submit error can't retry this
    # callback and queue the DOI publish twice.
    submit_publication_archive_job.apply_async(
        args=[archive_project_id], kwargs={"project_id": project_id, "version": version}
    )


def _switch_publication_to_version(project_id, version, published_system_id):
    """Point the Publication row (landing page, file routes, sitemap) and search index at `version`, using the
    graph and metadata stored on its published system. Returns False, changing nothing, if a newer version is live.
    """

    current = Publication.objects.filter(project_id=project_id).first()
    if current and version is not None and current.version > version:
        logger.warning(f"Not switching publication {project_id} to v{version}: v{current.version} is already live.")
        return False

    published_project = ProjectMetadata.get_project_by_id(published_system_id)
    publication_values = {
        "value": published_project.value,
        "tree": published_project.project_graph.value,
        "version": version,
        # Belongs to the version it was computed for; this one's is loaded after its archive job.
        "archive_sha256": "",
        "archive_size": None,
    }
    Publication.objects.update_or_create(
        project_id=project_id,
        defaults=publication_values,
        # A first publish stays noindex until its DOI is findable; a republish keeps its value (DOI resolves).
        create_defaults={**publication_values, "is_indexable": False},
    )
    # The old static croissant.json's checksums no longer match the files served; the new one is written once
    # checksums load.
    if current and version is not None and current.version != version:
        delete_publication_croissant.apply_async(args=[project_id, current.version])
    index_publication(project_id)
    logger.info(f"Publication {project_id} now serves v{version}.")
    return True


def _unescape_manifest_path(path):
    """Undo GNU `sha256sum`'s escaping of a path containing a backslash, newline or CR."""

    return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r"}.get(m.group(1), m.group(1)), path)


def _parse_sha256_manifest(content, workspace_id):
    """Map each file path (relative to its published system) to its lowercase sha256 from the manifest, whose paths
    are prefixed `{workspace_id}/`. Other directories and unparseable lines are skipped.
    """

    prefix = f"{workspace_id}/"
    hashes = {}
    # Not splitlines(), which also splits on characters legal in filenames; real newlines are escaped.
    for line in content.split("\n"):
        match = _SHA256_MANIFEST_LINE.fullmatch(line)
        if not match:
            continue
        escaped, digest, path = match.groups()
        if escaped:
            path = _unescape_manifest_path(path)
        if path.startswith(prefix):
            hashes[path[len(prefix) :]] = digest.lower()
    return hashes


def _read_root_file(path, description, encoding="utf-8"):
    """Decoded contents of `path` on the published root system, or None (logged) if it can't be read."""

    system = settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME
    try:
        content = service_account().files.getContents(systemId=system, path=path)
    except Exception as e:
        logger.info(f"No {description} at {system}/{path}: {e}")
        return None
    return content.decode(encoding, errors="replace")


def _read_sha256_manifest(workspace_id):
    """Fetch and parse the sha256 manifest, or None if absent (app < 0.0.3, a hash failed, or the job didn't get
    that far)."""

    content = _read_root_file(_SHA256_MANIFEST_PATH.format(workspace_id=workspace_id), "sha256 manifest")
    return None if content is None else _parse_sha256_manifest(content, workspace_id)


def _parse_columns_manifest(content, workspace_id):
    """Map each CSV/TSV path to its columns (`[{"name": ...}]`, as FileObj.columns) from the columns manifest,
    parsing headers as CSV or TSV by extension. Skips undecodable lines, other directories or types, headers with no
    named column, and headers over MAX_STORED_COLUMNS.
    """

    prefix = f"{workspace_id}/"
    columns = {}
    for line in content.split("\n"):
        parts = line.split(" ")
        if len(parts) != 2:
            continue
        try:
            path = base64.b64decode(parts[0], validate=True).decode("utf-8")
            # utf-8-sig drops spreadsheet exports' byte-order mark.
            header = base64.b64decode(parts[1], validate=True).decode("utf-8-sig")
        except (ValueError, UnicodeDecodeError):
            continue
        delimiter = _COLUMN_DELIMITERS.get(posixpath.splitext(path)[1].lower())
        if not path.startswith(prefix) or delimiter is None:
            continue
        names = [name.strip() for name in next(csv.reader([header], delimiter=delimiter), [])]
        names = [name for name in names if name]
        if len(names) > MAX_STORED_COLUMNS:
            logger.warning(f"Not storing the {len(names)} columns of {path}: over {MAX_STORED_COLUMNS}.")
            continue
        if names:
            columns[path[len(prefix) :]] = [{"name": name} for name in names]
    return columns


def _read_columns_manifest(workspace_id):
    """Fetch and parse the columns manifest, or None if absent (app < 0.0.4, or the job didn't get that far)."""

    path = _COLUMNS_MANIFEST_PATH.format(workspace_id=workspace_id)
    content = _read_root_file(path, "columns manifest", encoding="ascii")
    return None if content is None else _parse_columns_manifest(content, workspace_id)


def _read_archive_checksum(workspace_id):
    """The ZIP's (sha256, size), from its `.sha256` file and a listing, or None if either is missing or the file
    isn't one `sha256sum` line for that ZIP. Size is None if the listing omits it.
    """

    system = settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME
    zip_path = get_archive_zip_path(workspace_id)
    content = _read_root_file(f"{zip_path}.sha256", "archive checksum")
    if content is None:
        return None
    try:
        listing = service_account().files.listFiles(systemId=system, path=zip_path)
    except Exception as e:
        logger.info(f"No archive at {system}/{zip_path}: {e}")
        return None
    match = _SHA256_MANIFEST_LINE.fullmatch(content.rstrip("\n"))
    if not match or match.group(1) or match.group(3) != zip_path.rsplit("/", 1)[-1]:
        logger.warning(f"Ignoring malformed archive checksum for {system}/{zip_path}.")
        return None
    size = getattr(listing[0], "size", None) if listing else None
    return match.group(2).lower(), size


@shared_task(bind=True, queue="default")
def load_publication_file_checksums(self, project_id: str, version: int | None = None):
    """Store each file's sha256 from the archive job's manifest on its file object (FileObj.sha256), as Croissant
    requires per file. Files missing from the manifest stay unhashed, and the page omits conformsTo.

    Also stores the ZIP's sha256 and size (archive_sha256/archive_size), which add it to `distribution`, and each
    CSV/TSV's columns (FileObj.columns), which give it a `recordSet`.
    """

    publication = Publication.objects.get(project_id=project_id)
    version = version or publication.version
    workspace_id = get_published_workspace_id(project_id, version)
    hashes = _read_sha256_manifest(workspace_id)
    archive = _read_archive_checksum(workspace_id)
    columns = _read_columns_manifest(workspace_id) or {}
    if not hashes:
        logger.warning(
            f"No sha256 checksums available for publication {project_id} v{version}; its files stay "
            "unhashed (and its landing page without Croissant conformsTo) until the archive job's "
            "manifest exists -- see the compute_publication_checksums management command."
        )
    if not archive:
        logger.info(f"No archive checksum available for publication {project_id} v{version}.")
    if not hashes and not archive and not columns:
        return

    with transaction.atomic():
        publication = Publication.objects.select_for_update().get(project_id=project_id)
        # Don't attach one version's manifest to a newer version.
        if publication.version != version:
            logger.warning(
                f"Publication {project_id} is now v{publication.version}; discarding v{version}'s checksums."
            )
            return
        stored, stored_columns, unhashed = 0, 0, set()
        for file_obj in get_publication_file_objs(publication) if hashes or columns else []:
            path = (file_obj.get("path") or "").strip("/")
            if file_obj.get("type") != "file" or not path:
                continue
            if path in columns and file_obj.get("columns") != columns[path]:
                file_obj["columns"] = columns[path]
                stored_columns += 1
            if not hashes:
                continue
            if path in hashes:
                if file_obj.get("sha256") != hashes[path]:
                    file_obj["sha256"] = hashes[path]
                    stored += 1
            else:
                unhashed.add(path)
        update_fields = ["value", "tree"] if stored or stored_columns else []
        if archive and (publication.archive_sha256, publication.archive_size) != archive:
            publication.archive_sha256, publication.archive_size = archive
            update_fields += ["archive_sha256", "archive_size"]
        if update_fields:
            publication.save(update_fields=[*update_fields, "last_updated"])

    logger.info(
        f"Stored {stored} sha256 checksum(s) and {stored_columns} file(s)' columns for publication "
        f"{project_id} v{version}."
    )
    if unhashed:
        logger.warning(
            f"{len(unhashed)} file(s) of publication {project_id} v{version} aren't in its sha256 "
            f"manifest (e.g. {sorted(unhashed)[0]}) and stay unhashed."
        )
    write_publication_croissant.apply_async(args=[project_id, version])


def write_publication_croissant_file(publication):
    """Write the publication's Croissant JSON-LD (as PublicationCroissantView serves it) beside its ZIP for the web
    mirror. Returns the path, or None if skipped: not published and indexable, not Croissant-conformant, or no web
    mirror (the same conditions as `subjectOf`). Raises on Tapis errors, and SchemaOrgValidationError when no
    Dataset can be built.
    """

    from portal.apps.public_data.schema_org import get_schema_org_json

    label = f"{publication.project_id} v{publication.version}"
    if not (publication.is_published and publication.is_indexable):
        logger.info(f"Not writing croissant.json for {label}: it isn't published and indexable.")
        return None
    if not settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL:
        logger.info(f"Not writing croissant.json for {label}: there's no web mirror to serve it.")
        return None
    schema_org_json = get_schema_org_json(publication, publication.project_id, None, file_sets=True)
    if "conformsTo" not in schema_org_json:
        logger.info(f"Not writing croissant.json for {label}: its metadata doesn't conform to Croissant yet.")
        return None

    system = settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME
    path = get_archive_croissant_path(get_published_workspace_id(publication.project_id, publication.version))
    with StringIO() as f:
        json.dump(schema_org_json, f, ensure_ascii=False, indent=2)
        f.seek(0)
        f.name = "croissant.json"
        service_account().files.insert(systemId=system, path=f"/{path}", file=f)
    logger.info(f"Wrote Croissant metadata for {label} to {system}/{path}.")
    return path


def delete_publication_croissant_file(project_id, version):
    """Remove a version's static croissant.json, if any; returns whether one was removed. Raises on Tapis errors."""

    system = settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME
    path = get_archive_croissant_path(get_published_workspace_id(project_id, version))
    client = service_account()
    try:
        client.files.listFiles(systemId=system, path=f"/{path}")
    except Exception:
        return False
    client.files.delete(systemId=system, path=f"/{path}")
    logger.info(f"Removed {system}/{path}.")
    return True


@shared_task(bind=True, max_retries=3, queue="default")
def write_publication_croissant(self, project_id: str, version: int | None = None):
    """Queue-able write_publication_croissant_file for `version` (default: live), retried on Tapis errors. Queued
    after checksums load and after indexing is enabled; it's skipped until both, so the later one writes it.
    """

    from portal.apps.public_data.schema_org import SchemaOrgValidationError

    publication = Publication.objects.filter(project_id=project_id).first()
    if publication is None or (version is not None and publication.version != version):
        logger.info(f"Not writing croissant.json for {project_id} v{version}: it isn't the live version.")
        return
    try:
        write_publication_croissant_file(publication)
    except SchemaOrgValidationError as e:
        logger.error(f"Not writing croissant.json for {project_id}: {e}")
    except Exception as e:
        if self.request.retries >= self.max_retries:
            logger.error(
                f"Gave up writing croissant.json for {project_id}: {e}. Rewrite it with "
                f"`update_datacite_metadata {project_id}`."
            )
            raise
        logger.warning(f"Could not write croissant.json for {project_id} (attempt {self.request.retries + 1}): {e}")
        raise self.retry(exc=e, countdown=60 * 2**self.request.retries)


@shared_task(bind=True, max_retries=3, queue="default")
def delete_publication_croissant(self, project_id: str, version: int):
    """Queue-able delete_publication_croissant_file, retried on a Tapis error."""

    try:
        delete_publication_croissant_file(project_id, version)
    except Exception as e:
        logger.warning(f"Could not remove {project_id} v{version}'s croissant.json: {e}")
        raise self.retry(exc=e, countdown=60 * 2**self.request.retries)


@shared_task(bind=True, queue="default")
def poll_publication_archive_job(self, job_uuid, project_id, version=None, attempt=1):
    """Wait for the archive job to end, then load its sha256 manifest and ZIP checksum regardless of job status:
    each is written only if its step succeeded, so either is trustworthy.
    """

    try:
        status = service_account().jobs.getJobStatus(jobUuid=job_uuid).status
    except Exception as e:
        logger.warning(f"Could not get status of archive job {job_uuid} for publication {project_id}: {e}")
        status = None

    if status in _TERMINAL_JOB_STATES:
        if status != "FINISHED":
            logger.warning(f"Archive job {job_uuid} for publication {project_id} ended {status}.")
        load_publication_file_checksums(project_id, version)
        return

    if attempt >= _ARCHIVE_JOB_MAX_POLLS:
        logger.error(
            f"Gave up waiting for archive job {job_uuid} (last status {status}) for publication "
            f"{project_id}; load its checksums later with `compute_publication_checksums "
            f"--load-only {project_id}`."
        )
        return
    self.apply_async(
        args=[job_uuid, project_id, version], kwargs={"attempt": attempt + 1}, countdown=ARCHIVE_JOB_POLL_SECONDS
    )


@shared_task(bind=True, max_retries=5, queue="default")
def submit_publication_archive_job(self, archive_project_id, project_id=None, version=None):
    """Submit the archive job, then queue poll_publication_archive_job to load its checksums. Retried here (with
    backoff) rather than in the callback, so a submit error doesn't re-run the callback's earlier steps.

    Without `project_id`/`version` (polls queued before the checksum step existed) the job isn't polled; backfill
    with compute_publication_checksums. Skipped when PORTAL_PUBLICATION_ARCHIVE_APP_ID is unset (local dev).
    """

    if not settings.PORTAL_PUBLICATION_ARCHIVE_APP_ID:
        logger.info(
            f"Not archiving {archive_project_id}: PORTAL_PUBLICATION_ARCHIVE_APP_ID isn't set, so its ZIP, "
            "checksum manifests and Ranch copy won't be made."
        )
        return

    try:
        archive_job = archive_publication_files(archive_project_id)
    except Exception as e:
        if self.request.retries >= self.max_retries:
            logger.error(
                f"Gave up submitting the archive job for {archive_project_id}: {e}. Its ZIP, checksum "
                f"manifests and Ranch copy weren't made; submit it again with "
                f"archive_publication_files({archive_project_id!r}) in a Django shell, then load its "
                f"checksums with `compute_publication_checksums --load-only {project_id}` once it ends."
            )
            raise
        logger.warning(
            f"Could not submit the archive job for {archive_project_id} (attempt {self.request.retries + 1} "
            f"of {self.max_retries + 1}): {e}"
        )
        raise self.retry(exc=e, countdown=60 * 2**self.request.retries)

    if not project_id:
        return
    # Outside the retry, which would submit a second job.
    try:
        poll_publication_archive_job.apply_async(
            args=[archive_job.uuid, project_id, version], countdown=ARCHIVE_JOB_POLL_SECONDS
        )
    except Exception:
        logger.exception(
            f"Submitted archive job {archive_job.uuid} for publication {project_id}, but couldn't queue "
            f"its checksum poll; load its checksums with `compute_publication_checksums --load-only "
            f"{project_id}` once it ends."
        )


def publication_request_callback(
    user_access_token, source_workspace_id, review_workspace_id, source_system_id, review_system_id
):
    service_client = service_account()

    publication_reviewers = (
        get_user_model()
        .objects.filter(groups__name=settings.PORTAL_PUBLICATION_REVIEWERS_GROUP_NAME)
        .values_list("username", flat=True)
    )

    with transaction.atomic():
        # Commented out cleanup to prevent breaking admin role functionality
        # user_client.systems.unShareSystem(systemId=source_system_id, users=[portal_admin_username])
        # user_client.systems.revokeUserPerms(
        #     systemId=source_system_id, userName=portal_admin_username, permissions=["READ", "MODIFY", "EXECUTE"]
        # )
        # user_client.files.deletePermissions(systemId=source_system_id, username=portal_admin_username, path="/")
        # logger.info(f'Removed service account from workspace {source_workspace_id}')

        # Add reviewers to review workspace
        from portal.apps.projects.workspace_operations.shared_workspace_operations import add_user_to_workspace

        for reviewer in publication_reviewers:
            add_user_to_workspace(
                service_client,
                review_workspace_id,
                reviewer,
                "reader",
                f"{settings.PORTAL_PROJECTS_REVIEW_SYSTEM_PREFIX}.{review_workspace_id}",
                settings.PORTAL_PROJECTS_ROOT_REVIEW_SYSTEM_NAME,
            )
            logger.info(f"Added reviewer {reviewer} to review system {review_system_id}")

        if not settings.DEBUG:
            send_publication_in_review_email_to_authors.apply_async(args=[source_system_id])
            send_publication_submitted_for_review_email_to_reviewers.apply_async(args=[review_system_id])


def upload_metadata_file(project_id: str, project_json: str):
    """
    Upload the metadata file for a project. The uploaded file will appear at:
    tapis://{PUBLISHED_ROOT_SYSTEM}/archive/{PROJECT_ID}_metadata.json
    """
    published_root = settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME
    upload_name = f"{project_id}_metadata.json"
    upload_full_path = f"/archive/{project_id}/{upload_name}"
    client = service_account()
    client.files.mkdir(systemId=published_root, path=f"/archive/{project_id}")
    with StringIO() as f:
        json.dump(project_json, f, ensure_ascii=False, indent=4, cls=DjangoJSONEncoder)
        f.seek(0)
        f.name = upload_name
        client.files.insert(systemId=published_root, path=upload_full_path, file=f)
    logger.debug("Created metadata file for %s at tapis://%s/%s", project_id, published_root, upload_full_path)


def archive_publication_files(project_id: str, checksum_only: bool = False, hash_archive: bool = False):
    """
    Run a Tapis job to create a ZIP archive of published files that includes metadata, plus sha512/sha256
    manifests and the ZIP's sha256. `checksum_only` writes just the sha256 manifest (no ZIP or Ranch transfer) for
    backfills; adding `hash_archive` also re-hashes the existing ZIP.
    """

    # checksumOnly needs app 0.0.3; older apps ignore it and re-run the full archive and Ranch transfer.
    if checksum_only and not archive_app_version_at_least(ARCHIVE_APP_CHECKSUM_MIN_VERSION):
        raise ValueError(
            f"Archive app version {settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION or ''!r} doesn't support "
            f"checksumOnly (needs {'.'.join(map(str, ARCHIVE_APP_CHECKSUM_MIN_VERSION))}+) and would re-run "
            "the full archive and Ranch transfer instead."
        )

    client = service_account()
    published_root_system = settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME
    published_root_dir = client.systems.getSystem(systemId=published_root_system).rootDir

    job_body = {
        "name": f"{settings.PORTAL_NAMESPACE.lower()}-archive-publication-{project_id}",
        "appId": settings.PORTAL_PUBLICATION_ARCHIVE_APP_ID,
        "appVersion": settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION,
        "description": f"Archive {settings.PORTAL_NAMESPACE} publication",
        "fileInputs": [],
        "parameterSet": {
            "appArgs": [],
            "schedulerOptions": [],
            "envVariables": [
                {"key": "publishedRootDir", "value": published_root_dir},
                {"key": "projectId", "value": project_id},
                {
                    "key": "ranchSystemId",
                    "value": settings.PORTAL_PUBLICATION_RANCH_SYSTEM_ID,
                },
                {
                    "key": "ranchArchiveRootDir",
                    "value": "/",
                },
                *([{"key": "checksumOnly", "value": "true"}] if checksum_only else []),
                *([{"key": "hashArchive", "value": "true"}] if checksum_only and hash_archive else []),
            ],
        },
        "tags": [f"portalName:{settings.PORTAL_NAMESPACE.lower()}"],
    }
    res = client.jobs.submitJob(**job_body)
    return res


@shared_task(bind=True, max_retries=3, queue="default")
def publish_project(self, project_id: str, version: int | None = 1, reviewer: str | None = None):

    review_system_prefix = settings.PORTAL_PROJECTS_REVIEW_SYSTEM_PREFIX

    published_workspace_id = get_published_workspace_id(project_id, version)
    published_system_id = get_published_system_id(project_id, version)
    review_system_id = f"{review_system_prefix}.{project_id}"
    source_project_id = f"{settings.PORTAL_PROJECTS_SYSTEM_PREFIX}.{project_id}"

    # A DOI minted in this run but not yet saved on the source project. A later failure rolls back the transaction,
    # so it's saved again outside it and a retry updates this draft instead of minting another.
    new_doi = None
    try:
        with transaction.atomic():
            project_meta = ProjectMetadata.get_project_by_id(review_system_id)
            publication_tree: nx.DiGraph = nx.node_link_graph(project_meta.project_graph.value)

            publication_tree.nodes["NODE_ROOT"]["value"]["projectId"] = published_system_id

            published_project = ProjectMetadata.get_project_by_id(published_system_id)

            source_project = ProjectMetadata.get_project_by_id(source_project_id)
            # Keep the first publish's date on every republish (for datePublished, citation and DataCite Issued);
            # changes show in `version`/`dateModified`. Written into the tree for get_datacite_json. Older
            # publications without it use their Publication row's `created`; a first publish uses its system's.
            existing_publication = Publication.objects.filter(project_id=project_id).first()
            publication_date = (
                source_project.value.get("publicationDate")
                or (existing_publication and existing_publication.created)
                or published_project.created
            )
            publication_tree.nodes["NODE_ROOT"]["value"]["publicationDate"] = publication_date

            try:
                # Mint a DataCite DOI
                existing_doi = source_project.value.get("doi", None)
                logger.info(f"Attempting to mint DataCite DOI for project {project_id}, existing DOI: {existing_doi}")

                if existing_doi and not settings.DEBUG:
                    # Sent later with the URL and publish event by publish_publication_doi, once files are in
                    # place. Under DEBUG the DOI is never findable, so the draft is updated here.
                    doi = existing_doi
                    logger.info(f"Reusing DataCite DOI {doi} for project {project_id}; it's updated after transfer.")
                elif existing_doi and not is_doi_under_shoulder(existing_doi):
                    # Another DataCite account's DOI (e.g. prod's in pprd): it can't be updated, so reuse it as is.
                    doi = existing_doi
                    logger.warning(
                        f"Reusing DOI {doi} for project {project_id} without updating it: it isn't under this "
                        f"portal's DataCite prefix {settings.PORTAL_PUBLICATION_DATACITE_SHOULDER}."
                    )
                else:
                    datacite_json = get_datacite_json(publication_tree, project_id, version)
                    datacite_resp = upsert_datacite_json(datacite_json, doi=existing_doi)
                    doi = datacite_resp["data"]["id"]
                    if doi != existing_doi:
                        new_doi = doi
                    logger.info(f"Successfully minted DataCite DOI for project {project_id}: {doi}")
            except Exception as e:
                logger.error(f"Error minting DataCite DOI for project {project_id}: {e}")
                raise Exception(f"Error minting DOI for project {project_id}: {e}")

            # Update project metadata with datacite doi
            source_project.value["doi"] = doi
            source_project.value["publicationDate"] = publication_date
            source_project.save()

            publication_tree.nodes["NODE_ROOT"]["version"] = version
            publication_tree.nodes["NODE_ROOT"]["value"]["doi"] = doi
            # Read by _switch_publication_to_version once files are in place.
            ProjectMetadata.objects.create(
                name=constants.PROJECT_GRAPH,
                base_project=published_project,
                value=nx.node_link_data(publication_tree),
            )
            published_project.value["doi"] = doi
            published_project.value["publicationDate"] = publication_date
            published_project.save()

            # The Publication row, search index and DOI switch in publish_project_callback after the transfer,
            # so they never point at missing files.

            upload_metadata_file(published_workspace_id, nx.node_link_data(publication_tree))

            # transfer files
            client = service_account()
            transfer = _transfer_files(client, review_system_id, published_system_id)
            _transfer_cover_image(
                settings.PORTAL_PROJECTS_ROOT_REVIEW_SYSTEM_NAME,
                settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME,
                project_meta.value.get("coverImage", None),
            )

            # On commit, so the callback never runs before the graph/DOI commit, and a rollback queues nothing.
            transaction.on_commit(
                partial(
                    poll_tapis_file_transfer.apply_async,
                    args=(transfer.uuid, False),
                    kwargs={
                        "review_project_id": review_system_id,
                        "published_project_id": published_system_id,
                        "archive_project_id": published_workspace_id,
                        "project_id": project_id,
                        "version": version,
                    },
                    countdown=30,
                )
            )

            if not settings.DEBUG:
                transaction.on_commit(
                    partial(send_publication_accepted_email_to_authors.apply_async, args=[project_id])
                )
                transaction.on_commit(
                    partial(
                        send_publication_reviewed_email_to_reviewers.apply_async,
                        args=[project_id, "APPROVED", reviewer],
                    )
                )
    except Exception:
        if new_doi:
            _record_minted_doi(source_project_id, new_doi)
        raise


def get_publish_doi_update(publication: Publication) -> tuple[str | None, dict | None]:
    """The `url` and `metadata` for the DOI's `publish` event: the live version's metadata rebuilt from its tree, or
    just its URL if the metadata can't be built.
    """

    project_id, version = publication.project_id, publication.version
    try:
        return None, get_datacite_json(nx.node_link_graph(publication.tree), project_id, version)
    except Exception:
        logger.exception(
            f"Could not build DataCite metadata for {project_id} v{version}; publishing its DOI with its URL "
            f"only. Run `update_datacite_metadata {project_id}` once the metadata is fixed."
        )
        return get_datacite_url(project_id, version), None


@shared_task(bind=True, max_retries=5, queue="default")
def publish_publication_doi(self, project_id: str, doi: str, version: int | None = None):
    """Make the DOI findable, then mark the landing page indexable. Queued by publish_project_callback after the
    transfer. Also moves the DOI URL to `version`'s page and sends its metadata, unless a newer version is live.
    Retried with backoff; if retries run out, `withdraw_publication --restore` does the same.

    A DOI outside this portal's prefix (e.g. prod's in pprd) is skipped and the page marked indexable, as under DEBUG.
    """

    if not is_doi_under_shoulder(doi):
        logger.warning(
            f"Not publishing DOI {doi} for project {project_id}: it isn't under this portal's DataCite "
            f"prefix {settings.PORTAL_PUBLICATION_DATACITE_SHOULDER}. Marking the page indexable without it."
        )
        _mark_publication_indexable(project_id, version)
        return

    url = None
    metadata = None
    publication = (
        Publication.objects.filter(project_id=project_id, version=version).first() if version is not None else None
    )
    if publication:
        # Rebuilt from the live version, so a republish's metadata reaches DataCite together with its URL.
        url, metadata = get_publish_doi_update(publication)
    try:
        publish_datacite_doi(doi, url=url, metadata=metadata)
    except Exception as e:
        logger.error(
            f"Error publishing DataCite DOI {doi} for project {project_id} (attempt {self.request.retries + 1} of "
            f"{self.max_retries + 1}): {e}. If retries run out, run `withdraw_publication --restore {project_id}`."
        )
        raise self.retry(exc=e, countdown=60 * 2**self.request.retries)
    logger.info(f"DataCite DOI {doi} for project {project_id} is now findable.")
    _mark_publication_indexable(project_id, version)


def _mark_publication_indexable(project_id: str, version: int | None):
    """Make the page indexable and sitemap-listed, only for `version` so a stale task can't expose a newer
    republish early. update(), not save(), so last_updated (<lastmod>) is unchanged.
    """

    publications = Publication.objects.filter(project_id=project_id, is_published=True)
    if version is not None:
        publications = publications.filter(version=version)
    if publications.update(is_indexable=True):
        logger.info(f"Publication {project_id} v{version} is now indexable.")
        write_publication_croissant.apply_async(args=[project_id, version])
    else:
        logger.warning(
            f"Not marking publication {project_id} v{version} indexable: it's withdrawn, missing, or now a "
            "different version."
        )


def _queue_publish_publication_doi(project_id: str, version: int | None = None):
    """Queue publish_publication_doi. Findability is irreversible, so the DOI is read from the committed, published
    row: a rolled-back publish or a withdrawn publication is skipped.
    """

    publication = Publication.objects.filter(project_id=project_id, is_published=True).first()
    doi = publication.value.get("doi") if publication else None
    if not doi:
        logger.error(
            f"Not making a DOI findable for project {project_id}: no published publication with a DOI. "
            f"If it should be findable, run `withdraw_publication --restore {project_id}`."
        )
        return
    publish_publication_doi.apply_async(args=[project_id, doi], kwargs={"version": version})


def _record_minted_doi(source_project_id: str, doi: str):
    """Save a DOI minted by a failed publish_project run onto the source project, so a retry reuses it. Logs rather
    than raises, so the original exception isn't masked.
    """

    try:
        source_project = ProjectMetadata.get_project_by_id(source_project_id)
        source_project.value["doi"] = doi
        source_project.save()
        logger.info(f"Saved DOI {doi} on {source_project_id} after a failed publish, for reuse on retry.")
    except Exception:
        logger.exception(f"Could not save DOI {doi} on {source_project_id}; a retry will mint a new one.")


# =======
#         if not settings.DEBUG:
#             send_publication_accepted_email_to_authors.apply_async(args=[project_id])
#             send_publication_reviewed_email_to_reviewers.apply_async(args=[project_id, "APPROVED", reviewer])
# >>>>>>> main


@shared_task(bind=True, max_retries=3, queue="default")
def copy_graph_and_files_for_review_system(
    self, user_access_token, source_workspace_id, review_workspace_id, source_system_id, review_system_id
):
    logger.info(f"Starting copy task for system {source_system_id} to system {review_system_id}")

    with transaction.atomic():
        pub_tree = _add_values_to_tree(source_system_id)

        pub_tree.nodes["NODE_ROOT"]["value"]["projectId"] = review_system_id

        graph_model_value = nx.node_link_data(pub_tree)
        review_project = ProjectMetadata.get_project_by_id(review_system_id)

        ProjectMetadata.objects.update_or_create(
            name=constants.PROJECT_GRAPH,
            base_project=review_project,
            defaults={"value": graph_model_value},
        )

        client = user_account(user_access_token)
        transfer = _transfer_files(client, source_system_id, review_system_id)
        _transfer_cover_image(
            settings.PORTAL_PROJECTS_ROOT_SYSTEM_NAME,
            settings.PORTAL_PROJECTS_ROOT_REVIEW_SYSTEM_NAME,
            review_project.value.get("coverImage", None),
        )

        logger.info(f"Transfer task submmited with id {transfer.uuid}")

        poll_tapis_file_transfer.apply_async(
            args=(transfer.uuid, True),
            kwargs={
                "user_access_token": user_access_token,
                "source_workspace_id": source_workspace_id,
                "review_workspace_id": review_workspace_id,
                "source_system_id": source_system_id,
                "review_system_id": review_system_id,
            },
            countdown=30,
        )


@shared_task(bind=True, queue="default")
def poll_tapis_file_transfer(self, transfer_task_id, is_review, **kwargs):
    logger.info(f"Starting post transfer task for transfer id {transfer_task_id} with arguments: {kwargs}")

    try:
        service_client = service_account()

        # Check the transfer status
        transfer_status = _check_transfer_status(service_client, transfer_task_id)

        # Handle pending or in-progress transfer
        if transfer_status in ["PENDING", "IN_PROGRESS"]:
            logger.info(
                f"Transfer {transfer_task_id} is still pending with status {transfer_status}, retrying in 30 seconds."
            )
            self.apply_async(args=(transfer_task_id, is_review), kwargs=kwargs, countdown=30)
            return

        # Handle completed transfer
        elif transfer_status == "COMPLETED":
            logger.info(f"Transfer {transfer_task_id} completed successfully with arguments: {kwargs}")

            # Call the callback function with any passed arguments
            if is_review:
                publication_request_callback(**kwargs)
            else:
                publish_project_callback(**kwargs)

        else:
            logger.error(f"Error processing transfer {transfer_task_id}: Transfer status is {transfer_status}")
            raise Exception(f"Transfer {transfer_task_id} failed with status {transfer_status}")

    except Exception as e:
        logger.error(f"Error processing transfer {transfer_task_id} with arguments {kwargs}: {e}")
        self.retry(exc=e, countdown=30)


@transaction.atomic
def update_and_cleanup_review_project(review_project_id: str, status: PublicationRequest.Status):

    client = service_account()

    workspace_id = review_project_id.split(f"{settings.PORTAL_PROJECTS_REVIEW_SYSTEM_PREFIX}.")[1]

    # update the publication request
    review_project = ProjectMetadata.get_project_by_id(review_project_id)
    pub_request = PublicationRequest.objects.get(
        review_project=review_project, status=PublicationRequest.Status.PENDING
    )
    pub_request.status = status
    pub_request.save()

    logger.info(f"Updated publication request for review project {review_project_id} to {status}.")

    # delete the review project and data inside it
    reviewers = pub_request.reviewers.all()

    for reviewer in reviewers:
        try:
            remove_user(
                client,
                workspace_id,
                reviewer.username,
                review_project_id,
                settings.PORTAL_PROJECTS_ROOT_REVIEW_SYSTEM_NAME,
            )
            logger.info(f"Removed reviewer {reviewer.username} from review system {review_project_id}")
        except Exception:
            logger.error(f"Error removing reviewer {reviewer.username} from review system {review_project_id}")
            continue

    client.files.delete(systemId=review_project_id, path="/")
    client.systems.deleteSystem(systemId=review_project_id)
    review_project_graph = ProjectMetadata.objects.get(name=constants.PROJECT_GRAPH, base_project=review_project)
    review_project_graph.delete()
    review_project.delete()

    logger.info(f"Deleted review project {review_project_id} and its associated data.")


def get_project_user_emails(project_id):
    """Return a list of emails for users in a project."""
    prj = ProjectMetadata.get_project_by_id(project_id)
    return [user["email"] for user in prj.value["authors"] if user.get("email")]


def get_reviewer_emails():
    """Return a list of emails for reviewers."""
    reviewers = get_user_model().objects.filter(groups__name=settings.PORTAL_PUBLICATION_REVIEWERS_GROUP_NAME)
    return [reviewer.email for reviewer in reviewers if reviewer.email]


@shared_task(bind=True, queue="default")
def send_publication_accepted_email_to_authors(self, project_id):
    """
    Alert project authors that their request has been accepted.
    """
    user_emails = get_project_user_emails(f"{settings.PORTAL_PROJECTS_SYSTEM_PREFIX}.{project_id}")
    for user_email in user_emails:
        email_body = f"""
            <p>Hello,</p>
            <p>
                Congratulations! The following project has been accepted for publication:
                <br/>
                <b>{project_id}</b>
                <br/>
            </p>
            <p>
            Your publication should appear in the portal within 1 business day.
            </p>

            This is a programmatically generated message. Do NOT reply to this message.
            """

        send_mail(
            f"{settings.PORTAL_PUBLICATION_PUBLISHER} Alert: Your Publication Request has been Accepted",
            email_body,
            settings.DEFAULT_FROM_EMAIL,
            [user_email],
            html_message=email_body,
        )


@shared_task(bind=True, queue="default")
def send_publication_rejected_email_to_authors(self, project_id: str):
    """
    Alert project authors that their request has been rejected.
    """
    user_emails = get_project_user_emails(project_id)
    for user_email in user_emails:
        email_body = f"""
            <p>Hello,</p>
            <p>
                The following dataset has received a revision request:
                <br/>
                <b>{project_id}</b>
                <br/>
            </p>
            <p>
            You are welcome to revise this dataset and re-submit for publication.
            </p>

            This is a programmatically generated message. Do NOT reply to this message.
            """

        send_mail(
            f"{settings.PORTAL_PUBLICATION_PUBLISHER} Alert: Your Dataset needs revision",
            email_body,
            settings.DEFAULT_FROM_EMAIL,
            [user_email],
            html_message=email_body,
        )


@shared_task(bind=True, queue="default")
def send_publication_in_review_email_to_authors(self, project_id):
    """
    Alert dataset authors that their dataset is in review.
    """
    user_emails = get_project_user_emails(project_id)

    logger.info(f"Sending publication review email to {user_emails}")

    for user_email in user_emails:
        email_body = f"""
            <p>Hello,</p>
            <p>
                Your dataset is currently in review.
                <br/>
                <b>{project_id}</b>
                <br/>
            </p>
            <p>
            You will be notified when the review is complete.
            </p>

            This is a programmatically generated message. Do NOT reply to this message.
            """

        send_mail(
            f"{settings.PORTAL_PUBLICATION_PUBLISHER} Alert: Your Dataset is in Review",
            email_body,
            settings.DEFAULT_FROM_EMAIL,
            [user_email],
            html_message=email_body,
        )


@shared_task(bind=True, queue="default")
def send_publication_reviewed_email_to_reviewers(self, project_id, status, reviewer):
    """
    Alert dataset reviewers that a dataset has received feedback.
    """
    reviewer_emails = get_reviewer_emails()

    if status == PublicationRequest.Status.REJECTED:
        status = "Revision Required"

    logger.info(f"Sending reviewer notification email to {reviewer_emails}")

    for reviewer_email in reviewer_emails:
        email_body = f"""
            <p>Hello,</p>
            <p>
                The dataset {project_id} has received a review{f" from {reviewer}" if reviewer else ""}:
                <br/>
                <b>Feedback: {status}</b>
                <br/>
            </p>

            This is a programmatically generated message. Do NOT reply to this message.
            """

        send_mail(
            f"{settings.PORTAL_PUBLICATION_PUBLISHER} Alert: A Dataset has Received Review",
            email_body,
            settings.DEFAULT_FROM_EMAIL,
            [reviewer_email],
            html_message=email_body,
        )


@shared_task(bind=True, queue="default")
def send_publication_submitted_for_review_email_to_reviewers(self, project_id):
    """
    Alert dataset reviewers that a dataset has been submitted for review.
    """
    reviewer_emails = get_reviewer_emails()

    logger.info(f"Sending reviewer notification email to {reviewer_emails}")

    for reviewer_email in reviewer_emails:
        email_body = f"""
            <p>Hello,</p>
            <p>
                A new dataset has been submitted for review:
                <br/>
                <b>{project_id}</b>
                <br/>
            </p>
            <p>
            Please review the dataset and approve or reject it.
            </p>

            This is a programmatically generated message. Do NOT reply to this message.
            """

        send_mail(
            f"{settings.PORTAL_PUBLICATION_PUBLISHER} Alert: A New Dataset has been Submitted for Review",
            email_body,
            settings.DEFAULT_FROM_EMAIL,
            [reviewer_email],
            html_message=email_body,
        )
