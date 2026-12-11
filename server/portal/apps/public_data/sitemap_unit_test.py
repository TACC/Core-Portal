import json
import re
from datetime import timedelta
from unittest.mock import patch
from xml.etree import ElementTree

import networkx as nx
import pytest
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import resolve, reverse

from portal.apps.projects.workspace_operations.datacite_operations import get_datacite_json
from portal.apps.public_data.links import get_landing_page_url
from portal.apps.public_data.schema_org import get_citation_context
from portal.apps.public_data.unit_test_helpers import (
    SITEMAP_NS,
    _create_publications,
    _sitemap_locs,
    make_request,
    valid_base_meta,
)
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_landing_page_path

pytestmark = pytest.mark.django_db


# --- SitemapView ---


def test_sitemap_view_served_ahead_of_published_datasets_catch_all(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={})
    assert reverse("sitemap") == "/published-datasets/sitemap.xml"
    response = client.get("/published-datasets/sitemap.xml")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/xml"
    assert "<urlset" in response.content.decode()


def test_sitemap_view_lists_published_publications_in_order(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(project_id="test.project-2", value=valid_base_meta(), tree={}, is_published=True)
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=True)
    Publication.objects.create(project_id="test.project-3", value=valid_base_meta(), tree={}, is_published=False)

    response = client.get(reverse("sitemap"))
    body = response.content.decode()

    assert response.status_code == 200
    assert response["Content-Type"] == "application/xml"
    # The catalog page, then the two published publications.
    assert body.count("<url>") == 3
    first_index = body.index("test.project-1")
    second_index = body.index("test.project-2")
    assert first_index < second_index
    assert "test.project-3" not in body


def test_sitemap_view_lists_a_republishs_versioned_url(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(
        project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=True, version=2
    )

    body = client.get(reverse("sitemap")).content.decode()

    assert re.findall(r"<loc>(.*?)</loc>", body) == [
        "http://testserver/published-datasets/",
        "http://testserver/published-datasets/test.project.published.test.project-1v2",
    ]


def test_sitemap_view_omits_mid_publish_publications(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={})
    Publication.objects.create(project_id="test.project-2", value=valid_base_meta(), tree={}, is_indexable=False)

    body = client.get(reverse("sitemap")).content.decode()

    assert body.count("<url>") == 2  # the catalog page and test.project-1
    assert "test.project-1" in body
    assert "test.project-2" not in body


def test_sitemap_view_is_well_formed_sitemap_protocol_xml(client, settings):
    """Parsed as XML: the catalog page first without <lastmod>, then each <url> with a same-origin canonical <loc>
    and a W3C-datetime <lastmod>."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://data.example.org/published-datasets"
    pubs = [
        Publication.objects.create(project_id=f"test.project-{n}", value=valid_base_meta(), tree={}, is_published=True)
        for n in (1, 2)
    ]

    response = client.get(reverse("sitemap"))

    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    root = ElementTree.fromstring(response.content)
    assert root.tag == f"{{{ns['sm']}}}urlset"
    catalog, *urls = root.findall("sm:url", ns)
    assert catalog.findtext("sm:loc", namespaces=ns) == "https://data.example.org/published-datasets/"
    assert [child.tag for child in catalog] == [f"{{{ns['sm']}}}loc"]
    assert len(urls) == len(pubs)
    for url, pub in zip(urls, pubs, strict=True):
        loc = url.findtext("sm:loc", namespaces=ns)
        assert loc == f"https://data.example.org{reverse('publications:index', kwargs={'project_id': pub.project_id})}"
        lastmod = url.findtext("sm:lastmod", namespaces=ns)
        assert lastmod == pub.last_updated.isoformat(timespec="seconds")
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+00:00", lastmod)
        assert set(child.tag for child in url) == {f"{{{ns['sm']}}}loc", f"{{{ns['sm']}}}lastmod"}


def test_sitemap_view_escapes_xml_special_characters_in_loc(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://a&b.example.org/published-datasets"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=True)

    response = client.get(reverse("sitemap"))

    assert b"a&amp;b.example.org" in response.content
    loc = ElementTree.fromstring(response.content).findtext(
        "sm:url/sm:loc", namespaces={"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    )
    assert loc.startswith("https://a&b.example.org/")


@patch("portal.apps.public_data.sitemap.logger")
def test_sitemap_view_omits_and_logs_publications_whose_metadata_fails(mock_logger, client, settings):
    """A publication that IndexView renders noindex (broken JSON-LD) is left out of the sitemap and logged."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=True)
    Publication.objects.create(
        project_id="test.project-2",
        value=valid_base_meta(description=""),
        tree={},
        is_published=True,
    )

    body = client.get(reverse("sitemap")).content.decode()

    assert body.count("<url>") == 2  # the catalog page and test.project-1
    assert "test.project-1" in body
    assert "test.project-2" not in body
    mock_logger.exception.assert_called_once()
    assert "test.project-2" in mock_logger.exception.call_args.args[0]


def test_sitemap_omitted_publication_is_noindex_on_its_landing_page(client, settings):
    """Confirms the omitted publication really renders noindex, so the two rules agree."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    pub = Publication.objects.create(
        project_id="test.project-2",
        value=valid_base_meta(description=""),
        tree={},
        is_published=True,
    )

    body = client.get(reverse("publications:index", kwargs={"project_id": pub.project_id})).content.decode()

    robots_match = re.search(r'<meta name="robots" content="([^"]*)">', body)
    assert robots_match is not None
    assert robots_match.group(1).strip() == "noindex, follow"
    assert "test.project-2" not in client.get(reverse("sitemap")).content.decode()


def test_publication_without_license_is_indexable_and_in_sitemap(client, settings):
    """A missing license (optional on the form) only withholds the Croissant claim, not the whole page."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    pub = Publication.objects.create(
        project_id="test.project-2",
        value=valid_base_meta(license=None),
        tree={},
        is_published=True,
    )

    body = client.get(reverse("publications:index", kwargs={"project_id": pub.project_id})).content.decode()

    robots_match = re.search(r'<meta name="robots" content="([^"]*)">', body)
    assert robots_match is not None
    assert robots_match.group(1).strip() == "index, follow, max-image-preview:large"
    json_ld = re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.S)
    assert json_ld is not None
    schema = json.loads(json_ld.group(1))
    assert schema["@type"] == "Dataset"
    assert "conformsTo" not in schema
    assert "license" not in schema
    assert "test.project-2" in client.get(reverse("sitemap")).content.decode()


