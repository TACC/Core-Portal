import json
import posixpath
import re
from copy import deepcopy
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

import pytest
import requests
from django.http import Http404
from django.urls import NoReverseMatch, resolve, reverse
from django.utils.html import escape

from portal.apps.public_data.citations import get_citation_pdf_url
from portal.apps.public_data.links import get_publication_file_url
from portal.apps.public_data.schema_org import (
    _get_distribution,
    _has_type,
    get_citation_context,
    get_schema_org_json,
    get_unique_publication_file_objs,
)
from portal.apps.public_data.unit_test_helpers import (
    _TEMPLATE_BLOCKS,
    CATALOG_PATH,
    ENTITY_ID,
    FILES_URL,
    ROBOTS_META,
    SHARE_CARD_META,
    STATIC_CROISSANT_URL,
    TAPIS_CONTENT_URL,
    TEST_DESCRIPTION,
    WEB_BASE_URL,
    WORKBENCH_TEMPLATES,
    _catalog_links,
    _HeadParser,
    _react_root,
    entity_tree,
    full_author,
    make_request,
    valid_base_meta,
)
from portal.apps.public_data.views import (
    PublicationArchiveView,
    PublicationCoverImageView,
    PublicationCroissantView,
    PublicationFileDownloadView,
    _is_publication_file_path,
)
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_landing_page_path

pytestmark = pytest.mark.django_db


# --- PublicationFileDownloadView ---


def test_publication_file_download_view_streams_file_bytes(rf, requests_mock, v1_publication):
    """Returns the file itself (what crawlers following citation_pdf_url/contentUrl need), not a postit envelope."""
    requests_mock.get(
        f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/files/paper.pdf",
        content=b"%PDF-1.7 bytes",
        headers={"Content-Length": "14"},
    )
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="files/paper.pdf")

    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response["Content-Disposition"] == 'inline; filename="paper.pdf"'
    # Browsers won't open a PDF in a sandboxed document.
    assert "Content-Security-Policy" not in response
    assert response["Content-Length"] == "14"
    assert b"".join(response.streaming_content) == b"%PDF-1.7 bytes"
    assert requests_mock.last_request.headers["X-Tapis-Token"] == "test"


def test_publication_file_download_view_percent_encodes_tapis_path(rf, requests_mock, v1_publication):
    requests_mock.get(
        f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/sub%20dir/data%20file.bin",
        content=b"bytes",
    )
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="sub dir/data file.bin")

    assert response["Content-Type"] == "application/octet-stream"
    assert b"".join(response.streaming_content) == b"bytes"


@pytest.mark.parametrize("name", ["page.html", "page.htm", "image.svg", "feed.xml", "page.xhtml", "script.js"])
def test_publication_file_download_view_downloads_scriptable_types(rf, requests_mock, name):
    """Author-supplied HTML/SVG/XML would run script on the portal's origin, so it's a sandboxed download."""
    Publication.objects.create(
        project_id="test.project-1",
        value=valid_base_meta(fileObjs=[{"type": "file", "name": name, "path": f"/{name}"}]),
        tree={},
        version=1,
    )
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/{name}", content=b"<script>")

    response = PublicationFileDownloadView.as_view()(make_request(rf), project_id="test.project-1", path=name)

    assert response["Content-Type"] == "application/octet-stream"
    assert response["Content-Disposition"] == f'attachment; filename="{name}"'
    assert response["Content-Security-Policy"] == "sandbox"


@pytest.mark.parametrize(
    "name,content_type",
    [("cover.png", "image/png"), ("cover.jpg", "image/jpeg"), ("notes.txt", "text/plain"), ("a.csv", "text/csv")],
)
def test_publication_file_download_view_shows_safe_types_inline_sandboxed(rf, requests_mock, name, content_type):
    Publication.objects.create(
        project_id="test.project-1",
        value=valid_base_meta(fileObjs=[{"type": "file", "name": name, "path": f"/{name}"}]),
        tree={},
        version=1,
    )
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/{name}", content=b"bytes")

    response = PublicationFileDownloadView.as_view()(make_request(rf), project_id="test.project-1", path=name)

    assert response["Content-Type"] == content_type
    assert response["Content-Disposition"] == f'inline; filename="{name}"'
    assert response["Content-Security-Policy"] == "sandbox"


@pytest.mark.parametrize("tapis_status", [400, 404])
def test_publication_file_download_view_404s_for_missing_file_or_directory(
    rf, requests_mock, tapis_status, v1_publication
):
    requests_mock.get(
        f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/missing.csv", status_code=tapis_status
    )
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="missing.csv")


def test_publication_file_download_view_reads_republished_versions_system(rf, requests_mock, publication):
    """A republish's files live on its `...v{version}` system; the unsuffixed one only holds version 1's."""
    assert publication.version == 3
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1v3/data.csv", content=b"v3 bytes")
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="data.csv")

    assert b"".join(response.streaming_content) == b"v3 bytes"


def test_publication_file_download_view_404s_for_unknown_publication(rf, requests_mock):
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationFileDownloadView.as_view()(request, project_id="test.project-999", path="data.csv")
    assert not requests_mock.called


def test_publication_file_download_view_404s_for_undeclared_path_without_calling_tapis(
    rf, requests_mock, v1_publication
):
    """An undeclared file on the published system isn't served, and Tapis is never called."""
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="undeclared.csv")
    assert not requests_mock.called


@pytest.mark.parametrize("web_base_url", [None, "https://web.example.org/published"])
def test_publication_file_download_view_404s_for_unpublished_publication(
    rf, settings, requests_mock, v1_publication, web_base_url
):
    """A withdrawn publication's declared files are neither streamed nor redirected to."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = web_base_url
    v1_publication.is_published = False
    v1_publication.save()
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="data.csv")
    assert not requests_mock.called


def test_publication_file_download_view_serves_root_level_file(rf, requests_mock, v1_publication):
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/data.csv", content=b"root")
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="data.csv")

    assert b"".join(response.streaming_content) == b"root"


def test_publication_file_download_view_502s_on_tapis_error(rf, requests_mock, v1_publication):
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/a.csv", status_code=500)
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="a.csv")

    assert response.status_code == 502


@pytest.mark.parametrize("exc", [requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout])
@patch("portal.apps.public_data.views.logger")
def test_publication_file_download_view_502s_when_tapis_unreachable(
    mock_logger, rf, requests_mock, v1_publication, exc
):
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/a.csv", exc=exc)
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="a.csv")

    assert response.status_code == 502
    mock_logger.exception.assert_called_once()
    assert "test.project.published.test.project-1/a.csv" in mock_logger.exception.call_args.args[0]


def test_file_download_route_is_matched_before_index_fallback(client, requests_mock, v1_publication):
    """`file_download` must precede the catch-all `index_fallback`; tested through the real URL resolver."""
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/a/b.csv", content=b"a,b\n1,2\n")
    url = reverse("publications:file_download", kwargs={"project_id": "test.project-1", "path": "a/b.csv"})

    response = client.get(url)

    assert response.status_code == 200
    assert response["Content-Type"] == "text/csv"
    assert b"".join(response.streaming_content) == b"a,b\n1,2\n"


def test_publication_file_download_view_redirects_to_web_mirror(rf, settings, requests_mock, v1_publication):
    """With a web mirror, the file route redirects there (byte ranges, large files) instead of relaying via Tapis."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="a.csv")

    assert response.status_code == 302
    assert response["Location"] == f"{WEB_BASE_URL}/test.project-1/a.csv"
    assert not requests_mock.called


