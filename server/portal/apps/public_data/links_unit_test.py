import pytest
from django.urls import reverse

from portal.apps.public_data.links import (
    get_cover_image_url,
    get_landing_page_url,
    get_publication_file_url,
    get_publication_origin,
)
from portal.apps.public_data.unit_test_helpers import make_request

pytestmark = pytest.mark.django_db


# --- get_publication_origin ---


def test_get_configured_origin_uses_configured_absolute_prefix(rf, settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://cep.test/data/tapis/projects/x"
    request = make_request(rf)
    assert get_publication_origin(request) == "https://cep.test"


def test_get_configured_origin_falls_back_to_request_host(rf, settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = ""
    request = make_request(rf)
    assert get_publication_origin(request) == "http://testserver"


def test_get_configured_origin_falls_back_when_prefix_not_absolute(rf, settings):
    # A bare path (no scheme/netloc) is "set" but not usable as an origin.
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "/just/a/path"
    request = make_request(rf)
    assert get_publication_origin(request) == "http://testserver"


def test_get_publication_origin_without_request_uses_configured_origin(settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://cep.test/data/tapis/projects/x"
    settings.VANITY_BASE_URL = "https://vanity.test"
    assert get_publication_origin(None) == "https://cep.test"


def test_get_publication_origin_without_request_falls_back_to_vanity_base_url(settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = ""
    settings.VANITY_BASE_URL = "https://vanity.test/"
    assert get_publication_origin(None) == "https://vanity.test"


def test_get_publication_origin_without_request_or_any_origin_raises(settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = ""
    settings.VANITY_BASE_URL = ""
    with pytest.raises(ValueError, match="VANITY_BASE_URL"):
        get_publication_origin(None)


# --- get_cover_image_url ---


def test_get_cover_image_url_none_without_cover_image(rf, settings):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    request = make_request(rf)
    assert get_cover_image_url({}, "test.project-1", request) is None


def test_get_cover_image_url_none_without_root_system(rf, settings):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = None
    request = make_request(rf)
    assert get_cover_image_url({"coverImage": "/cover.png"}, "test.project-1", request) is None


def test_get_cover_image_url_builds_url(rf, settings):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    request = make_request(rf)
    url = get_cover_image_url({"coverImage": "/cover.png"}, "test.project-1", request)
    assert url == "http://testserver/published-datasets/test.project.published.test.project-1/cover-image"


# --- get_landing_page_url / get_publication_file_url ---


def test_get_landing_page_url(rf):
    request = make_request(rf)
    url = get_landing_page_url("test.project-1", 1, request)
    assert url == "http://testserver" + reverse("publications:index", kwargs={"project_id": "test.project-1"})


@pytest.mark.parametrize(
    "prefix,mount",
    [("https://cep.test/published-datasets", "published-datasets"), ("https://cep.test/data", "public-data")],
)
def test_get_landing_page_url_respects_configured_origin(rf, settings, prefix, mount):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = prefix
    request = make_request(rf)
    url = get_landing_page_url("test.project-1", 1, request)
    assert url == f"https://cep.test/{mount}/test.project.published.test.project-1"


def test_get_publication_file_url(rf):
    request = make_request(rf)
    url = get_publication_file_url("test.project-1", "sub dir/data file.pdf", request)
    expected_path = reverse(
        "publications:file_download", kwargs={"project_id": "test.project-1", "path": "sub dir/data file.pdf"}
    )
    assert url == "http://testserver" + expected_path
