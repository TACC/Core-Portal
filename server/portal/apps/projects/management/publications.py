"""Publication selection shared by the publication management commands."""

from django.core.management.base import CommandError

from portal.apps.publications.models import Publication


def add_publication_arguments(parser):
    """Add `project_ids` and `--all`."""

    parser.add_argument("project_ids", nargs="*", help="Publication project ids, e.g. DRP-1149.")
    parser.add_argument("--all", action="store_true", help="Every published publication.")


def get_publications(options):
    """The selected published publications, ordered by project id. Raises CommandError for a missing selection or
    for ids with no published publication.
    """

    project_ids = options["project_ids"]
    if bool(project_ids) == options["all"]:
        raise CommandError("Pass either one or more project ids, or --all.")

    publications = Publication.objects.filter(is_published=True).order_by("project_id")
    if project_ids:
        publications = publications.filter(project_id__in=project_ids)
        missing = sorted(set(project_ids) - set(publications.values_list("project_id", flat=True)))
        if missing:
            raise CommandError(f"No published publication found for: {', '.join(missing)}")
    return publications