@pytest.mark.parametrize("path", ["files/paper.pdf", "files/PAPER.PDF"])
def test_publication_file_download_view_streams_pdfs_despite_web_mirror(
    rf, settings, requests_mock, v1_publication, path
):
    """PDFs are still relayed, so citation_pdf_url's bytes come from the portal host."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    v1_publication.tree = entity_tree({"type": "file", "name": posixpath.basename(path), "path": f"/{path}"})
    v1_publication.save()
    requests_mock.get(
        f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/{path}",
        content=b"%PDF-1.7 bytes",
    )
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path=path)

    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert b"".join(response.streaming_content) == b"%PDF-1.7 bytes"


def test_publication_file_download_view_redirects_into_republished_versions_directory(
    rf, settings, requests_mock, publication
):
    """Each republish has its own `{project_id}v{version}` directory, matching its Tapis system."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = f"{WEB_BASE_URL}/"
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path="data.csv")

    assert response["Location"] == f"{WEB_BASE_URL}/test.project-1v3/data.csv"
    assert not requests_mock.called


def test_publication_file_download_view_web_redirect_percent_encodes_path(rf, settings, db):
    """Spaces, `#` and `?` are percent-encoded, so a path can't add a fragment/query or leave the mirror's host."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    path = "Greyscale Stack .TIF/scan #1?.tif"
    Publication.objects.create(
        project_id="test.project-1",
        value=valid_base_meta(fileObjs=[{"type": "file", "name": "scan #1?.tif", "path": f"/{path}"}]),
        tree={},
        version=1,
    )
    request = make_request(rf)

    response = PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path=path)

    assert response["Location"] == f"{WEB_BASE_URL}/test.project-1/Greyscale%20Stack%20.TIF/scan%20%231%3F.tif"


@pytest.mark.parametrize("path", ["undeclared.csv", "a/../../other-project/secret.csv"])
def test_publication_file_download_view_404s_instead_of_redirecting_undeclared_paths(
    rf, settings, v1_publication, path
):
    """The allow-list still applies with a mirror, so it's not an open redirect."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationFileDownloadView.as_view()(request, project_id="test.project-1", path=path)


def test_file_download_route_redirects_to_web_mirror_through_url_resolver(client, settings, v1_publication):
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    url = reverse("publications:file_download", kwargs={"project_id": "test.project-1", "path": "a/b.csv"})

    response = client.get(url)

    assert response.status_code == 302
    assert response["Location"] == f"{WEB_BASE_URL}/test.project-1/a/b.csv"


# --- get_unique_publication_file_objs / _is_publication_file_path ---


def test_schema_org_and_citation_include_entity_node_files(rf, settings, publication):
    """Entity-node files (most DRP data) live in `Publication.tree`. distribution, recordSet and citation_pdf_url
    must list them, matching the file route's allow-list."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.tree = entity_tree(
        {"type": "file", "name": "scan.tif", "path": "/sample1/scan.tif", "sha256": "aa11"},
        {"type": "file", "name": "paper.pdf", "path": "/sample1/paper.pdf", "sha256": "bb22"},
        {
            "type": "file",
            "name": "table.csv",
            "path": "/sample1/table.csv",
            "sha256": "cc33",
            "columns": [{"name": "x"}],
        },
        {"type": "dir", "name": "raw", "path": "/sample1/raw"},
    )
    publication.save()
    request = make_request(rf)

    citation_meta, schema, _ = get_citation_context(publication, request)

    distribution_ids = [file_object["@id"] for file_object in schema["distribution"]]
    # Root-level data.csv first, then the entity's files; with no ZIP, the directory is left out.
    assert distribution_ids == [
        f"{FILES_URL}{path}" for path in ("data.csv", "sample1/scan.tif", "sample1/paper.pdf", "sample1/table.csv")
    ]
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    assert {record_set["@id"] for record_set in schema["recordSet"]} == {
        f"{FILES_URL}data.csv#records",
        f"{FILES_URL}sample1/table.csv#records",
    }
    assert citation_meta["entities"][0]["pdf_url"] == get_publication_file_url(
        publication.project_id, "sample1/paper.pdf", request
    )
    # Everything advertised is something the file route will actually serve.
    for entry in schema["distribution"]:
        assert _is_publication_file_path(publication, unquote(entry["contentUrl"].removeprefix(FILES_URL)))


def test_entity_only_files_still_make_publication_a_croissant_candidate(rf, settings, publication):
    """All files on entity nodes used to count as fileless (no distribution or conformsTo)."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(fileObjs=[])
    publication.tree = entity_tree({"type": "file", "name": "scan.tif", "path": "/sample1/scan.tif", "sha256": "aa11"})
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert [file_object["@id"] for file_object in schema["distribution"]] == [f"{FILES_URL}sample1/scan.tif"]
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"


def test_get_publication_file_objs_combines_root_and_entity_nodes_deduped_by_path(publication):
    publication.tree = entity_tree(
        {"type": "file", "name": "paper.pdf", "path": "/files/paper.pdf"},
        # Same file as the root's data.csv, differing only by leading slash; listed once.
        {"type": "file", "name": "data.csv", "path": "data.csv"},
    )

    paths = sorted(file_obj["path"].strip("/") for file_obj in get_unique_publication_file_objs(publication))

    assert paths == ["data.csv", "files/paper.pdf"]


def test_get_publication_file_objs_skips_file_objects_without_a_path(publication):
    publication.tree = entity_tree(
        {"type": "file", "name": "no-path.bin"},
        {"type": "file", "name": "empty.bin", "path": ""},
        {"type": "file", "name": "root.bin", "path": "/"},
    )

    assert [file_obj["path"] for file_obj in get_unique_publication_file_objs(publication)] == ["/data.csv"]


def test_get_publication_file_objs_tolerates_empty_tree_and_valueless_nodes(publication):
    publication.tree = {"nodes": [{"id": "NODE_ROOT"}, {"id": "x", "value": None}]}
    assert [file_obj["path"] for file_obj in get_unique_publication_file_objs(publication)] == ["/data.csv"]

    publication.tree = {}
    assert [file_obj["path"] for file_obj in get_unique_publication_file_objs(publication)] == ["/data.csv"]


@pytest.mark.parametrize(
    "path,allowed",
    [
        ("data.csv", True),  # root-level file object
        ("files/paper.pdf", True),  # entity-node file object
        ("a/b.csv", True),  # inside a directory file object
        ("a/nested/c.csv", True),
        ("a", False),  # the directory itself isn't a file
        ("undeclared.csv", False),
        ("files/other.pdf", False),
        ("a/../secret.csv", False),  # would escape the declared directory
        ("./data.csv", False),
        ("a//b.csv", False),
        ("ab/c.csv", False),  # shares a prefix with `a` but isn't inside it
    ],
)
def test_is_publication_file_path(v1_publication, path, allowed):
    v1_publication.tree = entity_tree(
        {"type": "file", "name": "paper.pdf", "path": "/files/paper.pdf"},
        {"type": "dir", "name": "a", "path": "/a"},
    )
    assert _is_publication_file_path(v1_publication, path) is allowed


# --- PublicationCoverImageView ---


def test_cover_image_route_streams_stored_cover_image(client, settings, publication, requests_mock):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    requests_mock.get(f"{TAPIS_CONTENT_URL}/root.system/cover.png", content=b"\x89PNG bytes")
    url = reverse("publications:cover_image", kwargs={"project_id": publication.project_id})

    response = client.get(url)

    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert b"".join(response.streaming_content) == b"\x89PNG bytes"


