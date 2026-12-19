"""Management command."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from portal.apps.projects.management.publications import add_publication_arguments, get_publications
from portal.apps.projects.schema_models.license_urls import resolve_license_url
from portal.apps.public_data.links import get_publication_origin
from portal.apps.public_data.schema_org import (
    CROISSANT_FILE_CHECKSUM_FIELDS,
    LANDING_PAGE_MAX_FILE_OBJECTS,
    REQUIRED_CROISSANT_FIELDS,
    get_citation_context,
    get_schema_org_json,
    get_unique_publication_file_objs,
)


class Command(BaseCommand):
    """Report published datasets missing from search or without a Croissant claim, and each fix. Changes nothing.

    Otherwise these are only logged as they happen: a DOI that never became findable (noindex, out of the
    sitemap), metadata that fails to build (no JSON-LD), and unhashed files (no `conformsTo`).

    Examples:

        Report every published publication:
        >>> ./manage.py report_publication_indexing

        Only those with a problem:
        >>> ./manage.py report_publication_indexing --problems-only

        Specific publications, treating any not indexable after 2 hours as stuck:
        >>> ./manage.py report_publication_indexing DRP-1149 DRP-1152 --stuck-hours 2
    """

    help = "Report published datasets missing from search or Croissant conformance, and how to fix each."

    def add_arguments(self, parser):
        add_publication_arguments(parser, require_selection=False)
        parser.add_argument("--problems-only", action="store_true", help="Only list publications with a problem.")
        parser.add_argument(
            "--stuck-hours",
            type=float,
            default=24,
            help="Hours a publication may stay not indexable, mid first publish, before it's reported (default 24).",
        )

    def handle(self, *args, **options):
        publications = get_publications(options, require_selection=False)

        # Building URLs outside a request needs a configured origin.
        try:
            get_publication_origin(None)
        except ValueError as e:
            raise CommandError(str(e)) from e

        stuck_before = timezone.now() - timedelta(hours=options["stuck_hours"])
        with_problems = 0
        for publication in publications:
            problems = get_publication_problems(publication, stuck_before)
            with_problems += bool(problems)
            if problems:
                self.stdout.write(f"{publication.project_id} v{publication.version}:")
                for problem in problems:
                    self.stdout.write(f"  - {problem}")
            elif not options["problems_only"]:
                self.stdout.write(f"{publication.project_id} v{publication.version}: OK")
        self.stdout.write(f"{len(publications)} publication(s) checked, {with_problems} with problems.")


def get_publication_problems(publication, stuck_before):
    """Each reason `publication` is out of search or makes no Croissant claim, with its fix."""

    project_id = publication.project_id
    if not publication.is_indexable:
        if publication.last_updated and publication.last_updated < stuck_before:
            return [
                "Not indexable: its first publish never finished (files still transferring, or the DOI never "
                "became findable). Check the publish logs, then re-queue publish_publication_doi for it."
            ]
        return []

    file_objs = get_unique_publication_file_objs(publication)
    try:
        _, schema_org_json, _ = get_citation_context(publication, None)
    except Exception as e:
        return [
            f"Metadata fails to build ({e}), so the landing page is noindex with no JSON-LD and out of the "
            "sitemap. Fix the publication's metadata."
        ]
    problems = []
    file_count = sum(file_obj.get("type") == "file" for file_obj in file_objs)
    # The page lists at most LANDING_PAGE_MAX_FILE_OBJECTS files and, without the ZIP, then drops `conformsTo`.
    full_json = {} if "conformsTo" in schema_org_json else get_schema_org_json(publication, project_id, None, file_objs)
    if "conformsTo" in full_json:
        problems.append(
            f"The landing page lists {LANDING_PAGE_MAX_FILE_OBJECTS} of {file_count} files and no ZIP, so its "
            "JSON-LD makes no Croissant claim; croissant.json conforms."
        )
    elif "conformsTo" not in schema_org_json:
        license_value = publication.value.get("license")
        if not license_value:
            problems.append("No license, so no Croissant conformance. Add one and republish.")
        elif resolve_license_url(license_value) is None:
            problems.append(
                f"License {license_value!r} has no URL, so no Croissant conformance. Add it to "
                "_PORTAL_PUBLICATION_LICENSE_URLS."
            )
        unhashed = [
            file_obj
            for file_obj in file_objs
            if file_obj.get("type") == "file"
            and not any(file_obj.get(field) for field in CROISSANT_FILE_CHECKSUM_FIELDS)
        ]
        if unhashed:
            problems.append(
                f"{len(unhashed)} file(s) have no checksum, so no Croissant conformance. Run "
                f"`compute_publication_checksums {project_id}`."
            )
        if not problems and not file_count:
            problems.append("No files, so no Croissant conformance.")
        elif not problems:
            missing = [field for field in REQUIRED_CROISSANT_FIELDS if field not in full_json]
            problems.append(
                f"No Croissant conformance: missing required field(s) {', '.join(missing) or 'unknown'}. Fix the "
                "publication's metadata and republish."
            )
    if settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL and file_objs and not publication.archive_sha256:
        problems.append(
            "No ZIP checksum, so the ZIP isn't listed as a download. Run "
            f"`compute_publication_checksums --hash-archive {project_id}`."
        )
    return problems
