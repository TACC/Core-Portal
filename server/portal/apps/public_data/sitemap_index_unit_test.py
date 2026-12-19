from unittest.mock import patch
from xml.etree import ElementTree

import pytest
from django.urls import resolve, reverse

from portal.apps.public_data.unit_test_helpers import SITEMAP_NS, _create_publications, _sitemap_locs, valid_base_meta
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_landing_page_path

pytestmark = pytest.mark.django_db


def test_sitemap_page_route_served_ahead_of_published_datasets_catch_all(client):
    assert reverse("sitemap_page", kwargs={"page": 2}) == "/published-datasets/sitemap-2.xml"
    assert resolve("/published-datasets/sitemap-2.xml").url_name == "sitemap_page"


def test_sitemap_view_at_the_limit_is_a_single_urlset(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    _create_publications(1)  # plus the catalog page

    with patch("portal.apps.public_data.sitemap_index.SITEMAP_MAX_URLS", 2):
        response = client.get(reverse("sitemap"))

    assert ElementTree.fromstring(response.content).tag == f"{{{SITEMAP_NS['sm']}}}urlset"
    assert len(_sitemap_locs(response)) == 2


def test_sitemap_view_past_the_limit_serves_an_index_of_numbered_sitemaps(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://data.example.org/published-datasets"
    pubs = _create_publications(5)  # plus the catalog page: 6 entries

    with patch("portal.apps.public_data.sitemap_index.SITEMAP_MAX_URLS", 2):
        index = client.get(reverse("sitemap"))
        pages = [client.get(reverse("sitemap_page", kwargs={"page": page})) for page in (1, 2, 3)]

    assert index.status_code == 200
    assert index["Content-Type"] == "application/xml"
    assert ElementTree.fromstring(index.content).tag == f"{{{SITEMAP_NS['sm']}}}sitemapindex"
    assert _sitemap_locs(index) == [f"https://data.example.org/published-datasets/sitemap-{n}.xml" for n in (1, 2, 3)]
    assert all(page["Content-Type"] == "application/xml" for page in pages)
    assert [len(_sitemap_locs(page)) for page in pages] == [2, 2, 2]
    landing_pages = [f"https://data.example.org{get_landing_page_path(pub.project_id, pub.version)}" for pub in pubs]
    expected = ["https://data.example.org/published-datasets/", *landing_pages]
    assert [loc for page in pages for loc in _sitemap_locs(page)] == expected


def test_sitemap_index_lastmod_is_each_files_newest_lastmod(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    pubs = _create_publications(3)
    # last_updated is auto_now, so it's set with update() rather than save().
    for pub, day in zip(pubs, ("2024-01-05", "2024-03-01", "2023-12-31"), strict=True):
        Publication.objects.filter(pk=pub.pk).update(last_updated=f"{day}T00:00:00Z")

    with patch("portal.apps.public_data.sitemap_index.SITEMAP_MAX_URLS", 2):
        root = ElementTree.fromstring(client.get(reverse("sitemap")).content)

    lastmods = [
        element.findtext("sm:lastmod", namespaces=SITEMAP_NS) for element in root.findall("sm:sitemap", SITEMAP_NS)
    ]
    # sitemap-1.xml: catalog (no <lastmod>) and test.project-1; sitemap-2.xml: the other two.
    assert lastmods == ["2024-01-05T00:00:00+00:00", "2024-03-01T00:00:00+00:00"]


def test_sitemap_index_escapes_xml_special_characters_in_loc(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://a&b.example.org/published-datasets"
    _create_publications(3)

    with patch("portal.apps.public_data.sitemap_index.SITEMAP_MAX_URLS", 2):
        response = client.get(reverse("sitemap"))

    assert b"a&amp;b.example.org" in response.content
    assert _sitemap_locs(response)[0] == "https://a&b.example.org/published-datasets/sitemap-1.xml"


@pytest.mark.parametrize("page", [0, 3])
def test_sitemap_page_out_of_range_404s(client, settings, page):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    _create_publications(3)

    with patch("portal.apps.public_data.sitemap_index.SITEMAP_MAX_URLS", 2):
        assert client.get(reverse("sitemap_page", kwargs={"page": page})).status_code == 404


def test_sitemap_has_no_numbered_pages_under_the_limit(client, settings):
    """Numbered files exist only when sitemap.xml is an index; otherwise sitemap-1.xml would duplicate it."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    _create_publications(2)

    assert client.get(reverse("sitemap")).status_code == 200
    assert client.get(reverse("sitemap_page", kwargs={"page": 1})).status_code == 404


def test_sitemap_index_and_pages_share_one_cached_build(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    _create_publications(3)

    with patch("portal.apps.public_data.sitemap_index.SITEMAP_MAX_URLS", 2):
        client.get(reverse("sitemap"))
        with patch("portal.apps.public_data.sitemap.get_citation_context") as mock_get_citation_context:
            page = client.get(reverse("sitemap_page", kwargs={"page": 2}))

    mock_get_citation_context.assert_not_called()
    assert len(_sitemap_locs(page)) == 2


def test_sitemap_page_404s_when_nothing_is_listed(client, settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = ""
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_indexable=False)

    assert client.get(reverse("sitemap_page", kwargs={"page": 1})).status_code == 404