def test_cover_image_route_redirects_to_web_mirror(client, settings, publication, requests_mock):
    """The cover image lives on the published root system, whose rootDir is the mirror's root."""
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    url = reverse("publications:cover_image", kwargs={"project_id": publication.project_id})

    response = client.get(url)

    assert response.status_code == 302
    assert response["Location"] == f"{WEB_BASE_URL}/cover.png"
    assert not requests_mock.called


def test_cover_image_view_404s_without_cover_image(rf, settings, publication):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    publication.value = {**publication.value, "coverImage": None}
    publication.save()
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationCoverImageView.as_view()(request, project_id=publication.project_id)


def test_cover_image_view_404s_for_unknown_publication(rf, settings, db):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationCoverImageView.as_view()(request, project_id="test.project-999")


def test_cover_image_view_404s_for_unpublished_publication(rf, settings, publication, requests_mock):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    publication.is_published = False
    publication.save()
    request = make_request(rf)

    with pytest.raises(Http404):
        PublicationCoverImageView.as_view()(request, project_id=publication.project_id)
    assert not requests_mock.called


# --- Whole-publication ZIP: PublicationArchiveView and its `distribution` entry ---


def test_archive_route_is_matched_before_subpath_not_found(publication):
    url = reverse("publications:archive", kwargs={"project_id": publication.project_id})

    assert url == "/published-datasets/test.project.published.test.project-1/archive.zip"
    assert resolve(url).url_name == "archive"


def test_archive_route_redirects_to_current_versions_zip_on_web_mirror(client, archived_publication, requests_mock):
    response = client.get(reverse("publications:archive", kwargs={"project_id": archived_publication.project_id}))

    assert response.status_code == 302
    assert response["Location"] == f"{WEB_BASE_URL}/archive/test.project-1v3/test.project-1v3_archive.zip"
    assert not requests_mock.called


@pytest.mark.parametrize("missing", ["checksum", "web_mirror", "published"])
def test_archive_view_404s_without_checksum_web_mirror_or_publication(rf, settings, archived_publication, missing):
    if missing == "checksum":
        archived_publication.archive_sha256 = ""
    elif missing == "published":
        archived_publication.is_published = False
    else:
        settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = None
    archived_publication.save()

    with pytest.raises(Http404):
        PublicationArchiveView.as_view()(make_request(rf), project_id=archived_publication.project_id)


def test_archive_view_404s_for_unknown_publication(rf, settings, db):
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL

    with pytest.raises(Http404):
        PublicationArchiveView.as_view()(make_request(rf), project_id="test.project-999")


# --- PublicationCroissantView ---


def test_croissant_route_serves_landing_pages_json_ld(client, publication):
    url = reverse("publications:croissant", kwargs={"project_id": publication.project_id})

    response = client.get(url)

    assert response.status_code == 200
    assert response["Content-Type"] == 'application/ld+json; profile="http://mlcommons.org/croissant/1.1"'
    assert response["Access-Control-Allow-Origin"] == "*"
    page = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()
    embedded = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL).group(1)
    assert json.loads(response.content) == json.loads(embedded)


def test_croissant_route_adds_file_sets_to_landing_pages_json_ld(client, archived_publication):
    """With a ZIP, croissant.json is the page's JSON-LD plus a plain cr:FileSet per directory."""
    url = reverse("publications:croissant", kwargs={"project_id": archived_publication.project_id})
    served = json.loads(client.get(url).content)
    page = client.get(get_landing_page_path(archived_publication.project_id, archived_publication.version))
    embedded = json.loads(
        re.search(r'<script type="application/ld\+json">(.*?)</script>', page.content.decode(), re.DOTALL).group(1)
    )

    file_sets = [entry for entry in served["distribution"] if _has_type(entry, "cr:FileSet")]
    assert [(entry["@type"], "contentUrl" in entry) for entry in file_sets] == [("cr:FileSet", False)]
    assert [entry for entry in served["distribution"] if entry not in file_sets] == embedded["distribution"]
    assert {**served, "distribution": embedded["distribution"]} == embedded


def test_croissant_route_is_matched_before_index_fallback(publication):
    url = reverse("publications:croissant", kwargs={"project_id": publication.project_id})

    assert url == "/published-datasets/test.project.published.test.project-1/croissant.json"
    assert resolve(url).url_name == "croissant"


def test_croissant_route_does_not_html_escape_json(client, publication):
    publication.value = valid_base_meta(title="Rocks <&> pores")
    publication.save()
    url = reverse("publications:croissant", kwargs={"project_id": publication.project_id})

    assert json.loads(client.get(url).content)["name"] == "Rocks <&> pores"


def test_croissant_view_404s_for_unknown_publication(rf):
    with pytest.raises(Http404):
        PublicationCroissantView.as_view()(make_request(rf), project_id="test.project-999")


@pytest.mark.parametrize("field", ["is_published", "is_indexable"])
def test_croissant_view_404s_for_publication_without_landing_page_metadata(rf, publication, field):
    setattr(publication, field, False)
    publication.save()

    with pytest.raises(Http404):
        PublicationCroissantView.as_view()(make_request(rf), project_id=publication.project_id)


def test_croissant_view_404s_without_conformance(rf, publication):
    """An unhashed file withholds conformsTo (see get_schema_org_json), so there's no Croissant to serve."""
    publication.tree = entity_tree({"type": "file", "name": "scan.tif", "path": "/sample1/scan.tif"})
    publication.save()

    with pytest.raises(Http404):
        PublicationCroissantView.as_view()(make_request(rf), project_id=publication.project_id)


@patch("portal.apps.public_data.views.logger")
def test_croissant_view_404s_and_logs_when_metadata_fails_to_build(mock_logger, rf, publication):
    publication.value = valid_base_meta(title=None)
    publication.save()

    with pytest.raises(Http404):
        PublicationCroissantView.as_view()(make_request(rf), project_id=publication.project_id)
    mock_logger.exception.assert_called_once()


def test_index_view_links_croissant_json_ld(client, settings, publication):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://data.example.org/published-datasets"
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    croissant_url = "https://data.example.org/published-datasets/test.project.published.test.project-1/croissant.json"
    assert f'<link rel="alternate" type="application/ld+json" href="{croissant_url}">' in body


def test_index_view_omits_croissant_link_without_conformance(client, publication):
    publication.tree = entity_tree({"type": "file", "name": "scan.tif", "path": "/sample1/scan.tif"})
    publication.save()
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert '<script type="application/ld+json">' in body
    assert 'rel="alternate" type="application/ld+json"' not in body


def test_index_view_omits_croissant_link_off_landing_pages(client):
    body = client.get("/published-datasets/not-a-real-project/").content.decode()

    assert 'rel="alternate" type="application/ld+json"' not in body


def test_get_schema_org_json_links_static_croissant_on_web_mirror(rf, settings, publication):
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = "https://web.example.org/published"

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf), file_sets=True)

    assert schema["subjectOf"] == {
        "@type": "CreativeWork",
        "@id": STATIC_CROISSANT_URL,
        "name": "croissant.json",
        "description": "A static copy of this Dataset's Croissant metadata, stored with its archive.",
        "url": STATIC_CROISSANT_URL,
        "encodingFormat": "application/ld+json",
    }


