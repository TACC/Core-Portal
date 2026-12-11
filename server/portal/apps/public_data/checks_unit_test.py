import pytest

from portal.apps.public_data.checks import check_published_datasets_settings

DPMP_FORMS = {
    "EDIT_PROJECT_ADDON": {"form_fields": [{"name": "license", "validation": {"required": True}}]},
}


@pytest.fixture
def dpmp_settings(settings):
    """Settings that pass every check, as DPMP's should."""
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://dpmp.test/published-datasets"
    settings.PORTAL_NOINDEX_APP_SHELL = True
    settings.PORTAL_PUBLICATION_ARCHIVE_APP_ID = "digitalrocks-archive-publication"
    settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION = "0.0.4"
    settings.FORMS = DPMP_FORMS
    settings.PORTAL_PUBLICATION_PUBLISHER = "Digital Porous Media Portal"
    return settings


def ids(messages):
    return [message.id for message in messages]


def test_complete_settings_pass(dpmp_settings):
    assert check_published_datasets_settings() == []


def test_portals_with_landing_pages_under_public_data_are_not_checked(settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://cep.test/public-data"
    settings.PORTAL_NOINDEX_APP_SHELL = False
    settings.PORTAL_PUBLICATION_PUBLISHER = ""

    assert check_published_datasets_settings() == []


def test_warns_when_app_shell_is_indexable(dpmp_settings):
    dpmp_settings.PORTAL_NOINDEX_APP_SHELL = False

    assert ids(check_published_datasets_settings()) == ["public_data.W001"]


@pytest.mark.parametrize("version", ["0.0.2", "", None, "latest"])
def test_warns_when_archive_app_writes_no_checksums(dpmp_settings, version):
    dpmp_settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION = version

    assert ids(check_published_datasets_settings()) == ["public_data.W002"]


def test_notes_when_archive_app_writes_no_columns(dpmp_settings):
    dpmp_settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION = "0.0.3"

    assert ids(check_published_datasets_settings()) == ["public_data.I001"]


def test_archive_version_is_not_checked_without_an_archive_app(dpmp_settings):
    dpmp_settings.PORTAL_PUBLICATION_ARCHIVE_APP_ID = ""
    dpmp_settings.PORTAL_PUBLICATION_ARCHIVE_APP_VERSION = ""

    assert check_published_datasets_settings() == []


@pytest.mark.parametrize(
    "forms",
    [
        {},
        {"EDIT_PROJECT_ADDON": {"form_fields": [{"name": "license"}]}},
        {"EDIT_PROJECT_ADDON": {"form_fields": [{"name": "license", "validation": {"required": False}}]}},
    ],
)
def test_warns_when_license_is_not_required(dpmp_settings, forms):
    dpmp_settings.FORMS = forms

    assert ids(check_published_datasets_settings()) == ["public_data.W003"]


@pytest.mark.parametrize("publisher", ["", "  ", None])
def test_warns_when_publisher_is_blank(dpmp_settings, publisher):
    dpmp_settings.PORTAL_PUBLICATION_PUBLISHER = publisher

    assert ids(check_published_datasets_settings()) == ["public_data.W004"]
