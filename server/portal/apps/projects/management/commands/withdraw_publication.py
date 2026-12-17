"""Management command."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from portal.apps.projects.management.publications import get_publications
from portal.apps.projects.workspace_operations.datacite_operations import (
    hide_datacite_doi,
    is_doi_under_shoulder,
    publish_datacite_doi,
)
from portal.apps.projects.workspace_operations.project_publish_operations import (
    delete_publication_croissant_file,
    get_publish_doi_update,
    write_publication_croissant_file,
)


class Command(BaseCommand):
    """Withdraw publications and hide their DataCite DOIs, or reverse that with --restore

    Withdrawing sets is_published False: the publication leaves listings, search and the sitemap, its files and
    cover image 404, and its landing page becomes a noindex tombstone. DataCite's `hide` event makes the DOI
    registered: it still resolves to the tombstone but isn't listed in DataCite search or feeds.

    Files aren't touched: published Tapis systems stay public and web-mirror copies remain. Only the static
    croissant.json is removed, since it advertises URLs that now 404 (--restore rewrites it). To take files down,
    unshare the systems and remove mirrored directories by hand.

    --restore sets is_published True and sends `publish` with the live version's URL and metadata, then marks the
    page indexable. This also recovers a publish whose publish_publication_doi task exhausted its retries.

    The portal change happens even if DataCite rejects the request, so rerun the command to retry. DataCite is
    skipped under DEBUG (DOIs are never findable) and for DOIs outside this portal's prefix (e.g. prod's in pprd).

    Examples:

        Withdraw publications:
        >>> ./manage.py withdraw_publication DRP-1149 DRP-1152

        Reverse a withdrawal:
        >>> ./manage.py withdraw_publication --restore DRP-1149
    """

    help = "Withdraw publications and hide their DataCite DOIs, or reverse that with --restore."

    def add_arguments(self, parser):
        parser.add_argument("project_ids", nargs="+", help="Publication project ids, e.g. DRP-1149.")
        parser.add_argument(
            "--restore",
            action="store_true",
            help="Reverse a withdrawal: republish the publications and make their DOIs findable again.",
        )

    def handle(self, *args, **options):
        restore = options["restore"]
        # Includes those already in the target state, so failed DataCite calls can be retried.
        publications = get_publications(options, require_selection=False, published_only=False)

        failed = []
        croissant_failed = []
        for publication in publications:
            label = f"{publication.project_id} v{publication.version}"
            if publication.is_published == restore:
                self.stdout.write(f"{label} was already {'published' if restore else 'withdrawn'}")
            else:
                publication.is_published = restore
                publication.save(update_fields=["is_published", "last_updated"])
                self.stdout.write(f"{'Restored' if restore else 'Withdrew'} {label}")

            if restore:
                if not self._update_doi(publication, label, restore):
                    failed.append(publication.project_id)
                    continue
                if not publication.is_indexable:
                    publication.is_indexable = True
                    publication.save(update_fields=["is_indexable"])
                    self.stdout.write(f"Marked {label} indexable")
                if not self._update_croissant(publication, label, restore):
                    croissant_failed.append(publication.project_id)
            else:
                # Before DataCite, so a rejected `hide` still removes the static copy.
                if not self._update_croissant(publication, label, restore):
                    croissant_failed.append(publication.project_id)
                if not self._update_doi(publication, label, restore):
                    failed.append(publication.project_id)

        errors = []
        if failed:
            errors.append(
                f"{len(failed)} DOI(s) not updated at DataCite: {', '.join(failed)}. Their publications are "
                f"{'restored' if restore else 'withdrawn'}"
            )
        if croissant_failed:
            errors.append(
                f"croissant.json not {'written' if restore else 'removed'} for: {', '.join(croissant_failed)}"
            )
        if errors:
            raise CommandError("; ".join(errors) + "; rerun this command for them to retry.")

    def _update_doi(self, publication, label, restore):
        """Send DataCite `publish` (restore, with the live version's URL and metadata) or `hide`, unless skipped.
        Returns False if DataCite rejected it.
        """

        event = "publish" if restore else "hide"
        doi = publication.value.get("doi")
        if not doi:
            self.stdout.write(f"Skipped DataCite {event} for {label}: no DOI")
            return True
        skip_reason = None
        if settings.DEBUG:
            skip_reason = "DEBUG is set, so DOIs aren't made findable"
        elif not is_doi_under_shoulder(doi):
            skip_reason = (
                f"it isn't under this portal's DataCite prefix {settings.PORTAL_PUBLICATION_DATACITE_SHOULDER}"
            )
        if skip_reason:
            self.stdout.write(f"Skipped DataCite {event} for {doi} ({label}): {skip_reason}")
            return True

        try:
            if restore:
                url, metadata = get_publish_doi_update(publication)
                publish_datacite_doi(doi, url=url, metadata=metadata)
            else:
                hide_datacite_doi(doi)
        except Exception as e:
            self.stderr.write(f"Failed to {'make findable' if restore else 'hide'} {doi} ({label}): {e}")
            return False
        self.stdout.write(f"Made {doi} findable ({label})" if restore else f"Hid {doi} ({label})")
        return True

    def _update_croissant(self, publication, label, restore):
        """Rewrite (restore) or remove the static croissant.json. Returns False on a Tapis error."""

        try:
            if restore:
                path = write_publication_croissant_file(publication)
                if path:
                    self.stdout.write(f"Wrote {path} ({label})")
            elif delete_publication_croissant_file(publication.project_id, publication.version):
                self.stdout.write(f"Removed croissant.json for {label}")
        except Exception as e:
            self.stderr.write(f"Failed to {'write' if restore else 'remove'} croissant.json for {label}: {e}")
            return False
        return True