@pytest.mark.parametrize("case", ["no_web_mirror", "not_indexable", "withdrawn", "not_conformant"])
def test_get_schema_org_json_omits_static_croissant_link(rf, settings, publication, case):
    """Linked only under the conditions write_publication_croissant_file writes it."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = (
        None if case == "no_web_mirror" else "https://web.example.org/published"
    )
    publication.is_indexable = case != "not_indexable"
    publication.is_published = case != "withdrawn"
    if case == "not_conformant":
        publication.tree = entity_tree({"type": "file", "name": "scan.tif", "path": "/sample1/scan.tif"})

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert "subjectOf" not in schema


def test_index_view_links_static_croissant_on_web_mirror(client, settings, publication):
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = "https://web.example.org/published"
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert (
        '<link rel="alternate" type="application/ld+json" title="Croissant metadata (archive copy)" '
        f'href="{STATIC_CROISSANT_URL}">'
    ) in body


def test_index_view_omits_static_croissant_link_without_web_mirror(client, settings, publication):
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = None
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert "archive copy" not in body


# --- get_citation_context ---


def test_index_view_renders_trimmed_keywords_meta_tag(client, publication):
    publication.value = valid_base_meta(keywords=["one", " two"])
    publication.save()

    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert "<meta name=\"keywords\" content='one, two'>" in body
    assert '"keywords": ["one", "two"]' in body


# --- IndexView (via the Django test client) ---


# Renders the real page: unit_test_settings.py swaps in index.j2 (WORKBENCH_INDEX_TEMPLATE), so DEBUG stays off.
def test_index_view_renders_publication(client, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    url = get_landing_page_path(publication.project_id, publication.version)
    response = client.get(url)

    assert response.status_code == 200
    assert response.context["setup_complete"] is False
    assert response.context["publisher"] == "Test Publisher"
    assert "schema_org_json" in response.context
    assert response.context["canonical_url"] == "http://testserver" + url


def test_index_view_renders_visible_summary_inside_react_root(client, publication):
    """Crawlers that don't run JavaScript see the title, authors, abstract and DOI in the page body."""
    publication.value = valid_base_meta(description="Line one & <two>\nLine three")
    publication.save()
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()
    summary = _react_root(body)

    assert "<h1>Test Dataset</h1>" in summary
    assert "<p>Ada Lovelace</p>" in summary
    assert "<p>Line one &amp; &lt;two&gt;<br>Line three</p>" in summary
    assert '<a href="https://doi.org/10.1234/test-doi">https://doi.org/10.1234/test-doi</a>' in summary


def test_index_view_summary_shows_apa_and_bibtex_citations(client, settings, publication):
    """The APA citation and the `citeAs` BibTeX are shown, HTML-escaped."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(title="Rocks & <pores>")
    publication.save()
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()
    summary = _react_root(body)

    assert (
        "<p>Cite as: Lovelace, A. (2024). Rocks &amp; &lt;pores&gt;. Test Publisher. https://doi.org/10.1234/test-doi</p>"
        in summary
    )
    payload = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.DOTALL).group(1))
    assert payload["citeAs"].startswith("@misc{lovelace2024,\n")
    assert f"<pre>{escape(payload['citeAs'])}</pre>" in summary


def test_index_view_summary_omits_missing_doi(client, publication):
    publication.value = valid_base_meta(doi=None)
    publication.save()
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert "DOI:" not in _react_root(body)


def test_index_view_leaves_react_root_empty_off_landing_pages(client, publication):
    publication.is_published = False
    publication.save()
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert _react_root(body).strip() == ""


def test_index_view_missing_publication_404s(client):
    url = reverse("publications:index", kwargs={"project_id": "test.project-999"})
    response = client.get(url)
    assert response.status_code == 404


@patch("portal.apps.public_data.views.get_citation_context")
@patch("portal.apps.public_data.views.logger")
def test_index_view_unpublished_publication_renders_noindex_without_metadata(
    mock_logger, mock_get_citation_context, client, publication
):
    """A withdrawn publication's page still resolves, but noindex without citation/JSON-LD (as the sitemap omits)."""
    publication.is_published = False
    publication.save()

    url = get_landing_page_path(publication.project_id, publication.version)
    response = client.get(url)
    body = response.content.decode()

    assert response.status_code == 200
    assert "schema_org_json" not in response.context
    assert "citation_context" not in response.context
    assert "canonical_url" not in response.context
    mock_get_citation_context.assert_not_called()
    mock_logger.info.assert_called_once()
    assert publication.project_id in mock_logger.info.call_args[0][0]
    robots_match = re.search(r'<meta name="robots" content="([^"]*)">', body)
    assert robots_match is not None
    assert robots_match.group(1).strip() == "noindex, follow"
    assert "citation_title" not in body
    assert "application/ld+json" not in body


