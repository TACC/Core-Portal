"""Publication selection shared by the publication management commands."""

from django.core.management.base import CommandError

from portal.apps.publications.models import Publication


def add_publication_arguments(parser, require_selection=True):
    """Add `project_ids`, and `--all` when a selection is required (otherwise no ids means every publication)."""

    if require_selection:
        parser.add_argument("project_ids", nargs="*", help="Publication project ids, e.g. DRP-1149.")
        parser.add_argument("--all", action="store_true", help="Every published publication.")
    else:
        parser.add_argument("project_ids", nargs="*", help="Publication project ids (default: every one).")


def get_publications(options, require_selection=True, published_only=True):
    """The selected publications, ordered by project id. Raises CommandError for a missing selection (when
    required) or for ids with no matching publication.
    """

    project_ids = options["project_ids"]
    if require_selection and bool(project_ids) == options["all"]:
        raise CommandError("Pass either one or more project ids, or --all.")

    publications = Publication.objects.order_by("project_id")
    if published_only:
        publications = publications.filter(is_published=True)
    if project_ids:
        publications = publications.filter(project_id__in=project_ids)
        missing = sorted(set(project_ids) - set(publications.values_list("project_id", flat=True)))
        if missing:
            kind = "published publication" if published_only else "publication"
            raise CommandError(f"No {kind} found for: {', '.join(missing)}")
    return publications
