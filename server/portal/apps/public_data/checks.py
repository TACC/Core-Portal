"""System checks (`manage.py check`, and `migrate` on deploy) for a portal whose published-dataset
landing pages are canonical under /published-datasets/ (DPMP). Each setting below otherwise turns off
part of the landing pages' SEO with nothing but a log line to show for it.
"""

from django.conf import settings
from django.core.checks import Info, Warning, register

from portal.apps.publications.utils import (
    ARCHIVE_APP_CHECKSUM_MIN_VERSION,
    ARCHIVE_APP_COLUMNS_MIN_VERSION,
    archive_app_version_at_least,
    get_landing_namespace,
    get_publisher_name,
    is_publication_license_required,
)


def _version(version):
    return ".".join(map(str, version))


@register("publications")
def check_published_datasets_settings(app_configs=None, **kwargs):
    """Warn about settings that keep a /published-datasets/ portal's landing pages out of search, or
    their JSON-LD from claiming Croissant conformance. Portals whose landing pages live under
    /public-data/ aren't checked.
    """

    if get_landing_namespace() != "publications":
        return []

    messages = []
    if not settings.PORTAL_NOINDEX_APP_SHELL:
        messages.append(
            Warning(
                "PORTAL_NOINDEX_APP_SHELL is off, so the workbench app shell and every other page without its "
                "own robots tag can be indexed as duplicate, contentless pages.",
                hint="Set _PORTAL_NOINDEX_APP_SHELL = True in settings_custom.py.",
                id="public_data.W001",
            )
        )
    if settings.PORTAL_PUBLICATION_ARCHIVE_APP_ID:
        app_version = settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION
        if not archive_app_version_at_least(ARCHIVE_APP_CHECKSUM_MIN_VERSION):
            messages.append(
                Warning(
                    f"Archive app version {app_version!r} writes no sha256 manifest, so published files get no "
                    "checksum and no landing page claims Croissant conformance.",
                    hint=f"Set _PORTAL_PUBLICATION_ARCHIVE_APP_VERSION to "
                    f"{_version(ARCHIVE_APP_CHECKSUM_MIN_VERSION)} or later.",
                    id="public_data.W002",
                )
            )
        elif not archive_app_version_at_least(ARCHIVE_APP_COLUMNS_MIN_VERSION):
            messages.append(
                Info(
                    f"Archive app version {app_version!r} writes no CSV/TSV header manifest, so landing pages "
                    "have no Croissant recordSet.",
                    hint=f"Set _PORTAL_PUBLICATION_ARCHIVE_APP_VERSION to "
                    f"{_version(ARCHIVE_APP_COLUMNS_MIN_VERSION)} or later.",
                    id="public_data.I001",
                )
            )
    if not is_publication_license_required():
        messages.append(
            Warning(
                "The project form doesn't mark `license` required, so the server publishes projects without "
                "one, and their landing pages can't claim Croissant conformance.",
                hint='Add "validation": {"required": True} to the license field of EDIT_PROJECT_ADDON in '
                "settings_forms.py.",
                id="public_data.W003",
            )
        )
    if not get_publisher_name():
        messages.append(
            Warning(
                "PORTAL_PUBLICATION_PUBLISHER is unset or blank: DataCite rejects every DOI without a publisher.",
                hint="Set _PORTAL_PUBLICATION_PUBLISHER in settings_custom.py.",
                id="public_data.W004",
            )
        )
    return messages