@patch("portal.apps.public_data.views.logger")
def test_index_view_revision_mismatch_logs_warning(mock_logger, client, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    response = client.get(f"/published-datasets/test.project.published.{publication.project_id}v2/")

    assert response.status_code == 301
    mock_logger.warning.assert_called_once()
    assert str(publication.project_id) in mock_logger.warning.call_args[0][0]


@pytest.mark.parametrize("is_published", [True, False])
@patch("portal.apps.public_data.views.logger")
def test_index_view_future_revision_404s(mock_logger, client, publication, is_published):
    """A never-published future version has nothing to redirect to, withdrawn or not."""
    publication.is_published = is_published
    publication.save()

    response = client.get(f"/published-datasets/test.project.published.{publication.project_id}v99/")

    assert response.status_code == 404
    mock_logger.exception.assert_not_called()


@patch("portal.apps.public_data.views.logger")
def test_index_view_schema_org_validation_error_is_caught_and_logged(mock_logger, client, publication):
    publication.value = valid_base_meta(title=None)
    publication.save()

    url = get_landing_page_path(publication.project_id, publication.version)
    response = client.get(url)

    assert response.status_code == 200
    assert response.context["setup_complete"] is False
    assert "schema_org_json" not in response.context
    mock_logger.exception.assert_called_once()


@pytest.mark.parametrize(
    "path_template",
    [
        "/published-datasets/test.project.published.{project_id}",
        "/published-datasets/test.project.published.{project_id}/",
        "/published-datasets/test.project.published.{project_id}v3/",
        "/published-datasets/test.project.published.{project_id}v1",
        "/published-datasets/test.project.published.{project_id}v1/",
        "/public-data/test.project.published.{project_id}",
    ],
)
def test_index_view_redirects_non_canonical_urls(client, publication, path_template):
    """Alternate forms of the landing URL 301 to the canonical path instead of serving 200 duplicates."""
    canonical_path = get_landing_page_path(publication.project_id, publication.version)
    response = client.get(path_template.format(project_id=publication.project_id))

    assert response.status_code == 301
    assert response["Location"] == canonical_path


def test_index_view_canonical_url_names_current_versions_system(client, publication):
    """A republish's page is at its `vN` id, which the client uses to load that version's files."""
    canonical_path = get_landing_page_path(publication.project_id, publication.version)
    assert canonical_path == f"/published-datasets/test.project.published.{publication.project_id}v3"

    response = client.get(f"/published-datasets/test.project.published.{publication.project_id}")

    assert response.status_code == 301
    assert response["Location"] == canonical_path
    assert client.get(canonical_path).context["canonical_url"] == f"http://testserver{canonical_path}"


def test_index_view_redirect_keeps_query_string(client, publication):
    canonical_path = get_landing_page_path(publication.project_id, publication.version)
    response = client.get(f"{canonical_path}/?utm_source=x&a=1")

    assert response.status_code == 301
    assert response["Location"] == f"{canonical_path}?utm_source=x&a=1"


def test_index_view_canonical_url_is_not_redirected(client, publication):
    response = client.get(get_landing_page_path(publication.project_id, publication.version))
    assert response.status_code == 200


def test_index_view_unpublished_publication_is_not_redirected(client, publication):
    """Only pages with a canonical URL redirect; a withdrawn tombstone answers wherever it's requested."""
    publication.is_published = False
    publication.save()

    response = client.get(f"/published-datasets/test.project.published.{publication.project_id}/")
    assert response.status_code == 200


@pytest.mark.parametrize(
    "path_template",
    [
        "/published-datasets/test.project.published.{project_id}",
        "/published-datasets/test.project.published.{project_id}/",
        "/published-datasets/test.project.published.{project_id}v1",
        "/public-data/test.project.published.{project_id}",
    ],
)
@patch("portal.apps.public_data.views.logger")
def test_index_view_metadata_failure_is_not_redirected(mock_logger, client, publication, path_template):
    """When metadata fails to build there's no canonical URL, so the noindex shell renders without a 301."""
    publication.value = valid_base_meta(title=None)
    publication.save()

    response = client.get(path_template.format(project_id=publication.project_id))

    assert response.status_code == 200
    assert "canonical_url" not in response.context
    assert "schema_org_json" not in response.context
    mock_logger.exception.assert_called_once()


@pytest.mark.parametrize(
    "suffix",
    ["files/data/a%20b.csv", "cover-image", "archive.zip", "croissant.json", "croissant.json?x=1&y=2"],
)
def test_publication_routes_under_public_data_mount_redirect_to_published_datasets(client, suffix):
    """These are linked under /published-datasets/; /public-data/ would serve 200 duplicates."""
    response = client.get(f"/public-data/test.project.published.test.project-1/{suffix}")

    assert response.status_code == 301
    assert response["Location"] == f"/published-datasets/test.project.published.test.project-1/{suffix}"


@pytest.mark.parametrize("prefix", [None, "", "https://cep.test/public-data", "https://cep.test/data/tapis/projects"])
def test_other_portals_landing_pages_stay_under_public_data(client, settings, publication, prefix):
    """With a prefix not under /published-datasets (Camino doesn't route it), everything stays under /public-data/."""
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = prefix
    path = "/public-data/test.project.published.test.project-1v3"

    response = client.get(path)

    assert response.status_code == 200
    assert urlsplit(response.context["canonical_url"]).path == path
    schema_org_json = json.loads(response.context["schema_org_json"])
    assert all("/published-datasets/" not in entry["@id"] for entry in schema_org_json["distribution"])


@pytest.mark.parametrize("suffix", ["files/data.csv", "croissant.json"])
def test_other_portals_publication_routes_redirect_to_public_data(client, settings, publication, suffix):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = ""

    response = client.get(f"/published-datasets/test.project.published.test.project-1/{suffix}")

    assert response.status_code == 301
    assert response["Location"] == f"/public-data/test.project.published.test.project-1/{suffix}"


@pytest.mark.parametrize(
    "path",
    [
        "/published-datasets/test.project.published.test.project-1v3/croissant.json",
        "/published-datasets/test.project.published.test.project-1v3/files/data.csv",
        "/published-datasets/test.project.published.test.project-1v3/cover-image",
        "/published-datasets/test.project.published.test.project-1/files",
        "/published-datasets/test.project.published.test.project-1/unknown",
        "/published-datasets/test.project.published.test.project-1/sample/not-a-uuid",
        f"/published-datasets/test.project.published.test.project-1/sample/{ENTITY_ID}/extra",
        "/published-datasets/test.project.published.test.project-999/croissant.json/",
        "/public-data/test.project.published.test.project-1v3/croissant.json",
    ],
)
def test_unknown_path_under_a_project_id_404s(client, publication, path):
    """Paths under a project id that no route serves are a real 404, not the client app at 200."""
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("version_suffix", ["", "v3"])
@pytest.mark.parametrize("trailing_slash", ["", "/"])
def test_client_entity_pages_still_serve_the_app(client, publication, version_suffix, trailing_slash):
    """DPMP's `:system/:entity_type/:entity_id` pages stay the noindex shell without redirecting."""
    path = f"/published-datasets/test.project.published.test.project-1{version_suffix}/sample/{ENTITY_ID}"
    response = client.get(path + trailing_slash)

    assert response.status_code == 200
    assert "canonical_url" not in response.context
    robots = re.search(r'<meta name="robots" content="([^"]*)">', response.content.decode()).group(1)
    assert robots.strip() == "noindex, follow"


def test_index_view_fallback_route_has_no_publication_context(client):
    response = client.get("/published-datasets/not-a-real-project/")
    assert response.status_code == 200
    assert response.context["setup_complete"] is False
    assert "schema_org_json" not in response.context
    assert "citation_context" not in response.context


# --- IndexView rendered HTML ---


# Checks the served <head>, catching template-variable, `|safe` or block-override bugs the unit tests above can't.
def test_index_view_renders_json_ld_script_tag(client, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    match = re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.DOTALL)
    assert match is not None
    payload = json.loads(match.group(1))
    assert payload["name"] == "Test Dataset"
    assert payload["license"] == "https://opendatacommons.org/licenses/by/1-0/"
    assert payload["@type"] == "Dataset"


def test_index_view_html_sensitive_metadata_stays_inside_its_tags(client, settings, publication):
    """Text with "</script>", quotes and "&" can't break out of the JSON-LD or any <meta>, and round-trips."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    title = 'Rocks </script><script>alert("t")</script> "quoted" & more'
    description = f'{TEST_DESCRIPTION} </script><script>alert("d")</script> "quoted" & <b>bold</b>'
    publication.value = valid_base_meta(title=title, description=description)
    publication.save()

    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()
    parser = _HeadParser()
    parser.feed(body)

    assert 'alert("t")</script>' not in body
    assert 'alert("d")</script>' not in body
    assert len(parser.json_ld) == 1
    payload = json.loads(parser.json_ld[0])
    assert payload["name"] == title
    assert payload["description"] == description
    for name in ("citation_title", "DC.title"):
        assert parser.meta[name] == title
    assert parser.meta["og:title"] == f"{title} | Test Publisher"
    assert parser.text["title"] == f"{title} | Test Publisher"
    assert parser.text["h1"] == title
    assert parser.meta["description"] == parser.meta["og:description"]
    assert parser.meta["description"].startswith(TEST_DESCRIPTION)


def test_workbench_index_html_and_j2_share_index_base():
    """Tests render index.j2 but deployments render index.html; both extend index_base.html, which holds all the
    metadata, and index.html only changes how the client loads."""
    j2 = (WORKBENCH_TEMPLATES / "index.j2").read_text()
    html = (WORKBENCH_TEMPLATES / "index.html").read_text()
    base = (WORKBENCH_TEMPLATES / "index_base.html").read_text()

    for template in (j2, html):
        assert template.startswith('{% extends "portal/apps/workbench/index_base.html" %}')
    assert _TEMPLATE_BLOCKS.findall(j2) == []
    assert _TEMPLATE_BLOCKS.findall(html) == ["scripts"]
    for block in ("google_citation_meta", "robots", "title", "content", "scripts"):
        assert block in _TEMPLATE_BLOCKS.findall(base), block


def test_index_view_renders_deployed_index_html(client, settings, publication):
    """index.html, with a stub for the client build it includes, serves the same metadata as index.j2."""
    engine = deepcopy(settings.TEMPLATES[0])
    engine["OPTIONS"]["loaders"] = [
        ("django.template.loaders.locmem.Loader", {"index.html": "<!-- client build -->"}),
        *engine["OPTIONS"]["loaders"][1:],
    ]
    settings.TEMPLATES = [engine]
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert "<!-- client build -->" in body
    assert "window.__INITIAL_SETUP_COMPLETE__" in body
    assert '<meta name="citation_title" content="Test Dataset">' in body
    assert '<script type="application/ld+json">' in body
    assert "<h1>Test Dataset</h1>" in body


def test_index_view_renders_citation_and_dc_meta_tags(client, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    assert '<meta name="citation_title" content="Test Dataset">' in body
    assert '<meta name="citation_author" content="Lovelace, Ada">' in body
    assert '<meta name="citation_language" content="en">' in body
    assert '<meta name="citation_author_institution" content="Test University">' in body
    assert '<meta name="citation_doi" content="10.1234/test-doi">' in body
    assert '<meta name="citation_publisher" content="Test Publisher">' in body
    assert '<meta name="DC.title" content="Test Dataset">' in body
    assert '<meta name="DC.creator" content="Ada Lovelace">' in body
    assert '<meta name="DC.rights" content="https://opendatacommons.org/licenses/by/1-0/">' in body
    assert '<meta name="DC.identifier" content="https://doi.org/10.1234/test-doi">' in body


def test_index_view_follows_each_citation_author_with_the_publication_institution(client, publication):
    """Each citation_author is followed by the publication-level institution, whatever the author's own."""
    publication.value = valid_base_meta(
        institution=" University of Texas at Austin ",
        authors=[
            {**full_author(), "institution": "University of Cambridge"},
            {"first_name": "Grace", "last_name": "Hopper"},
        ],
    )
    publication.save()

    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    tags = re.findall(r'<meta name="(citation_author(?:_institution)?)" content="([^"]*)">', body)
    assert tags == [
        ("citation_author", "Lovelace, Ada"),
        ("citation_author_institution", "University of Texas at Austin"),
        ("citation_author", "Hopper, Grace"),
        ("citation_author_institution", "University of Texas at Austin"),
    ]


def test_index_view_omits_citation_author_institution_without_publication_institution(client, publication):
    publication.value = valid_base_meta(institution="", authors=[{**full_author(), "institution": "Somewhere"}])
    publication.save()

    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()
    assert '<meta name="citation_author" content="Lovelace, Ada">' in body
    assert "citation_author_institution" not in body


@pytest.mark.parametrize("publisher", [None, "", "  "])
def test_index_view_omits_publisher_tags_without_a_publisher(client, settings, publication, publisher):
    settings.PORTAL_PUBLICATION_PUBLISHER = publisher
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert '<meta name="citation_title" content="Test Dataset">' in body
    assert "DC.publisher" not in body
    assert "citation_publisher" not in body
    assert 'content="None"' not in body
    assert "<title>Test Dataset | " in body


@pytest.mark.parametrize("overrides", [{"authors": []}, {"publicationDate": None}], ids=["no_authors", "no_date"])
def test_index_view_omits_scholar_tags_without_authors_and_date(client, publication, overrides):
    """Scholar requires an author and a date, so no partial citation_* set; DC and JSON-LD still render."""
    publication.value = valid_base_meta(
        fileObjs=[{"type": "file", "name": "paper.pdf", "path": "/files/paper.pdf"}], **overrides
    )
    publication.save()

    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert 'name="citation_' not in body
    assert '<meta name="DC.title" content="Test Dataset">' in body
    assert "application/ld+json" in body


def test_index_view_renders_citation_pdf_url_when_pdf_present(client):
    pub = Publication.objects.create(
        project_id="test.project-2",
        value=valid_base_meta(
            fileObjs=[{"type": "file", "name": "paper.pdf", "path": "/files/paper.pdf"}],
        ),
        tree={},
    )
    url = reverse("publications:index", kwargs={"project_id": pub.project_id})
    body = client.get(url).content.decode()

    expected_pdf_url = reverse(
        "publications:file_download", kwargs={"project_id": pub.project_id, "path": "files/paper.pdf"}
    )
    assert f'<meta name="citation_pdf_url" content="http://testserver{expected_pdf_url}">' in body


def test_index_view_renders_title_and_description_from_publication(client, publication):
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    title_match = re.search(r"<title>(.*?)</title>", body, re.DOTALL)
    assert title_match is not None
    assert title_match.group(1).strip() == "Test Dataset | test"
    assert TEST_DESCRIPTION in body


@pytest.mark.parametrize("on_publication_route", [True, False])
def test_index_view_names_publisher_on_landing_pages_only(client, settings, publication, on_publication_route):
    """A landing page's title suffix and og:site_name name the publisher; app-shell pages keep "Workbench" and the
    portal namespace."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    if on_publication_route:
        url = get_landing_page_path(publication.project_id, publication.version)
    else:
        url = "/published-datasets/not-a-real-project/"
    body = client.get(url).content.decode()

    title = re.search(r"<title>(.*?)</title>", body, re.S).group(1)
    og_title = re.search(r'<meta property="og:title" content="([^"]*)">', body).group(1)
    site_name = re.search(r'<meta property="og:site_name" content="([^"]*)">', body).group(1)
    if on_publication_route:
        assert title == og_title == "Test Dataset | Test Publisher"
        assert site_name == "Test Publisher"
    else:
        assert title == og_title == "Workbench"
        assert site_name == "test"


def test_index_view_publication_route_is_indexable(client, publication):
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    assert 'content="' in body
    robots_match = re.search(r'<meta name="robots" content="([^"]*)">', body)
    assert robots_match is not None
    assert "index, follow, max-image-preview:large" in robots_match.group(1)


def test_index_view_app_shell_has_no_robots_tag_unless_portal_opts_in(client, settings):
    """Only portals that set PORTAL_NOINDEX_APP_SHELL (DPMP) mark the app shell noindex."""
    settings.PORTAL_NOINDEX_APP_SHELL = False

    assert ROBOTS_META.search(client.get("/public-data/").content.decode()) is None


def test_index_view_landing_page_is_indexable_without_portal_opt_in(client, settings, publication):
    settings.PORTAL_NOINDEX_APP_SHELL = False
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert ROBOTS_META.findall(body) == ["index, follow, max-image-preview:large"]


def test_index_view_app_shell_keeps_default_head_unless_portal_opts_in(client, settings):
    """Without PORTAL_NOINDEX_APP_SHELL, the app shell keeps its description and gets no share-card tags."""
    settings.PORTAL_NOINDEX_APP_SHELL = False
    body = client.get("/public-data/").content.decode()

    assert SHARE_CARD_META.search(body) is None
    assert "Explore published research datasets" not in body
    assert '<meta name="description" content="">' in body


def test_index_view_app_shell_has_share_cards_when_portal_opts_in(client):
    body = client.get("/public-data/").content.decode()

    assert '<meta property="og:url" content="http://testserver/public-data/">' in body
    assert "Explore published research datasets and computational tools on test." in body


def test_index_view_landing_page_has_share_cards_without_portal_opt_in(client, settings, publication):
    settings.PORTAL_NOINDEX_APP_SHELL = False
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    assert f'<meta property="og:url" content="http://testserver{url}">' in body
    assert re.search(r'<meta property="og:title" content="Test Dataset \| [^"]*">', body)


def test_index_view_app_shell_canonical_url_drops_query_string(client):
    body = client.get("/public-data/?utm_source=x&page=2").content.decode()

    assert '<link rel="canonical" href="http://testserver/public-data/">' in body
    assert "utm_source" not in body


def test_index_view_app_shell_keeps_default_canonical_unless_portal_opts_in(client, settings):
    """Without PORTAL_NOINDEX_APP_SHELL, the canonical URL is the full request path."""
    settings.PORTAL_NOINDEX_APP_SHELL = False
    body = client.get("/public-data/?utm_source=x&page=2").content.decode()

    assert '<link rel="canonical" href="/public-data/?utm_source=x&amp;page=2">' in body


def test_index_view_landing_page_keeps_description_and_canonical_without_portal_opt_in(client, settings, publication):
    """A landing page's description and canonical URL don't depend on PORTAL_NOINDEX_APP_SHELL."""
    settings.PORTAL_NOINDEX_APP_SHELL = False
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    assert f'<link rel="canonical" href="http://testserver{url}">' in body
    assert f'<meta name="description" content="{TEST_DESCRIPTION[:20]}' in body


@pytest.mark.parametrize("state", ["withdrawn", "mid_publish"])
@pytest.mark.parametrize("noindex_app_shell", [True, False])
def test_index_view_unindexable_publication_is_noindex_either_way(
    client, settings, publication, state, noindex_app_shell
):
    """A withdrawn or mid-publish page stays noindex either way, with exactly one robots tag."""
    settings.PORTAL_NOINDEX_APP_SHELL = noindex_app_shell
    if state == "withdrawn":
        publication.is_published = False
    else:
        publication.is_indexable = False
    publication.save()

    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert ROBOTS_META.findall(body) == ["noindex, follow"]


@pytest.mark.parametrize("on_publication_route", [True, False])
def test_index_view_head_values_have_no_surrounding_whitespace(client, publication, on_publication_route):
    """Block overrides render inside <title>/<meta content>, so stray template whitespace must not leak in."""
    if on_publication_route:
        url = get_landing_page_path(publication.project_id, publication.version)
    else:
        url = "/published-datasets/not-a-real-project/"
    body = client.get(url).content.decode()

    values = [re.search(r"<title>(.*?)</title>", body, re.S).group(1)]
    for attr, name in [
        ("name", "robots"),
        ("name", "description"),
        ("property", "og:title"),
        ("property", "og:site_name"),
        ("property", "og:description"),
        ("name", "twitter:card"),
    ]:
        values.append(re.search(rf'<meta {attr}="{re.escape(name)}" content="([^"]*)">', body).group(1))

    for value in values:
        assert value
        assert value == value.strip()
        assert "\n" not in value
    if on_publication_route:
        assert values[:2] == ["Test Dataset | test", "index, follow, max-image-preview:large"]
    else:
        assert values[:2] == ["Workbench", "noindex, follow"]


def test_index_view_mid_publish_publication_is_noindex_without_metadata(client, publication):
    """Until files and DOI are live, the page is served like a withdrawn one: noindex, no JSON-LD or citations."""
    publication.is_indexable = False
    publication.save()

    response = client.get(get_landing_page_path(publication.project_id, publication.version))
    body = response.content.decode()

    assert response.status_code == 200
    assert re.search(r'<meta name="robots" content="([^"]*)">', body).group(1) == "noindex, follow"
    assert "application/ld+json" not in body
    assert "citation_title" not in body


@pytest.mark.parametrize(
    "publication_date,expected",
    [("2024-05-01", ["2024-05-01"]), ("2024-05-01T12:30:00", ["2024-05-01"]), (None, [])],
)
def test_index_view_dc_date_only_when_publication_has_a_date(client, settings, publication_date, expected):
    """DC.date is omitted, not content="None", when there's no date."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    pub = Publication.objects.create(
        project_id="test.project-1",
        value=valid_base_meta(publicationDate=publication_date),
        tree={},
        is_published=True,
    )

    body = client.get(reverse("publications:index", kwargs={"project_id": pub.project_id})).content.decode()

    assert re.findall(r'<meta name="DC.date" content="([^"]*)">', body) == expected
    assert 'name="DC.title"' in body


