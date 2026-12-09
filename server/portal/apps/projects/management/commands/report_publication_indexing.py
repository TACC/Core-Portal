"""Management command."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from portal.apps.projects.schema_models.license_urls import resolve_license_url
from portal.apps.public_data.links import get_publication_origin
from portal.apps.public_data.schema_org import (
    CROISSANT_FILE_CHECKSUM_FIELDS,
    get_citation_context,
    get_unique_publication_file_objs,
)
from portal.apps.publications.models import Publication


class Command(BaseCommand):
    """Report published datasets that are missing from search, or whose landing page doesn't claim
    Croissant conformance, and the command that fixes each. Changes nothing.

    These problems are otherwise only logged as they happen: a first publish whose DOI never became
    findable stays noindex and out of the sitemap, a publication whose metadata fails to build is
    served without JSON-LD, and files without a checksum withhold `conformsTo`.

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
        parser.add_argument("project_ids", nargs="*", help="Publication project ids (default: every one).")
        parser.add_argument("--problems-only", action="store_true", help="Only list publications with a problem.")
        parser.add_argument(
            "--stuck-hours",
            type=float,
            default=24,
            help="Hours a publication may stay not indexable, mid first publish, before it's reported (default 24).",
        )

    def handle(self, *args, **options):
        publications = Publication.objects.filter(is_published=True).order_by("project_id")
        project_ids = options["project_ids"]
        if project_ids:
            publications = publications.filter(project_id__in=project_ids)
            missing = sorted(set(project_ids) - set(publications.values_list("project_id", flat=True)))
            if missing:
                raise CommandError(f"No published publication found for: {', '.join(missing)}")

        # Landing-page URLs are built outside a request here, which needs a configured origin.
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
                f"became findable). Check the publish logs, then run `withdraw_publication --restore {project_id}`."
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
    if "conformsTo" not in schema_org_json:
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
        if not problems:
            problems.append("No Croissant conformance (no files, or a Croissant-required field is missing).")
    if settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL and file_objs and not publication.archive_sha256:
        problems.append(
            "No ZIP checksum, so the ZIP isn't listed as a download. Run "
            f"`compute_publication_checksums --hash-archive {project_id}`."
        )
    return problems