def test_sitemap_view_lists_the_catalog_page_before_anything_is_published(client):
    """The catalog page keeps the sitemap non-empty (an empty <urlset> is invalid)."""
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_indexable=False)

    response = client.get(reverse("sitemap"))

    assert response.status_code == 200
    assert _sitemap_locs(response) == ["http://testserver/published-datasets/"]
    assert client.get(reverse("sitemap_page", kwargs={"page": 1})).status_code == 404


@pytest.mark.parametrize("url_name,kwargs", [("sitemap", {}), ("sitemap_page", {"page": 1})])
def test_sitemap_view_404s_when_nothing_is_listed(client, settings, url_name, kwargs):
    """Without the catalog page and with nothing published there's no valid sitemap to serve."""
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = ""
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_indexable=False)

    assert client.get(reverse(url_name, kwargs=kwargs)).status_code == 404


def test_sitemap_view_has_no_catalog_page_when_landing_pages_are_under_public_data(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = ""
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={})

    assert _sitemap_locs(client.get(reverse("sitemap"))) == [
        "http://testserver/public-data/test.project.published.test.project-1"
    ]


def test_sitemap_view_serves_cached_body_without_rebuilding(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=True)
    first = client.get(reverse("sitemap"))
    # Published after the first request: not listed until the cached body expires.
    Publication.objects.create(project_id="test.project-2", value=valid_base_meta(), tree={}, is_published=True)

    with patch("portal.apps.public_data.sitemap.get_citation_context") as mock_get_citation_context:
        second = client.get(reverse("sitemap"))

    mock_get_citation_context.assert_not_called()
    assert second.content == first.content
    assert second["Content-Type"] == "application/xml"
    assert b"test.project-2" not in second.content

    cache.clear()
    assert b"test.project-2" in client.get(reverse("sitemap")).content