def test_index_view_fallback_route_is_noindex(client):
    body = client.get("/published-datasets/not-a-real-project/").content.decode()

    robots_match = re.search(r'<meta name="robots" content="([^"]*)">', body)
    assert robots_match is not None
    assert robots_match.group(1).strip() == "noindex, follow"
    assert "citation_title" not in body
    assert "application/ld+json" not in body


def test_index_view_renders_og_image_when_cover_image_configured(client, settings, publication):
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    expected_url = "http://testserver/published-datasets/test.project.published.test.project-1/cover-image"
    assert f'<meta property="og:image" content="{expected_url}">' in body
    assert f'<meta name="twitter:image" content="{expected_url}">' in body
    card_match = re.search(r'<meta name="twitter:card" content="([^"]*)">', body)
    assert card_match is not None
    assert card_match.group(1).strip() == "summary_large_image"


def test_index_view_omits_og_image_without_cover_image_configured(client, publication):
    url = get_landing_page_path(publication.project_id, publication.version)
    body = client.get(url).content.decode()

    assert 'property="og:image"' not in body
    assert 'name="twitter:image"' not in body
    card_match = re.search(r'<meta name="twitter:card" content="([^"]*)">', body)
    assert card_match is not None
    assert card_match.group(1).strip() == "summary"


