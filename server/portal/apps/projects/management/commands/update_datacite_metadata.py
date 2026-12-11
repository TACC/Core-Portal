"""Management command."""

import json

import networkx as nx
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from portal.apps.projects.workspace_operations.datacite_operations import (
    get_datacite_json,
    get_registered_doi_attributes,
    is_doi_under_shoulder,
    merge_registered_metadata,
    upsert_datacite_json,
)
from portal.apps.projects.workspace_operations.project_publish_operations import write_publication_croissant_file
from portal.apps.publications.models import Publication


class Command(BaseCommand):
    """Re-send DataCite metadata for publications that already have a DOI

    The payload is only sent on (re)publish, so older DOIs keep stale metadata (e.g. from before rightsList,
    subjects, creator `name` and ORCIDs). This rebuilds it from each Publication as publish_publication_doi does and
    updates the DOI in place, without changing its state or publicationYear, merged with DataCite's copy so
    metadata the publication lacks (e.g. a pre-portal DOI's subjects/ORCIDs) is kept.

    Also rewrites each static croissant.json, DOI or not. --dry-run writes nothing. DOIs outside this portal's
    prefix (e.g. prod's in pprd) are skipped.

    Examples:

        Update specific publications:
        >>> ./manage.py update_datacite_metadata DRP-1149 DRP-1152

        Update every published publication:
        >>> ./manage.py update_datacite_metadata --all

        Print the payload that would be sent, without sending it (DataCite is still read, to merge):
        >>> ./manage.py update_datacite_metadata --all --dry-run
    """

    help = "Re-send DataCite metadata for already-minted DOIs, rebuilt from the stored publications."

    def add_arguments(self, parser):
        parser.add_argument("project_ids", nargs="*", help="Publication project ids, e.g. DRP-1149.")
        parser.add_argument("--all", action="store_true", help="Every published publication.")
        parser.add_argument("--dry-run", action="store_true", help="Print each payload without sending it.")

    def handle(self, *args, **options):
        project_ids = options["project_ids"]
        if bool(project_ids) == options["all"]:
            raise CommandError("Pass either one or more project ids, or --all.")

        publications = Publication.objects.filter(is_published=True).order_by("project_id")
        if project_ids:
            publications = publications.filter(project_id__in=project_ids)
            missing = sorted(set(project_ids) - set(publications.values_list("project_id", flat=True)))
            if missing:
                raise CommandError(f"No published publication found for: {', '.join(missing)}")

        failed = []
        croissant_failed = []
        for publication in publications:
            label = f"{publication.project_id} v{publication.version}"
            if options["dry_run"]:
                self.stdout.write(f"Would rewrite croissant.json for {label}")
            else:
                try:
                    path = write_publication_croissant_file(publication)
                except Exception as e:
                    croissant_failed.append(publication.project_id)
                    self.stderr.write(f"Failed to write croissant.json for {label}: {e}")
                else:
                    self.stdout.write(
                        f"Wrote {path} ({label})"
                        if path
                        else f"Skipped croissant.json for {label}: not indexable, not Croissant-conformant, "
                        "or no web mirror"
                    )

            doi = publication.value.get("doi")
            if not doi:
                self.stdout.write(f"Skipped {label}: no DOI")
                continue
            if not is_doi_under_shoulder(doi):
                self.stdout.write(
                    f"Skipped {label}: {doi} isn't under this portal's DataCite prefix "
                    f"{settings.PORTAL_PUBLICATION_DATACITE_SHOULDER}"
                )
                continue

            try:
                pub_graph = nx.node_link_graph(publication.tree)
                # Older publications have no stored date in the tree, so the row's `created` stands in; it's only
                # used if DataCite has no Issued date registered.
                root_value = pub_graph.nodes["NODE_ROOT"]["value"]
                if not (root_value.get("publicationDate") or root_value.get("publication_date")):
                    root_value["publicationDate"] = publication.created
                datacite_json = get_datacite_json(pub_graph, publication.project_id, publication.version)
            except Exception as e:
                failed.append(publication.project_id)
                self.stderr.write(f"Failed {label} ({doi}): couldn't build its DataCite metadata: {e}")
                continue
            # upsert_datacite_json drops it anyway; dropped here so --dry-run prints exactly what's sent.
            datacite_json.pop("publicationYear", None)

            if options["dry_run"]:
                try:
                    merged = merge_registered_metadata(datacite_json, get_registered_doi_attributes(doi))
                except Exception as e:
                    failed.append(publication.project_id)
                    self.stderr.write(f"Failed {label} ({doi}): couldn't read its registered metadata: {e}")
                    continue
                self.stdout.write(f"Would update {doi} ({label}):\n{json.dumps(merged, indent=2)}")
                continue

            # Rejections (e.g. a 422) raise DataCiteError with DataCite's details; network failures raise requests
            # exceptions.
            try:
                upsert_datacite_json(datacite_json, doi=doi)
            except Exception as e:
                failed.append(publication.project_id)
                self.stderr.write(f"Failed {label} ({doi}): {e}")
                continue
            self.stdout.write(f"Updated {doi} ({label})")

        errors = []
        if failed:
            errors.append(f"{len(failed)} DOI(s) not updated: {', '.join(failed)}")
        if croissant_failed:
            errors.append(f"{len(croissant_failed)} croissant.json file(s) not written: {', '.join(croissant_failed)}")
        if errors:
            raise CommandError("; ".join(errors))