def test_sitemap_view_caches_per_origin(client, settings):
    """<loc>s are cached per origin, so one host's sitemap is never served on another."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=True)

    first = client.get(reverse("sitemap"), HTTP_HOST="one.example.org").content
    second = client.get(reverse("sitemap"), HTTP_HOST="two.example.org").content

    assert b"//one.example.org/" in first
    assert b"//two.example.org/" in second
    assert b"one.example.org" not in second


@patch("portal.apps.public_data.views.cache")
def test_sitemap_view_builds_uncached_when_cache_unavailable(mock_cache, client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    mock_cache.get.side_effect = ConnectionError("memcached down")
    mock_cache.set.side_effect = ConnectionError("memcached down")
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=True)

    response = client.get(reverse("sitemap"))

    assert response.status_code == 200
    assert b"test.project-1" in response.content


def test_sitemap_page_route_served_ahead_of_published_datasets_catch_all(client):
    assert reverse("sitemap_page", kwargs={"page": 2}) == "/published-datasets/sitemap-2.xml"
    assert resolve("/published-datasets/sitemap-2.xml").url_name == "sitemap_page"


def test_sitemap_view_at_the_limit_is_a_single_urlset(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    _create_publications(1)  # plus the catalog page

    with patch("portal.apps.public_data.sitemap.SITEMAP_MAX_URLS", 2):
        response = client.get(reverse("sitemap"))

    assert ElementTree.fromstring(response.content).tag == f"{{{SITEMAP_NS['sm']}}}urlset"
    assert len(_sitemap_locs(response)) == 2


def test_sitemap_view_past_the_limit_serves_an_index_of_numbered_sitemaps(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://data.example.org/published-datasets"
    pubs = _create_publications(5)  # plus the catalog page: 6 entries

    with patch("portal.apps.public_data.sitemap.SITEMAP_MAX_URLS", 2):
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

    with patch("portal.apps.public_data.sitemap.SITEMAP_MAX_URLS", 2):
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

    with patch("portal.apps.public_data.sitemap.SITEMAP_MAX_URLS", 2):
        response = client.get(reverse("sitemap"))

    assert b"a&amp;b.example.org" in response.content
    assert _sitemap_locs(response)[0] == "https://a&b.example.org/published-datasets/sitemap-1.xml"


@pytest.mark.parametrize("page", [0, 3])
def test_sitemap_page_out_of_range_404s(client, settings, page):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    _create_publications(3)

    with patch("portal.apps.public_data.sitemap.SITEMAP_MAX_URLS", 2):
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

    with patch("portal.apps.public_data.sitemap.SITEMAP_MAX_URLS", 2):
        client.get(reverse("sitemap"))
        with patch("portal.apps.public_data.sitemap.get_citation_context") as mock_get_citation_context:
            page = client.get(reverse("sitemap_page", kwargs={"page": 2}))

    mock_get_citation_context.assert_not_called()
    assert len(_sitemap_locs(page)) == 2


def test_datacite_url_matches_landing_page_url_and_sitemap(client, settings):
    """The DOI resolves to the page's canonical URL, even when VANITY_BASE_URL falls back to an internal host."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.VANITY_BASE_URL = "https://prod.internal.example.org"
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://vanity.example.org/published-datasets"
    base_meta = valid_base_meta()
    pub = Publication.objects.create(project_id="test.project-1", value=base_meta, tree={}, is_published=True)
    pub_graph = nx.DiGraph()
    pub_graph.add_node("NODE_ROOT", value={**base_meta, "projectId": "test.project.published.test.project-1"})

    datacite_url = get_datacite_json(pub_graph, pub.project_id)["url"]
    landing_page_url = get_landing_page_url(pub.project_id, pub.version, make_request(RequestFactory()))
    sitemap_locs = re.findall(r"<loc>(.*?)</loc>", client.get(reverse("sitemap")).content.decode())

    assert datacite_url.startswith("https://vanity.example.org/")
    assert datacite_url == landing_page_url
    assert sitemap_locs == ["https://vanity.example.org/published-datasets/", datacite_url]


# --- Sitemap: per-publication metadata cache ---


def test_sitemap_rebuild_only_builds_metadata_of_changed_publications(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    pubs = _create_publications(2)
    client.get(reverse("sitemap"))
    # Rebuild after the entries cache expires and test.project-2 changed.
    cache.delete("public_data:sitemap_entries:v2:http://testserver")
    Publication.objects.filter(pk=pubs[1].pk).update(last_updated=pubs[1].last_updated + timedelta(minutes=1))

    with patch(
        "portal.apps.public_data.sitemap.get_citation_context", side_effect=get_citation_context
    ) as mock_get_citation_context:
        locs = _sitemap_locs(client.get(reverse("sitemap")))

    assert [call.args[0].project_id for call in mock_get_citation_context.call_args_list] == ["test.project-2"]
    assert len(locs) == 3


@patch("portal.apps.public_data.sitemap.logger")
def test_sitemap_logs_a_failing_publication_once_while_its_result_is_cached(mock_logger, client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(description=""), tree={})

    client.get(reverse("sitemap"))
    cache.delete("public_data:sitemap_entries:v2:http://testserver")
    body = client.get(reverse("sitemap")).content.decode()

    assert "test.project-1" not in body
    mock_logger.exception.assert_called_once()


@patch("portal.apps.public_data.sitemap.cache")
def test_sitemap_builds_metadata_uncached_when_cache_unavailable(mock_cache, client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    mock_cache.get_many.side_effect = ConnectionError("memcached down")
    mock_cache.set_many.side_effect = ConnectionError("memcached down")
    _create_publications(1)

    response = client.get(reverse("sitemap"))

    assert response.status_code == 200
    assert b"test.project-1" in response.content