# --- Filenames the file_download route used to reject (newlines) ---


@pytest.mark.parametrize(
    "path",
    ["new\nline.txt", "trailing-newline\n", "dir/sub dir/tab\there.txt", "back\\slash.txt", "plain.csv"],
)
def test_file_download_url_round_trips_any_filename(path):
    """Every legal filename reverses to a URL resolving back to the same path. The old `.+` pattern made reverse()
    raise on embedded newlines and produced dead URLs for trailing ones."""
    url = reverse("publications:file_download", kwargs={"project_id": "test.project-1", "path": path})

    match = resolve(unquote(url))

    assert match.url_name == "file_download"
    assert match.kwargs == {"project_id": "test.project-1", "path": path}


def test_newline_filename_keeps_landing_page_indexable_with_json_ld(client, settings):
    """One newline-named file used to break the whole page's JSON-LD (NoReverseMatch)."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    file_objs = [
        {"type": "file", "name": "data.csv", "path": "/data.csv", "sha256": "abc123"},
        {"type": "file", "name": "new\nline.pdf", "path": "/docs/new\nline.pdf", "sha256": "def456"},
    ]
    pub = Publication.objects.create(
        project_id="test.project-2", value=valid_base_meta(fileObjs=file_objs), tree={}, is_published=True
    )

    body = client.get(reverse("publications:index", kwargs={"project_id": pub.project_id})).content.decode()

    robots_match = re.search(r'<meta name="robots" content="([^"]*)">', body)
    assert robots_match.group(1).strip() == "index, follow, max-image-preview:large"
    schema = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.S).group(1))
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    newline_file = schema["distribution"][1]
    assert newline_file["@id"] == newline_file["contentUrl"]
    assert newline_file["contentUrl"].endswith("/files/docs/new%0Aline.pdf")
    # The only PDF is the newline-named one, so it's also citation_pdf_url.
    assert 'name="citation_pdf_url" content="' in body
    assert "test.project-2" in client.get(reverse("sitemap")).content.decode()


def test_newline_filename_download_redirects_to_web_mirror(client, settings):
    """The contentUrl works: it resolves, passes the allow-list and redirects with the newline percent-encoded."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    Publication.objects.create(
        project_id="test.project-1",
        version=1,
        value=valid_base_meta(fileObjs=[{"type": "file", "name": "a\nb.bin", "path": "/dir/a\nb.bin"}]),
        tree={},
    )
    url = reverse("publications:file_download", kwargs={"project_id": "test.project-1", "path": "dir/a\nb.bin"})

    response = client.get(url)

    assert response.status_code == 302
    assert response["Location"] == f"{WEB_BASE_URL}/test.project-1/dir/a%0Ab.bin"


