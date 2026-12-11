"""Management command."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from portal.apps.projects.models.project_metadata import ProjectMetadata
from portal.apps.projects.schema_models import constants
from portal.apps.projects.schema_models.license_urls import resolve_license_url
from portal.apps.projects.workspace_operations.project_publish_operations import write_publication_croissant
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_published_workspace_id
from portal.apps.search.tasks import index_publication

DEFAULT_LICENSE = "ODC-BY 1.0"


def _root_value(tree):
    """The NODE_ROOT node's `value` in a node_link_data graph, or None when it has none."""

    for node in (tree or {}).get("nodes", []):
        if node.get("id") == "NODE_ROOT":
            return node.get("value")
    return None


def _license_of(value):
    return ((value or {}).get("license") or "").strip()


class Command(BaseCommand):
    """Backfill a license on published projects that have none

    Croissant requires `license` as a deed URL, so without one a publication loses `license`, `conformsTo` and its
    static croissant.json. Projects published before licenses were required may lack one.

    Missing means absent from `value` (JSON-LD) or the tree root (search index). The license used is the other
    copy's, else the source project's (if it resolves to a URL), else --license (default "ODC-BY 1.0"). It's written
    to every copy lacking one (Publication value and tree, live published-system metadata and graph, source
    project), never overwriting. A label with no deed URL isn't changed but reported, for
    PORTAL_PUBLICATION_LICENSE_URLS.

    Updated publications are reindexed and their croissant.json rewrite queued. Run update_datacite_metadata
    afterwards to send rightsList.

    Examples:

        Backfill specific publications:
        >>> ./manage.py backfill_project_license DRP-1149 DRP-1152

        Backfill every published publication:
        >>> ./manage.py backfill_project_license --all

        Backfill with a license other than the default:
        >>> ./manage.py backfill_project_license --all --license "CC BY 4.0"

        Show what would be changed without changing it:
        >>> ./manage.py backfill_project_license --all --dry-run
    """

    help = "Backfill a license on published projects that have none, so their metadata conforms to Croissant."

    def add_arguments(self, parser):
        parser.add_argument("project_ids", nargs="*", help="Publication project ids, e.g. DRP-1149.")
        parser.add_argument("--all", action="store_true", help="Every published publication.")
        parser.add_argument(
            "--license",
            default=DEFAULT_LICENSE,
            help=f'License label (or URL) for publications with none to inherit. Default "{DEFAULT_LICENSE}".',
        )
        parser.add_argument("--dry-run", action="store_true", help="List the changes without making them.")

    def handle(self, *args, **options):
        project_ids = options["project_ids"]
        if bool(project_ids) == options["all"]:
            raise CommandError("Pass either one or more project ids, or --all.")

        default_license = options["license"].strip()
        if not resolve_license_url(default_license):
            raise CommandError(
                f"--license {default_license!r} has no license-deed URL (projects/schema_models/license_urls.py "
                "or PORTAL_PUBLICATION_LICENSE_URLS), so it wouldn't conform to schema.org/Croissant."
            )

        publications = Publication.objects.filter(is_published=True).order_by("project_id")
        if project_ids:
            publications = publications.filter(project_id__in=project_ids)
            missing = sorted(set(project_ids) - set(publications.values_list("project_id", flat=True)))
            if missing:
                raise CommandError(f"No published publication found for: {', '.join(missing)}")

        updated = []
        unmapped = []
        failed = []
        for publication in publications:
            label = f"{publication.project_id} v{publication.version}"
            try:
                changes = self._backfill(publication, default_license, options["dry_run"])
            except Exception as e:
                failed.append(publication.project_id)
                self.stderr.write(f"Failed {label}: {e}")
                continue

            if changes is None:
                unmapped.append(publication.project_id)
                self.stderr.write(
                    f"Skipped {label}: its license "
                    f"{_license_of(publication.value) or _license_of(_root_value(publication.tree))!r} has no "
                    "license-deed URL; "
                    "add one to PORTAL_PUBLICATION_LICENSE_URLS."
                )
                continue
            if not changes:
                self.stdout.write(f"Skipped {label}: already has a license")
                continue

            updated.append(publication.project_id)
            verb = "Would set" if options["dry_run"] else "Set"
            for where, license_value in changes:
                self.stdout.write(f"{verb} license {license_value!r} on {where} ({label})")

        self.stdout.write(
            f"{len(updated)} publication(s) {'would be ' if options['dry_run'] else ''}updated"
            + (f", {len(unmapped)} with an unmapped license" if unmapped else "")
            + "."
        )
        if updated and not options["dry_run"]:
            self.stdout.write(
                "DataCite isn't updated by this command; to send the license to DataCite, run: "
                f"./manage.py update_datacite_metadata {' '.join(updated)}"
            )
        if failed:
            raise CommandError(f"{len(failed)} publication(s) not updated: {', '.join(failed)}")

    def _backfill(self, publication, default_license, dry_run):
        """Set the license on every copy of the metadata lacking one. Returns the (copy, license) pairs set (or that
        would be, under dry_run), [] if none missing, or None if the license is an unmapped label.
        """

        pub_root = _root_value(publication.tree)
        pub_license = _license_of(publication.value) or _license_of(pub_root)
        if pub_license and not resolve_license_url(pub_license):
            return None

        source_project = _get_project(f"{settings.PORTAL_PROJECTS_SYSTEM_PREFIX}.{publication.project_id}")
        published_project = _get_project(
            f"{settings.PORTAL_PROJECTS_PUBLISHED_SYSTEM_PREFIX}."
            f"{get_published_workspace_id(publication.project_id, publication.version)}"
        )

        source_license = _license_of(source_project.value) if source_project else ""
        license_value = (
            pub_license or (source_license if resolve_license_url(source_license) else "") or default_license
        )

        # (description, metadata dict, instance to save)
        targets = [("publication metadata", publication.value, publication)]
        if pub_root is not None:
            targets.append(("publication tree", pub_root, publication))
        if published_project:
            targets.append(("published project", published_project.value, published_project))
            graph = ProjectMetadata.objects.filter(name=constants.PROJECT_GRAPH, base_project=published_project).first()
            graph_root = _root_value(graph.value) if graph else None
            if graph_root is not None:
                targets.append(("published project graph", graph_root, graph))
        if source_project:
            targets.append(("source project", source_project.value, source_project))

        targets = [target for target in targets if not _license_of(target[1])]
        changes = [(where, license_value) for where, _, _ in targets]
        if dry_run or not targets:
            return changes

        # Value and tree are one row, so save each instance once.
        to_save = {}
        for _, value, instance in targets:
            value["license"] = license_value
            to_save[id(instance)] = instance
        with transaction.atomic():
            for instance in to_save.values():
                instance.save()
            if id(publication) in to_save:
                project_id, version = publication.project_id, publication.version
                transaction.on_commit(lambda: self._refresh(project_id, version))
        return changes

    def _refresh(self, project_id, version):
        """Reindex the publication and queue its croissant.json rewrite, now that it has a license."""

        try:
            index_publication(project_id)
        except Exception as e:
            self.stderr.write(f"Couldn't reindex {project_id}: {e}")
        write_publication_croissant.apply_async(args=[project_id, version])


def _get_project(system_id):
    """Base project metadata for `system_id`, or None (e.g. in copied data)."""

    return ProjectMetadata.objects.filter(name=constants.PROJECT, value__projectId=system_id).first()