def test_newline_filename_download_streams_from_tapis_without_mirror(client, requests_mock, v1_publication):
    v1_publication.value = valid_base_meta(fileObjs=[{"type": "file", "name": "a\nb.bin", "path": "/a\nb.bin"}])
    v1_publication.save()
    requests_mock.get(f"{TAPIS_CONTENT_URL}/test.project.published.test.project-1/a%0Ab.bin", content=b"bytes")
    url = reverse("publications:file_download", kwargs={"project_id": "test.project-1", "path": "a\nb.bin"})

    response = client.get(url)

    assert response.status_code == 200
    assert b"".join(response.streaming_content) == b"bytes"
    # Django uses filename*= rather than a raw newline in the header.
    assert response["Content-Disposition"] == "attachment; filename*=utf-8''a%0Ab.bin"


def test_undeclared_newline_path_is_still_404(client, settings, v1_publication):
    """Allowing newlines doesn't widen the allow-list."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    url = reverse("publications:file_download", kwargs={"project_id": "test.project-1", "path": "data.csv\n"})

    assert client.get(url).status_code == 404


@patch("portal.apps.public_data.links.logger")
def test_unreversible_file_is_skipped_not_fatal(mock_logger, rf, settings, publication):
    """A file whose URL can't be built is omitted (from distribution and citation_pdf_url) and logged, not fatal."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    file_objs = [
        {"type": "file", "name": "bad.pdf", "path": "/bad.pdf"},
        {"type": "file", "name": "good.csv", "path": "/good.csv"},
    ]
    real_reverse = reverse

    def reverse_rejecting_bad(viewname, kwargs=None, **extra):
        if kwargs and kwargs.get("path") == "bad.pdf":
            raise NoReverseMatch("simulated")
        return real_reverse(viewname, kwargs=kwargs, **extra)

    request = make_request(rf)
    with patch("portal.apps.public_data.links.reverse", side_effect=reverse_rejecting_bad):
        distribution = _get_distribution(file_objs, "test.project-1", request)
        pdf_url = get_citation_pdf_url(file_objs, "test.project-1", request)
        assert get_publication_file_url("test.project-1", "bad.pdf", request) is None

    assert [file_object["@id"] for file_object in distribution] == [f"{FILES_URL}good.csv"]
    assert pdf_url is None
    assert "bad.pdf" in mock_logger.warning.call_args.args[0]


# --- Catalog page (/published-datasets/) ---


def test_catalog_page_is_indexable_and_lists_published_datasets_newest_first(client, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    older = Publication.objects.create(
        project_id="test.project-1", version=1, value=valid_base_meta(title="Older"), tree={}
    )
    Publication.objects.filter(pk=older.pk).update(created=older.created.replace(year=2020))
    Publication.objects.create(project_id="test.project-2", version=3, value=valid_base_meta(title="Newer"), tree={})

    response = client.get(CATALOG_PATH)
    body = response.content.decode()

    assert response.status_code == 200
    assert ROBOTS_META.findall(body) == ["index, follow, max-image-preview:large"]
    assert re.search(r"<title>(.*?)</title>", body, re.S).group(1) == "Published datasets | Test Publisher"
    assert '<meta property="og:title" content="Published datasets | Test Publisher">' in body
    assert '<meta name="description" content="Browse the research datasets published by Test Publisher.">' in body
    assert f'<link rel="canonical" href="http://testserver{CATALOG_PATH}">' in body
    assert "<h1>Published datasets</h1>" in _react_root(body)
    assert _catalog_links(body) == [
        (f"http://testserver{get_landing_page_path('test.project-2', 3)}", "Newer"),
        (f"http://testserver{get_landing_page_path('test.project-1', 1)}", "Older"),
    ]


def test_catalog_page_leaves_out_withdrawn_mid_publish_and_untitled_datasets(client):
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(title="Listed"), tree={})
    Publication.objects.create(
        project_id="test.project-2", value=valid_base_meta(title="Withdrawn"), tree={}, is_published=False
    )
    Publication.objects.create(
        project_id="test.project-3", value=valid_base_meta(title="Mid publish"), tree={}, is_indexable=False
    )
    Publication.objects.create(project_id="test.project-4", value=valid_base_meta(title="  "), tree={})

    body = client.get(CATALOG_PATH).content.decode()

    assert [title for _, title in _catalog_links(body)] == ["Listed"]


def test_catalog_page_escapes_titles(client):
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(title="Rocks & <pores>"), tree={})

    body = client.get(CATALOG_PATH).content.decode()

    assert "Rocks &amp; &lt;pores&gt;</a>" in _react_root(body)
    assert "<pores>" not in body


def test_catalog_page_canonical_url_drops_query_string(client):
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={})

    response = client.get(f"{CATALOG_PATH}?utm_source=x")

    assert response.status_code == 200
    assert f'<link rel="canonical" href="http://testserver{CATALOG_PATH}">' in response.content.decode()


def test_catalog_page_uses_configured_origin(client, settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "https://data.example.org/published-datasets"
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={})

    body = client.get(CATALOG_PATH).content.decode()

    assert f'<link rel="canonical" href="https://data.example.org{CATALOG_PATH}">' in body
    assert _catalog_links(body)[0][0].startswith("https://data.example.org/published-datasets/")


def test_catalog_page_without_datasets_is_still_indexable(client):
    """The sitemap always lists the catalog page, so it's indexable before anything is published."""
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={}, is_published=False)

    response = client.get(CATALOG_PATH)
    body = response.content.decode()

    assert response.context["catalog_datasets"] == []
    assert ROBOTS_META.findall(body) == ["index, follow, max-image-preview:large"]
    assert "<h1>Published datasets</h1>" in body
    assert "No datasets have been published yet." in body
    assert "test.project-1" not in body


@pytest.mark.parametrize(
    "prefix,path",
    [
        # The /public-data/ root is the client's Public Data view, not the catalog.
        ("/published-datasets", "/public-data/"),
        # Landing pages are canonical under /public-data/, so /published-datasets/ is just the app.
        ("", CATALOG_PATH),
        # Only the root of the mount is the catalog.
        ("/published-datasets", f"{CATALOG_PATH}not-a-real-project/"),
    ],
)
def test_only_the_landing_mount_root_is_the_catalog(client, settings, prefix, path):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = prefix
    Publication.objects.create(project_id="test.project-1", value=valid_base_meta(), tree={})

    response = client.get(path)

    assert response.status_code == 200
    assert "catalog_datasets" not in response.context
    assert ROBOTS_META.findall(response.content.decode()) == ["noindex, follow"]
