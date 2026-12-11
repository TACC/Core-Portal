import json
import posixpath
import re
from copy import deepcopy
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

import networkx as nx
import pytest
import requests
from django.core.cache import cache
from django.http import Http404
from django.test import RequestFactory
from django.urls import NoReverseMatch, resolve, reverse
from django.utils.html import escape

from portal.apps.projects.schema_models.license_urls import LICENSE_URLS
from portal.apps.projects.workspace_operations.datacite_operations import get_datacite_json
from portal.apps.public_data.citations import (
    format_citation_author,
    format_citation_date,
    get_apa_citation,
    get_bibtex_citation,
    get_citation_pdf_url,
    get_citations,
)
from portal.apps.public_data.links import (
    get_cover_image_url,
    get_croissant_url,
    get_landing_page_url,
    get_publication_file_url,
    get_publication_origin,
)
from portal.apps.public_data.schema_org import (
    SchemaOrgValidationError,
    _cap_file_objects,
    _format_content_size,
    _get_archive_file_object,
    _get_distribution,
    _get_iso_8601_coverage,
    _get_license,
    _get_orcid_same_as,
    _get_record_sets,
    _has_type,
    dumps_json_ld,
    get_citation_context,
    get_schema_org_json,
    get_unique_publication_file_objs,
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


# SitemapView caches its body, so a sitemap built by one test mustn't be served to the next.
@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def rf():
    return RequestFactory()


def make_request(rf, path="/"):
    return rf.get(path)


# Where test.project-1's files are served (`file_download`); also each file's Croissant `@id`.
FILES_URL = "http://testserver/published-datasets/test.project.published.test.project-1/files/"


def full_author(orcid="0000-0002-1825-0097"):
    return {"first_name": "Ada", "last_name": "Lovelace", "email": "ada@example.com", "orcid_id": orcid}


# Within Google's 50-5000 character range, so the length warning only fires where tested.
TEST_DESCRIPTION = "A dataset for testing the published-dataset landing page metadata."


def valid_base_meta(**overrides):
    meta = {
        "title": "Test Dataset",
        "description": TEST_DESCRIPTION,
        "license": "ODC-BY 1.0",
        "authors": [full_author()],
        "publicationDate": "2024-05-01",
        "doi": "10.1234/test-doi",
        "institution": "Test University",
        "keywords": "alpha, beta",
        "coverImage": "/cover.png",
        "fileObjs": [
            {
                "type": "file",
                "name": "data.csv",
                "path": "/data.csv",
                "length": 2048,
                "sha256": "abc123",
                "columns": [{"name": "col1", "dataType": "sc:Text"}],
            }
        ],
        "relatedPublications": [
            {
                "publicationType": "context",
                "publicationTitle": "A related paper",
                "publicationAuthor": "Someone Else",
                "publicationDateOfPublication": "2023-01-01",
                "publicationLink": "https://example.com/paper",
                "publicationDoi": "10.9999/related",
                "publicationPublisher": "Related Press",
            }
        ],
    }
    meta.update(overrides)
    return meta


@pytest.fixture
def publication(db):
    return Publication.objects.create(
        project_id="test.project-1",
        value=valid_base_meta(),
        tree={},
        version=3,
    )


# --- _get_license ---


def test_get_license_passes_through_existing_url():
    assert _get_license({"license": "https://example.com/license"}, "p1") == "https://example.com/license"
    assert _get_license({"license": "http://example.com/license"}, "p1") == "http://example.com/license"


def test_get_license_resolves_known_label():
    assert _get_license({"license": "ODC-BY 1.0"}, "p1") == LICENSE_URLS["ODC-BY 1.0"]


def test_get_license_raises_for_unmapped_label():
    with pytest.raises(SchemaOrgValidationError, match="unmapped-license"):
        _get_license({"license": "unmapped-license"}, "p1")


@pytest.mark.parametrize("base_meta", [{}, {"license": None}, {"license": ""}])
def test_get_license_falsy_passthrough(base_meta):
    assert _get_license(base_meta, "p1") == base_meta.get("license")


# --- _get_orcid_same_as ---


@pytest.mark.parametrize(
    "orcid", ["https://orcid.org/0000-0002-1825-0097", "http://www.orcid.org/0000-0002-1825-0097/"]
)
def test_get_orcid_same_as_normalizes_url(orcid):
    assert _get_orcid_same_as({"orcid_id": orcid}) == "https://orcid.org/0000-0002-1825-0097"


def test_get_orcid_same_as_rejects_non_orcid_url():
    assert _get_orcid_same_as({"orcid_id": "https://example.com/0000-0002-1825-0097"}) is None


@pytest.mark.parametrize("orcid", ["0000-0002-1825-0097", "0000-0002-9079-593X"])
def test_get_orcid_same_as_valid_raw_id(orcid):
    assert _get_orcid_same_as({"orcid_id": orcid}) == f"https://orcid.org/{orcid}"


@pytest.mark.parametrize("orcid", ["not-an-orcid", "1234-5678-9012", "0000-0002-1825-00977"])
def test_get_orcid_same_as_invalid_format(orcid):
    assert _get_orcid_same_as({"orcid_id": orcid}) is None


@pytest.mark.parametrize("author", [{}, {"orcid_id": ""}, {"orcid_id": "  "}])
def test_get_orcid_same_as_missing(author):
    assert _get_orcid_same_as(author) is None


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


# --- _format_content_size ---


@pytest.mark.parametrize(
    "num_bytes,expected",
    [
        (0, "0 B"),
        (500, "500 B"),
        (999, "999 B"),
        (1000, "1.0 KB"),
        (2048, "2.0 KB"),
        (1024 * 1024, "1.0 MB"),
        (1500 * 1000, "1.5 MB"),
        (1000**3, "1.0 GB"),
        (1000**4, "1.0 TB"),
        (1000**5, "1000.0 TB"),
        # Just under a unit boundary: rounds into the next unit, not to "1000.0" of this one.
        (999_949, "999.9 KB"),
        (999_950, "1.0 MB"),
        (999_999, "1.0 MB"),
        (999_999_999, "1.0 GB"),
        (999_999_999_999, "1.0 TB"),
    ],
)
def test_format_content_size(num_bytes, expected):
    assert _format_content_size(num_bytes) == expected


# --- _get_distribution ---


def test_get_distribution_builds_file_objects(rf):
    request = make_request(rf)
    base_meta = {
        "fileObjs": [
            {
                "type": "file",
                "name": "data.csv",
                "path": "/data.csv",
                "length": 2048,
                "sha256": "abc123",
            }
        ]
    }
    distribution = _get_distribution(base_meta["fileObjs"], "test.project-1", request)
    assert len(distribution) == 1
    file_object = distribution[0]
    assert file_object["@type"] == ["cr:FileObject", "DataDownload"]
    assert file_object["@id"] == f"{FILES_URL}data.csv"
    assert file_object["name"] == "data.csv"
    assert (
        file_object["contentUrl"]
        == "http://testserver/published-datasets/test.project.published.test.project-1/files/data.csv"
    )
    assert file_object["encodingFormat"] == "text/csv"
    assert file_object["contentSize"] == "2.0 KB"
    assert file_object["sha256"] == "abc123"


def test_get_distribution_skips_non_file_and_incomplete_entries(rf):
    request = make_request(rf)
    base_meta = {
        "fileObjs": [
            {"type": "folder", "name": "folder", "path": "/folder"},
            {"type": "file", "name": "", "path": "/no-name.csv"},
            {"type": "file", "name": "no-path.csv", "path": ""},
            {"type": "dir", "name": "", "path": "/no-name-dir"},
            {"type": "dir", "name": "no-path-dir", "path": "/"},
        ]
    }
    assert _get_distribution(base_meta["fileObjs"], "test.project-1", request) == []


def test_get_distribution_omits_directories_without_archive(rf):
    """Without a ZIP, a directory has no `contentUrl` for Google and no glob Croissant can expand."""
    request = make_request(rf)
    file_objs = [{"type": "dir", "name": "raw scans", "path": "/sample1/raw scans/"}]
    assert _get_distribution(file_objs, "test.project-1", request) == []


def test_get_distribution_builds_file_sets_inside_archive(rf):
    request = make_request(rf)
    file_objs = [{"type": "dir", "name": "raw scans", "path": "/sample1/raw scans/"}]
    archive = {"@type": ["cr:FileObject", "DataDownload"], "@id": ARCHIVE_URL, "contentUrl": ARCHIVE_URL}
    distribution = _get_distribution(file_objs, "test.project-1", request, archive, "test.project-1v3", file_sets=True)
    assert distribution == [
        {
            "@type": "cr:FileSet",
            "@id": f"{FILES_URL}sample1/raw%20scans/",
            "name": "raw scans",
            "encodingFormat": "application/octet-stream",
            "containedIn": {"@id": ARCHIVE_URL},
            "includes": "test.project-1v3/sample1/raw scans/**",
        },
        archive,
    ]


def test_get_distribution_leaves_directories_out_without_file_sets(rf):
    """The landing page lists the ZIP but no FileSets, which would just repeat the ZIP's download."""
    request = make_request(rf)
    file_objs = [{"type": "dir", "name": "raw scans", "path": "/sample1/raw scans/"}]
    archive = {"@type": ["cr:FileObject", "DataDownload"], "@id": ARCHIVE_URL, "contentUrl": ARCHIVE_URL}
    assert _get_distribution(file_objs, "test.project-1", request, archive, "test.project-1v3") == [archive]


def test_get_distribution_percent_encodes_path_and_defaults_encoding_format(rf):
    request = make_request(rf)
    base_meta = {"fileObjs": [{"type": "file", "name": "weird.unknownext", "path": "sub dir/data file.bin"}]}
    distribution = _get_distribution(base_meta["fileObjs"], "test.project-1", request)
    file_object = distribution[0]
    assert file_object["@id"] == f"{FILES_URL}sub%20dir/data%20file.bin"
    assert file_object["contentUrl"].endswith("/files/sub%20dir/data%20file.bin")
    assert file_object["encodingFormat"] == "application/octet-stream"
    assert "contentSize" not in file_object
    assert "sha256" not in file_object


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


# --- _get_record_sets ---


def test_get_record_sets_skips_missing_columns_or_path(rf):
    base_meta = {
        "fileObjs": [
            {"path": "/no-columns.csv"},
            {"columns": [{"name": "a"}], "path": ""},
        ]
    }
    assert _get_record_sets(base_meta["fileObjs"], "test.project-1", make_request(rf)) == []


def test_get_record_sets_builds_fields_and_skips_unnamed_columns(rf):
    base_meta = {
        "fileObjs": [
            {
                "name": "data.csv",
                "path": "/data.csv",
                "columns": [{"name": "col1", "dataType": "sc:Integer"}, {"name": ""}, {}],
            }
        ]
    }
    record_sets = _get_record_sets(base_meta["fileObjs"], "test.project-1", make_request(rf))
    assert len(record_sets) == 1
    record_set = record_sets[0]
    assert record_set["@type"] == "cr:RecordSet"
    assert record_set["@id"] == f"{FILES_URL}data.csv#records"
    assert record_set["name"] == "data.csv"
    assert len(record_set["field"]) == 1
    field = record_set["field"][0]
    assert field["@id"] == f"{FILES_URL}data.csv#records/col1"
    assert field["name"] == "col1"
    assert field["dataType"] == "sc:Integer"
    assert field["source"] == {"fileObject": {"@id": f"{FILES_URL}data.csv"}, "extract": {"column": "col1"}}


def test_get_record_sets_default_data_type(rf):
    base_meta = {"fileObjs": [{"name": "data.csv", "path": "/data.csv", "columns": [{"name": "col1"}]}]}
    field = _get_record_sets(base_meta["fileObjs"], "test.project-1", make_request(rf))[0]["field"][0]
    assert field["dataType"] == "sc:Text"


def test_get_record_sets_ids_are_unique_for_a_column_named_records(rf):
    """A column named "records" must not share its recordSet's @id (Croissant requires unique @ids)."""
    file_objs = [{"name": "data.csv", "path": "/data.csv", "columns": [{"name": "records"}, {"name": "x"}]}]

    record_set = _get_record_sets(file_objs, "test.project-1", make_request(rf))[0]
    ids = [record_set["@id"]] + [field["@id"] for field in record_set["field"]] + [f"{FILES_URL}data.csv"]

    assert len(ids) == len(set(ids))


def test_get_record_sets_encodes_special_characters_in_ids(rf):
    file_objs = [{"name": "a#b c.csv", "path": "/dir/a#b c.csv", "columns": [{"name": "x/y#z"}]}]

    record_set = _get_record_sets(file_objs, "test.project-1", make_request(rf))[0]

    assert record_set["@id"] == f"{FILES_URL}dir/a%23b%20c.csv#records"
    field = record_set["field"][0]
    assert field["@id"] == f"{FILES_URL}dir/a%23b%20c.csv#records/x%2Fy%23z"
    # Names stay raw: `extract.column` must match the file's actual header.
    assert field["name"] == "x/y#z"
    assert field["source"] == {"fileObject": {"@id": f"{FILES_URL}dir/a%23b%20c.csv"}, "extract": {"column": "x/y#z"}}


def test_get_record_sets_includes_tsv(rf):
    file_objs = [{"name": "data.tsv", "path": "/data.tsv", "columns": [{"name": "x"}]}]

    assert [record_set["@id"] for record_set in _get_record_sets(file_objs, "test.project-1", make_request(rf))] == [
        f"{FILES_URL}data.tsv#records"
    ]


@pytest.mark.parametrize("name", ["data.xlsx", "data.parquet", "data.json", "data"])
def test_get_record_sets_skips_formats_without_column_extraction(rf, name):
    """Croissant only defines `extract.column` for CSV/TSV."""
    file_objs = [{"name": name, "path": f"/{name}", "columns": [{"name": "x"}]}]

    assert _get_record_sets(file_objs, "test.project-1", make_request(rf)) == []


@patch("portal.apps.public_data.schema_org.logger")
def test_get_record_sets_skips_and_warns_on_duplicate_column_names(mock_logger, rf):
    file_objs = [
        {"name": "dupes.csv", "path": "/dupes.csv", "columns": [{"name": "x"}, {"name": "y"}, {"name": "x"}]},
        {"name": "ok.csv", "path": "/ok.csv", "columns": [{"name": "x"}]},
    ]

    record_sets = _get_record_sets(file_objs, "test.project-1", make_request(rf))

    assert [record_set["@id"] for record_set in record_sets] == [f"{FILES_URL}ok.csv#records"]
    mock_logger.warning.assert_called_once()
    assert "test.project-1" in mock_logger.warning.call_args.args[0]
    assert "dupes.csv" in mock_logger.warning.call_args.args[0]


def test_get_record_sets_skips_file_without_url(rf):
    """A file whose URL can't be built has no `distribution` entry to reference, so no recordSet."""
    file_objs = [{"name": "data.csv", "path": "/data.csv", "columns": [{"name": "x"}]}]

    with patch("portal.apps.public_data.links.reverse", side_effect=NoReverseMatch("simulated")):
        assert _get_record_sets(file_objs, "test.project-1", make_request(rf)) == []


def test_file_ids_differ_between_publications_with_the_same_file_name(rf, settings):
    """Absolute file URLs keep data.csv in two publications apart (relative @ids resolved against <base href>)."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    ids = []
    for project_id in ("test.project-1", "test.project-2"):
        pub = Publication.objects.create(project_id=project_id, value=valid_base_meta(), tree={})
        schema = get_schema_org_json(pub, project_id, request)
        assert schema["distribution"][0]["@id"] == schema["distribution"][0]["contentUrl"]
        assert schema["recordSet"][0]["field"][0]["source"]["fileObject"]["@id"] == schema["distribution"][0]["@id"]
        ids.append(schema["distribution"][0]["@id"])

    assert ids[0] != ids[1]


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


# --- get_apa_citation ---


def test_get_apa_citation_full_citation(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    base_meta = {"authors": [full_author()], "publicationDate": "2024-05-01", "title": "Test Dataset"}
    citation = get_apa_citation(base_meta, "10.1234/test-doi", "test.project-1", 1, request)
    assert citation == "Lovelace, A. (2024). Test Dataset. Test Publisher. https://doi.org/10.1234/test-doi"


def test_get_apa_citation_falls_back_to_landing_page_without_doi(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    base_meta = {"authors": [], "title": "Test Dataset"}
    citation = get_apa_citation(base_meta, None, "test.project-1", 1, request)
    landing_page = get_landing_page_url("test.project-1", 1, request)
    assert citation == f"Test Dataset. Test Publisher. {landing_page}"


def test_get_apa_citation_omits_missing_parts(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = None
    request = make_request(rf)
    base_meta = {}
    citation = get_apa_citation(base_meta, None, "test.project-1", 1, request)
    landing_page = get_landing_page_url("test.project-1", 1, request)
    assert citation == landing_page


@pytest.mark.parametrize("publisher,expected", [("  Test Publisher ", "Test Publisher."), ("   ", None)])
def test_get_apa_citation_and_bibtex_trim_the_publisher(rf, settings, publisher, expected):
    """The publisher comes from get_publisher_name: trimmed, and omitted when blank."""
    settings.PORTAL_PUBLICATION_PUBLISHER = publisher
    request = make_request(rf)
    base_meta = {"title": "Test Dataset"}

    apa = get_apa_citation(base_meta, None, "test.project-1", 1, request)
    bibtex = get_bibtex_citation(base_meta, None, "test.project-1", 1, request)

    if expected:
        assert f" {expected} " in apa
        assert "  publisher = {Test Publisher},\n" in bibtex
    else:
        assert apa.startswith("Test Dataset. http")
        assert "publisher" not in bibtex


def test_get_apa_citation_skips_authors_without_last_name(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    base_meta = {"authors": [{"first_name": "NoLastName"}], "title": "Test Dataset"}
    citation = get_apa_citation(base_meta, None, "test.project-1", 1, request)
    assert citation.startswith("Test Dataset.")


@pytest.mark.parametrize(
    "authors,expected_creators",
    [
        (
            [{"first_name": "Ada", "last_name": "Lovelace"}, {"first_name": "Alan", "last_name": "Turing"}],
            "Lovelace, A., & Turing, A.",
        ),
        (
            [
                {"first_name": "Ada", "last_name": "Lovelace"},
                {"first_name": "Alan", "last_name": "Turing"},
                {"first_name": "Grace", "last_name": "Hopper"},
            ],
            "Lovelace, A., Turing, A., & Hopper, G.",
        ),
        ([{"first_name": "Mary Ann", "last_name": "Evans"}], "Evans, M. A."),
        ([{"first_name": "Jean-Paul", "last_name": "Sartre"}], "Sartre, J.-P."),
        ([{"first_name": None, "last_name": "Lovelace"}], "Lovelace"),
        ([{"first_name": "Ada -", "last_name": " Lovelace "}], "Lovelace, A."),
    ],
)
def test_get_apa_citation_formats_authors_apa_style(rf, settings, authors, expected_creators):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    base_meta = {"authors": authors, "publicationDate": "2024-05-01", "title": "Test Dataset"}
    citation = get_apa_citation(base_meta, "10.1234/test-doi", "test.project-1", 1, request)
    assert citation == f"{expected_creators} (2024). Test Dataset. Test Publisher. https://doi.org/10.1234/test-doi"


def test_get_apa_citation_never_doubles_a_period(rf, settings):
    """Trailing initials or punctuation aren't doubled."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher Inc."
    request = make_request(rf)
    base_meta = {"authors": [full_author()], "title": "Is this a dataset?"}
    citation = get_apa_citation(base_meta, "10.1234/test-doi", "test.project-1", 1, request)
    assert citation == "Lovelace, A. Is this a dataset? Test Publisher Inc. https://doi.org/10.1234/test-doi"
    assert ".." not in citation


def test_get_apa_citation_year_without_authors(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = None
    request = make_request(rf)
    base_meta = {"publicationDate": "2024-05-01", "title": "Test Dataset"}
    citation = get_apa_citation(base_meta, "10.1234/test-doi", "test.project-1", 1, request)
    assert citation == "(2024). Test Dataset. https://doi.org/10.1234/test-doi"


# --- get_bibtex_citation ---


def test_get_bibtex_citation_full_entry(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    base_meta = {"authors": [full_author()], "publicationDate": "2024-05-01", "title": "Test Dataset"}

    citation = get_bibtex_citation(base_meta, "10.1234/test-doi", "test.project-1", 1, make_request(rf))

    assert citation == (
        "@misc{lovelace2024,\n"
        "  author = {Lovelace, Ada},\n"
        "  title = {Test Dataset},\n"
        "  publisher = {Test Publisher},\n"
        "  year = {2024},\n"
        "  doi = {10.1234/test-doi},\n"
        "  url = {https://doi.org/10.1234/test-doi}\n"
        "}"
    )


def test_get_bibtex_citation_without_doi_links_landing_page_and_omits_missing_parts(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = None
    request = make_request(rf)

    citation = get_bibtex_citation({"title": "Test Dataset"}, None, "test.project-1", 2, request)

    landing_page = get_landing_page_url("test.project-1", 2, request)
    assert citation == f"@misc{{testproject1,\n  title = {{Test Dataset}},\n  url = {{{landing_page}}}\n}}"


def test_get_bibtex_citation_joins_authors_with_and_skipping_those_without_last_name(rf, settings):
    base_meta = {
        "authors": [
            {"first_name": "Ada", "last_name": "Lovelace"},
            {"first_name": "NoLastName"},
            {"first_name": None, "last_name": "Turing"},
        ],
        "title": "Test Dataset",
    }

    citation = get_bibtex_citation(base_meta, "10.1234/test-doi", "test.project-1", 1, make_request(rf))

    assert "  author = {Lovelace, Ada and Turing},\n" in citation
    assert citation.startswith("@misc{lovelace,\n")


def test_get_bibtex_citation_escapes_tex_special_characters(rf, settings):
    settings.PORTAL_PUBLICATION_PUBLISHER = "R&D {Lab}"
    base_meta = {"title": "50% of #1 pores_x at $5 ~ a^b \\ c\nnext line", "authors": []}

    citation = get_bibtex_citation(base_meta, "10.1234/test-doi", "test.project-1", 1, make_request(rf))

    assert (
        r"  title = {50\% of \#1 pores\_x at \$5 \textasciitilde{} a\textasciicircum{}b \textbackslash{} c next line},"
        in citation
    )
    assert r"  publisher = {R\&D \{Lab\}}," in citation


def test_get_bibtex_citation_keeps_doi_verbatim_but_drops_braces(rf, settings):
    citation = get_bibtex_citation({"title": "T"}, "10.1234/a_b{c}", "test.project-1", 1, make_request(rf))

    assert "  doi = {10.1234/a_bc},\n" in citation


@pytest.mark.parametrize(
    "last_name,date,expected_key",
    [
        ("Gödel", "2024-05-01", "godel2024"),
        ("O'Brien-Smith", "", "obriensmith"),
        ("李", "2024-05-01", "testproject1"),
    ],
)
def test_get_bibtex_citation_key(rf, last_name, date, expected_key):
    base_meta = {"authors": [{"first_name": "A", "last_name": last_name}], "publicationDate": date, "title": "T"}

    citation = get_bibtex_citation(base_meta, None, "test.project-1", 1, make_request(rf))

    assert citation.startswith(f"@misc{{{expected_key},\n")


# --- get_citations ---


def test_get_citations_filters_by_type_and_requires_title():
    base_meta = {
        "relatedPublications": [
            {"publicationType": "cited_by", "publicationTitle": "Ignored, wrong type"},
            {"publicationType": "context", "publicationTitle": None},
            {
                "publicationType": "context",
                "publicationTitle": "Kept",
                "publicationAuthor": "Author A",
                "publicationDoi": "10.1/kept",
                "publicationLink": "https://example.com/kept",
            },
            {"publicationType": "linked_dataset", "publicationTitle": "Also kept"},
        ]
    }
    citations = get_citations(base_meta)
    assert [c["name"] for c in citations] == ["Kept", "Also kept"]


def test_get_citations_prefers_doi_identifier_and_includes_publisher():
    base_meta = {
        "relatedPublications": [
            {
                "publicationType": "context",
                "publicationTitle": "Kept",
                "publicationDoi": "10.1/kept",
                "publicationLink": "https://example.com/kept",
                "publicationPublisher": "Some Press",
            }
        ]
    }
    citation = get_citations(base_meta)[0]
    assert citation["identifier"] == "https://doi.org/10.1/kept"
    assert citation["publisher"] == {"@type": "Organization", "name": "Some Press"}


def test_get_citations_emits_author_as_person():
    """Google's Dataset guidelines want `author` as a Person/Organization object, not a bare string."""
    base_meta = {
        "relatedPublications": [
            {"publicationType": "context", "publicationTitle": "Kept", "publicationAuthor": "Author A"}
        ]
    }
    assert get_citations(base_meta)[0]["author"] == {"@type": "Person", "name": "Author A"}


@pytest.mark.parametrize("author", [None, ""])
def test_get_citations_omits_missing_author(author):
    base_meta = {
        "relatedPublications": [{"publicationType": "context", "publicationTitle": "Kept", "publicationAuthor": author}]
    }
    assert "author" not in get_citations(base_meta)[0]


def test_get_citations_strips_empty_fields():
    base_meta = {
        "relatedPublications": [{"publicationType": "context", "publicationTitle": "Kept", "publicationAuthor": None}]
    }
    citation = get_citations(base_meta)[0]
    assert "author" not in citation
    assert "publisher" not in citation
    assert "identifier" not in citation


@pytest.mark.parametrize(
    "entered_doi,expected",
    [
        ("https://doi.org/10.1/kept", "https://doi.org/10.1/kept"),
        ("doi:10.1/kept", "https://doi.org/10.1/kept"),
        ("http://dx.doi.org/10.1/kept", "https://doi.org/10.1/kept"),
        ("not a doi", None),
    ],
)
def test_get_citations_normalizes_related_doi(entered_doi, expected):
    """A DOI stored as a URL doesn't become https://doi.org/https://doi.org/..."""
    base_meta = {
        "relatedPublications": [
            {"publicationType": "context", "publicationTitle": "Kept", "publicationDoi": entered_doi}
        ]
    }
    assert get_citations(base_meta)[0].get("identifier") == expected


# --- format_citation_author / format_citation_date ---


def test_format_citation_author_last_first():
    assert format_citation_author({"first_name": "Ada", "last_name": "Lovelace"}) == "Lovelace, Ada"


@pytest.mark.parametrize(
    "author,expected",
    [
        ({"last_name": "Lovelace"}, "Lovelace"),
        ({"first_name": "Ada"}, "Ada"),
        ({}, ""),
    ],
)
def test_format_citation_author_fallback(author, expected):
    assert format_citation_author(author) == expected


@pytest.mark.parametrize(
    "date_value,expected",
    [
        (None, None),
        ("", None),
        ("2024-05-01", "2024/05/01"),
        ("2024-05-01T12:00:00Z", "2024/05/01"),
        ("2024-05", "2024/05"),
        ("2024", "2024"),
        ("not-a-date", "not-a-date"),
    ],
)
def test_format_citation_date(date_value, expected):
    assert format_citation_date(date_value) == expected


# --- get_citation_pdf_url ---


def test_get_citation_pdf_url_finds_only_pdf(rf):
    request = make_request(rf)
    base_meta = {
        "fileObjs": [
            {"type": "file", "name": "readme.txt", "path": "/readme.txt"},
            {"type": "file", "name": "paper.pdf", "path": "/entity/paper.pdf"},
        ]
    }
    url = get_citation_pdf_url(base_meta["fileObjs"], "test.project-1", request)
    assert url == get_publication_file_url("test.project-1", "entity/paper.pdf", request)


def test_get_citation_pdf_url_none_when_several_pdfs(rf):
    """With more than one PDF there's no way to tell which is the article, so none is claimed."""
    request = make_request(rf)
    base_meta = {
        "fileObjs": [
            {"type": "file", "name": "paper.pdf", "path": "/paper.pdf"},
            {"type": "file", "name": "supplement.pdf", "path": "/supplement.pdf"},
        ]
    }
    assert get_citation_pdf_url(base_meta["fileObjs"], "test.project-1", request) is None


def test_get_citation_pdf_url_ignores_incomplete_entries_when_counting(rf):
    """A PDF entry missing its name or path isn't a usable file, so it doesn't make the real one ambiguous."""
    request = make_request(rf)
    base_meta = {
        "fileObjs": [
            {"type": "file", "name": "", "path": "/broken.pdf"},
            {"type": "dir", "name": "folder.pdf", "path": "/folder.pdf"},
            {"type": "file", "name": "paper.pdf", "path": "/paper.pdf"},
        ]
    }
    url = get_citation_pdf_url(base_meta["fileObjs"], "test.project-1", request)
    assert url == get_publication_file_url("test.project-1", "paper.pdf", request)


def test_get_citation_pdf_url_none_when_no_pdf(rf):
    request = make_request(rf)
    base_meta = {"fileObjs": [{"type": "file", "name": "readme.txt", "path": "/readme.txt"}]}
    assert get_citation_pdf_url(base_meta["fileObjs"], "test.project-1", request) is None


def test_get_citation_pdf_url_skips_incomplete_entries(rf):
    request = make_request(rf)
    base_meta = {"fileObjs": [{"type": "file", "name": "", "path": "/x.pdf"}, {"type": "dir", "name": "x.pdf"}]}
    assert get_citation_pdf_url(base_meta["fileObjs"], "test.project-1", request) is None


# --- dumps_json_ld ---


def test_dumps_json_ld_escapes_html_sensitive_chars():
    payload = {"name": "<script>&alert('x')</script>"}
    body = dumps_json_ld(payload)
    assert "<" not in body
    assert ">" not in body
    assert "&" not in body
    assert "\\u003c" in body
    assert "\\u003e" in body
    assert "\\u0026" in body
    # Still valid JSON that round-trips.
    assert json.loads(body.encode().decode("unicode_escape")) == payload


# --- PublicationFileDownloadView ---


TAPIS_CONTENT_URL = "https://example.tapis.io/v3/files/content"


def entity_tree(*file_objs):
    """A node_link_data tree (as publish_project stores it): the root plus one entity carrying `file_objs`."""
    return {
        "directed": True,
        "multigraph": False,
        "graph": {},
        "nodes": [
            {"id": "NODE_ROOT", "name": "drp.project", "value": {"title": "Test Dataset"}},
            {"id": "entity-1", "name": "drp.project.sample", "value": {"title": "Sample", "fileObjs": list(file_objs)}},
        ],
        "edges": [{"source": "NODE_ROOT", "target": "entity-1"}],
    }


@pytest.fixture
def v1_publication(db):
    """v1 publication declaring every path the file-route tests request: data.csv on the root, the rest on an
    entity, plus an `a` directory."""
    return Publication.objects.create(
        project_id="test.project-1",
        value=valid_base_meta(),
        tree=entity_tree(
            {"type": "file", "name": "paper.pdf", "path": "/files/paper.pdf"},
            {"type": "file", "name": "data file.bin", "path": "/sub dir/data file.bin"},
            {"type": "file", "name": "missing.csv", "path": "/missing.csv"},
            {"type": "file", "name": "a.csv", "path": "/a.csv"},
            {"type": "dir", "name": "a", "path": "/a"},
        ),
        version=1,
    )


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


WEB_BASE_URL = "https://web.example.org/published"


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

ARCHIVE_URL = "http://testserver/published-datasets/test.project.published.test.project-1/archive.zip"
ARCHIVE_SHA256 = "e" * 64


@pytest.fixture
def archived_publication(publication, settings):
    """`publication` (v3) with its ZIP's checksum stored and a web mirror configured."""
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = WEB_BASE_URL
    publication.archive_sha256 = ARCHIVE_SHA256
    publication.archive_size = 3_000_000_000
    publication.value = valid_base_meta(
        fileObjs=[
            *valid_base_meta()["fileObjs"],
            {"type": "dir", "name": "raw", "path": "/sample1/raw"},
        ]
    )
    publication.save()
    return publication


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


def test_get_archive_file_object(rf, archived_publication):
    assert _get_archive_file_object(archived_publication, make_request(rf)) == {
        "@type": ["cr:FileObject", "DataDownload"],
        "@id": ARCHIVE_URL,
        "name": "test.project-1v3_archive.zip",
        "contentUrl": ARCHIVE_URL,
        "encodingFormat": "application/zip",
        "contentSize": "3.0 GB",
        "sha256": ARCHIVE_SHA256,
    }


def test_get_archive_file_object_without_size_omits_content_size(rf, archived_publication):
    archived_publication.archive_size = None

    assert "contentSize" not in _get_archive_file_object(archived_publication, make_request(rf))


@pytest.mark.parametrize("missing", ["checksum", "web_mirror"])
def test_get_archive_file_object_none_without_checksum_or_web_mirror(rf, settings, archived_publication, missing):
    if missing == "checksum":
        archived_publication.archive_sha256 = ""
    else:
        settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = None

    assert _get_archive_file_object(archived_publication, make_request(rf)) is None


def test_schema_org_json_lists_archive_and_points_file_sets_into_it(rf, settings, archived_publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"

    schema = get_schema_org_json(
        archived_publication, archived_publication.project_id, make_request(rf), file_sets=True
    )

    file_set = next(entry for entry in schema["distribution"] if _has_type(entry, "cr:FileSet"))
    assert file_set["@type"] == "cr:FileSet"
    assert "contentUrl" not in file_set
    assert file_set["containedIn"] == {"@id": ARCHIVE_URL}
    assert file_set["includes"] == "test.project-1v3/sample1/raw/**"
    assert file_set["@id"] == f"{FILES_URL}sample1/raw/"
    assert schema["distribution"][-1]["@id"] == ARCHIVE_URL
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"


def test_schema_org_json_for_landing_page_lists_archive_without_file_sets(rf, settings, archived_publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"

    schema = get_schema_org_json(archived_publication, archived_publication.project_id, make_request(rf))

    assert not any(_has_type(entry, "cr:FileSet") for entry in schema["distribution"])
    assert schema["distribution"][-1]["@id"] == ARCHIVE_URL
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"


@pytest.mark.parametrize("missing", ["checksum", "web_mirror"])
def test_schema_org_json_without_archive_omits_directories(rf, settings, archived_publication, missing):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    if missing == "checksum":
        archived_publication.archive_sha256 = ""
    else:
        settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = None

    schema = get_schema_org_json(archived_publication, archived_publication.project_id, make_request(rf))

    assert [entry["@id"] for entry in schema["distribution"]] == [f"{FILES_URL}data.csv"]


def test_schema_org_json_fileless_publication_lists_no_archive(rf, settings, archived_publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    archived_publication.value = valid_base_meta(fileObjs=[])

    schema = get_schema_org_json(archived_publication, archived_publication.project_id, make_request(rf))

    assert "distribution" not in schema


def _many_files(count, columns=None):
    return [
        {
            "type": "file",
            "name": f"f{i}.csv",
            "path": f"/f{i}.csv",
            "sha256": "a" * 64,
            **({"columns": columns} if columns else {}),
        }
        for i in range(count)
    ]


def test_landing_page_caps_file_objects_but_keeps_archive_and_conforms_to(rf, settings, archived_publication):
    """The page lists the first files plus the ZIP covering the rest, so it still conforms."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    archived_publication.value = valid_base_meta(fileObjs=_many_files(5))
    request = make_request(rf)

    with patch("portal.apps.public_data.schema_org.LANDING_PAGE_MAX_FILE_OBJECTS", 2):
        citation_meta, capped, _ = get_citation_context(archived_publication, request)
    full = get_schema_org_json(archived_publication, archived_publication.project_id, request)

    assert [entry["@id"] for entry in capped["distribution"]] == [
        f"{FILES_URL}f0.csv",
        f"{FILES_URL}f1.csv",
        ARCHIVE_URL,
    ]
    assert len(full["distribution"]) == 6
    assert capped["conformsTo"] == full["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    assert citation_meta["croissant_url"] == get_croissant_url(archived_publication.project_id, request)


def test_schema_org_json_cap_drops_record_sets_for_cut_files(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(fileObjs=_many_files(3, columns=[{"name": "x"}]))

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert _cap_file_objects(schema, None, 1)
    assert [entry["@id"] for entry in schema["distribution"]] == [f"{FILES_URL}f0.csv"]
    assert [record_set["@id"] for record_set in schema["recordSet"]] == [f"{FILES_URL}f0.csv#records"]


def test_schema_org_json_cap_leaves_short_lists_alone(rf, settings, archived_publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)

    capped = get_schema_org_json(archived_publication, archived_publication.project_id, request)
    archive = _get_archive_file_object(archived_publication, request)

    assert not _cap_file_objects(capped, archive, 1)
    assert capped == get_schema_org_json(archived_publication, archived_publication.project_id, request)


def test_get_citation_context_capped_without_archive_drops_conforms_to_but_links_croissant(rf, settings, publication):
    """Without a ZIP, only croissant.json claims conformance, and the page still links it."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(fileObjs=_many_files(3))
    request = make_request(rf)

    with patch("portal.apps.public_data.schema_org.LANDING_PAGE_MAX_FILE_OBJECTS", 2):
        citation_meta, schema, _ = get_citation_context(publication, request)

    assert len(schema["distribution"]) == 2
    assert "conformsTo" not in schema
    assert get_schema_org_json(publication, publication.project_id, request)["conformsTo"] == (
        "http://mlcommons.org/croissant/1.1"
    )
    assert citation_meta["croissant_url"] == get_croissant_url(publication.project_id, request)


def test_get_citation_context_capped_non_conformant_dataset_has_no_croissant_link(rf, settings, publication):
    """A non-conforming dataset (an unhashed file) neither claims it nor links croissant.json, capped or not."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(fileObjs=[*_many_files(2), {"type": "file", "name": "x.csv", "path": "/x.csv"}])

    with patch("portal.apps.public_data.schema_org.LANDING_PAGE_MAX_FILE_OBJECTS", 1):
        citation_meta, schema, _ = get_citation_context(publication, make_request(rf))

    assert len(schema["distribution"]) == 1
    assert "conformsTo" not in schema
    assert "croissant_url" not in citation_meta


def test_capped_landing_page_without_archive_links_a_conformant_croissant_json(client, settings, publication):
    """End to end: the page makes no Croissant claim but links croissant.json, which lists every file and does."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(fileObjs=_many_files(3))
    publication.save()
    croissant_path = reverse("publications:croissant", kwargs={"project_id": publication.project_id})

    with patch("portal.apps.public_data.schema_org.LANDING_PAGE_MAX_FILE_OBJECTS", 2):
        body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()
        croissant = client.get(croissant_path)

    json_ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', body, re.S).group(1))
    assert len(json_ld["distribution"]) == 2
    assert "conformsTo" not in json_ld
    assert re.search(
        rf'<link rel="alternate" type="application/ld\+json" href="[^"]*{re.escape(croissant_path)}">', body
    )
    assert croissant.status_code == 200
    assert croissant.json()["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    assert len(croissant.json()["distribution"]) == 3


@pytest.mark.parametrize(
    "entry,expected",
    [
        ({"@type": "cr:FileObject"}, True),
        ({"@type": ["cr:FileObject", "DataDownload"]}, True),
        ({"@type": ["cr:FileSet", "DataDownload"]}, False),
        ({"@type": "cr:FileSet"}, False),
        ({}, False),
    ],
)
def test_has_type(entry, expected):
    assert _has_type(entry, "cr:FileObject") is expected


@pytest.mark.parametrize("file_sets", [True, False], ids=["croissant_document", "landing_page"])
def test_schema_org_json_with_archive_passes_mlcroissant_validation(
    rf, settings, archived_publication, tmp_path, file_sets
):
    """Both documents validate cleanly; the ZIP is dual-typed with its sha256, and FileSets keep `containedIn`
    (dropped unless mapped in the @context)."""
    mlc = pytest.importorskip("mlcroissant")
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"

    schema = get_schema_org_json(
        archived_publication, archived_publication.project_id, make_request(rf), file_sets=file_sets
    )
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    jsonld_path = tmp_path / "croissant.json"
    jsonld_path.write_text(json.dumps(schema))

    metadata = mlc.Dataset(jsonld=jsonld_path).metadata
    assert not metadata.ctx.issues.errors
    assert not metadata.ctx.issues.warnings
    archive_id = next(entry["@id"] for entry in schema["distribution"] if entry["encodingFormat"] == "application/zip")
    assert any(isinstance(entry, mlc.FileObject) and entry.id == archive_id for entry in metadata.distribution)
    loaded_file_sets = [entry for entry in metadata.distribution if isinstance(entry, mlc.FileSet)]
    assert bool(loaded_file_sets) is file_sets
    assert all(file_set.contained_in == [archive_id] for file_set in loaded_file_sets)


@pytest.mark.parametrize("file_sets", [True, False], ids=["croissant_document", "landing_page"])
def test_schema_org_json_lists_croissant_type_first(rf, settings, archived_publication, file_sets):
    """Dual-typed entries must lead with their Croissant type; mlcroissant reads only the first."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    archived_publication.value = valid_base_meta(
        fileObjs=[
            {"type": "dir", "name": "raw", "path": "/sample1/raw"},
            {"type": "file", "name": "data.csv", "path": "/data.csv", "sha256": "a" * 64},
        ]
    )
    archived_publication.save()

    schema = get_schema_org_json(
        archived_publication, archived_publication.project_id, make_request(rf), file_sets=file_sets
    )

    assert len(schema["distribution"]) == (3 if file_sets else 2)
    for entry in schema["distribution"]:
        types = entry["@type"] if isinstance(entry["@type"], list) else [entry["@type"]]
        assert types[0] in ("cr:FileObject", "cr:FileSet"), entry["@id"]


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


# The static croissant.json on the web mirror, under v3's workspace.
STATIC_CROISSANT_URL = "https://web.example.org/published/archive/test.project-1v3/croissant.json"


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


# --- get_schema_org_json ---


def test_get_schema_org_json_success(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    schema = get_schema_org_json(publication, publication.project_id, request)

    assert schema["@type"] == "Dataset"
    assert schema["name"] == "Test Dataset"
    assert schema["description"] == TEST_DESCRIPTION
    assert schema["license"] == LICENSE_URLS["ODC-BY 1.0"]
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    assert schema["isAccessibleForFree"] is True
    assert schema["identifier"] == "https://doi.org/10.1234/test-doi"
    assert schema["sameAs"] == "https://doi.org/10.1234/test-doi"
    assert len(schema["creator"]) == 1
    assert schema["creator"][0]["name"] == "Ada Lovelace"
    # Publication-level institution, as in DataCite.
    assert schema["creator"][0]["affiliation"] == {"@type": "Organization", "name": "Test University"}
    assert schema["creator"][0]["sameAs"] == "https://orcid.org/0000-0002-1825-0097"
    assert schema["publisher"] == {"@type": "Organization", "name": "Test Publisher", "url": "http://testserver/"}
    assert schema["includedInDataCatalog"] == {
        "@type": "DataCatalog",
        "name": "Test Publisher",
        "url": "http://testserver/published-datasets/",
    }
    assert schema["version"] == "3"
    assert schema["inLanguage"] == "en"
    assert schema["dateModified"] == publication.last_updated.isoformat()
    assert len(schema["distribution"]) == 1
    assert len(schema["recordSet"]) == 1
    assert len(schema["citation"]) == 1


@pytest.mark.parametrize("publisher", [None, "", "  "])
def test_get_schema_org_json_omits_publisher_name_when_unset(rf, settings, publication, publisher):
    settings.PORTAL_PUBLICATION_PUBLISHER = publisher
    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["publisher"] == {"@type": "Organization", "url": "http://testserver/"}
    assert schema["includedInDataCatalog"] == {
        "@type": "DataCatalog",
        "url": "http://testserver/published-datasets/",
    }


def test_get_schema_org_json_trims_publisher_name(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "  Test Publisher "
    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["publisher"]["name"] == "Test Publisher"
    assert schema["includedInDataCatalog"]["name"] == "Test Publisher"


@pytest.mark.parametrize("stored_doi", ["10.1234/test-doi", "doi:10.1234/test-doi", "https://doi.org/10.1234/test-doi"])
def test_get_schema_org_json_normalizes_doi(rf, publication, stored_doi):
    """A "doi:"-labelled or URL DOI isn't doubled in `identifier`, `sameAs` or `citeAs`."""
    publication.value = valid_base_meta(doi=stored_doi)
    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["identifier"] == "https://doi.org/10.1234/test-doi"
    assert schema["sameAs"] == "https://doi.org/10.1234/test-doi"
    assert "doi = {10.1234/test-doi}" in schema["citeAs"]
    assert "url = {https://doi.org/10.1234/test-doi}" in schema["citeAs"]


def test_get_schema_org_json_falls_back_to_landing_page_for_unparseable_doi(rf, publication):
    publication.value = valid_base_meta(doi="not-a-doi")
    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["identifier"] == schema["url"]
    assert "sameAs" not in schema
    assert "doi = " not in schema["citeAs"]
    assert f"url = {{{schema['url']}}}" in schema["citeAs"]


def test_get_schema_org_json_uses_full_croissant_1_1_context(rf, publication):
    context = get_schema_org_json(publication, publication.project_id, make_request(rf))["@context"]

    # Every key in the spec's Appendix 1 @context, plus mlcroissant's path/repeated/replace/samplingRate.
    assert set(context) == {
        "@language", "@vocab", "sc", "cr", "rai", "dct", "annotation", "arrayShape", "citeAs",
        "column", "conformsTo", "containedIn", "data", "dataType", "equivalentProperty", "examples",
        "excludes", "extract", "field", "fileProperty", "fileObject", "fileSet", "format", "includes",
        "isArray", "isLiveDataset", "jsonPath", "key", "md5", "parentField", "path", "recordSet",
        "references", "regex", "readLines", "repeated", "replace", "samplingRate", "sdVersion",
        "separator", "source", "subField", "transform", "unArchive", "value",
    }  # fmt: skip
    assert context["cr"] == "http://mlcommons.org/croissant/"
    assert context["conformsTo"] == "dct:conformsTo"
    assert context["containedIn"] == "cr:containedIn"
    assert context["dataType"] == {"@id": "cr:dataType", "@type": "@vocab"}
    for term in ("path", "repeated", "replace", "samplingRate"):
        assert context[term] == f"cr:{term}"
    # https, not the spec's http: mlcroissant requires https://schema.org/Dataset.
    assert context["@vocab"] == context["sc"] == "https://schema.org/"


def test_get_schema_org_json_context_is_not_shared_between_documents(rf, publication):
    request = make_request(rf)
    first = get_schema_org_json(publication, publication.project_id, request)
    first["@context"]["dataType"]["@type"] = "mutated"
    first["@context"]["cr"] = "mutated"

    second = get_schema_org_json(publication, publication.project_id, request)

    assert second["@context"]["dataType"] == {"@id": "cr:dataType", "@type": "@vocab"}
    assert second["@context"]["cr"] == "http://mlcommons.org/croissant/"


def test_get_schema_org_json_no_files_omits_conforms_to_and_distribution(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    publication.value = valid_base_meta(fileObjs=[{"type": "folder", "name": "dir", "path": "/dir"}])
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)
    assert "conformsTo" not in schema
    assert "distribution" not in schema


@pytest.mark.parametrize(
    "file_sets,expected_types",
    [
        (True, ["cr:FileSet", ["cr:FileObject", "DataDownload"]]),
        (False, [["cr:FileObject", "DataDownload"]]),
    ],
    ids=["croissant_document", "landing_page"],
)
def test_get_schema_org_json_directory_only_publication_conforms_with_archive(
    rf, settings, archived_publication, file_sets, expected_types
):
    """A directory-only publication with a ZIP gets a `distribution` and conforms: FileSets need no checksum."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    archived_publication.value = valid_base_meta(fileObjs=[{"type": "dir", "name": "scans", "path": "/scans"}])
    archived_publication.save()

    schema = get_schema_org_json(
        archived_publication, archived_publication.project_id, make_request(rf), file_sets=file_sets
    )
    assert [entry["@type"] for entry in schema["distribution"]] == expected_types
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"


@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_directory_only_publication_without_archive_lists_nothing(
    mock_logger, rf, settings, publication
):
    """Without a ZIP, a directory-only publication is treated like a fileless one: no claim, no warning."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(fileObjs=[{"type": "dir", "name": "scans", "path": "/scans"}])
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))
    assert "distribution" not in schema
    assert "conformsTo" not in schema
    mock_logger.warning.assert_not_called()


def test_get_schema_org_json_unhashed_file_beside_directory_drops_conforms_to(rf, settings, archived_publication):
    """A FileSet doesn't excuse an unhashed cr:FileObject next to it."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    archived_publication.value = valid_base_meta(
        fileObjs=[
            {"type": "dir", "name": "scans", "path": "/scans"},
            {"type": "file", "name": "data.csv", "path": "/data.csv"},
        ]
    )
    archived_publication.save()

    schema = get_schema_org_json(
        archived_publication, archived_publication.project_id, make_request(rf), file_sets=True
    )
    assert len(schema["distribution"]) == 3
    assert "conformsTo" not in schema


def test_schema_org_json_distribution_entries_are_all_data_downloads(rf, settings, archived_publication):
    """Every landing-page entry is a DataDownload with a `contentUrl`, as Google requires; FileSets are omitted."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"

    schema = get_schema_org_json(archived_publication, archived_publication.project_id, make_request(rf))

    assert {entry["@type"][0] for entry in schema["distribution"]} == {"cr:FileObject"}
    for entry in schema["distribution"]:
        assert _has_type(entry, "DataDownload"), entry["@id"]
        assert entry["contentUrl"].startswith("http"), entry["@id"]


def test_get_schema_org_json_missing_non_croissant_field_raises(rf, publication):
    request = make_request(rf)
    publication.value = valid_base_meta(title=None)
    publication.save()

    with pytest.raises(SchemaOrgValidationError, match="incomplete"):
        get_schema_org_json(publication, publication.project_id, request)


@pytest.mark.parametrize("field", ["description", "title"])
def test_get_schema_org_json_missing_required_dataset_field_names_it(rf, publication, field):
    request = make_request(rf)
    publication.value = valid_base_meta(**{field: ""})
    publication.save()

    with pytest.raises(SchemaOrgValidationError, match="name" if field == "title" else "description"):
        get_schema_org_json(publication, publication.project_id, request)


@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_files_without_usable_distribution_drops_conforms_to(mock_logger, rf, publication):
    """Files exist but none has a usable name, so `distribution` is empty: logged, and the Dataset is emitted
    without the Croissant claim. (Path-less file objects are dropped outright and don't count as files.)"""
    request = make_request(rf)
    publication.value = valid_base_meta(fileObjs=[{"type": "file", "name": "", "path": "/unnamed.csv"}])
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)

    assert schema["@type"] == "Dataset"
    assert schema["name"] == "Test Dataset"
    assert "conformsTo" not in schema
    assert "distribution" not in schema
    mock_logger.warning.assert_called_once()
    assert "distribution" in mock_logger.warning.call_args.args[0]


@pytest.mark.parametrize(
    "overrides,missing_field",
    [
        ({"license": None}, "license"),
        ({"authors": []}, "creator"),
        ({"publicationDate": None}, "datePublished"),
    ],
)
@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_missing_croissant_field_still_emits_plain_dataset(
    mock_logger, rf, publication, overrides, missing_field
):
    request = make_request(rf)
    publication.value = valid_base_meta(**overrides)
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)

    assert schema["@type"] == "Dataset"
    assert schema["name"] == "Test Dataset"
    assert schema["description"] == TEST_DESCRIPTION
    assert missing_field not in schema
    assert "conformsTo" not in schema
    # Everything not tied to the missing field is still emitted.
    assert len(schema["distribution"]) == 1
    mock_logger.warning.assert_called_once()
    assert missing_field in mock_logger.warning.call_args.args[0]


def test_get_schema_org_json_fileless_publication_missing_croissant_fields_logs_nothing(rf, publication):
    request = make_request(rf)
    publication.value = valid_base_meta(fileObjs=[], license=None, authors=[])
    publication.save()

    with patch("portal.apps.public_data.schema_org.logger") as mock_logger:
        schema = get_schema_org_json(publication, publication.project_id, request)

    assert "conformsTo" not in schema
    mock_logger.warning.assert_not_called()


@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_unmapped_license_logs_and_omits_license(mock_logger, rf, publication):
    request = make_request(rf)
    publication.value = valid_base_meta(license="unmapped-license")
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)

    assert "license" not in schema
    assert "conformsTo" not in schema
    assert schema["name"] == "Test Dataset"
    mock_logger.error.assert_called_once()
    assert "unmapped-license" in mock_logger.error.call_args.args[0]


@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_unhashed_file_omits_conforms_to(mock_logger, rf, settings, publication):
    """One unhashed file withholds conformsTo; the rest of the Dataset, including that file, is still emitted.
    Not logged (see get_schema_org_json)."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.tree = entity_tree({"type": "file", "name": "scan.tif", "path": "/sample1/scan.tif"})
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert "conformsTo" not in schema
    assert schema["@type"] == "Dataset"
    assert [file_object["@id"] for file_object in schema["distribution"]] == [
        f"{FILES_URL}data.csv",
        f"{FILES_URL}sample1/scan.tif",
    ]
    assert schema["distribution"][0]["sha256"] == "abc123"
    assert "sha256" not in schema["distribution"][1]
    # Unrelated Croissant fields are untouched.
    assert schema["license"] == LICENSE_URLS["ODC-BY 1.0"]
    assert len(schema["recordSet"]) == 1
    mock_logger.warning.assert_not_called()


def test_get_schema_org_json_every_file_hashed_keeps_conforms_to(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.tree = entity_tree({"type": "file", "name": "scan.tif", "path": "/sample1/scan.tif", "sha256": "aa11"})
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    assert [file_object["sha256"] for file_object in schema["distribution"]] == ["abc123", "aa11"]


def test_publication_with_unhashed_files_is_indexable_and_in_sitemap(client, settings):
    """Withholding conformsTo leaves the page indexable, with JSON-LD, and in the sitemap."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    unhashed_file = {"type": "file", "name": "data.csv", "path": "/data.csv", "length": 2048}
    pub = Publication.objects.create(
        project_id="test.project-2",
        value=valid_base_meta(fileObjs=[unhashed_file]),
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
    assert len(schema["distribution"]) == 1
    assert "test.project-2" in client.get(reverse("sitemap")).content.decode()


def test_get_schema_org_json_creator_without_institution_or_orcid(rf, publication):
    request = make_request(rf)
    publication.value = valid_base_meta(
        institution="",
        authors=[{"first_name": "No", "last_name": "Orcid"}],
    )
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)
    creator = schema["creator"][0]
    assert creator == {"@type": "Person", "name": "No Orcid", "givenName": "No", "familyName": "Orcid"}
    assert "affiliation" not in creator
    assert "sameAs" not in creator


@pytest.mark.parametrize(
    "author,expected",
    [
        ({"first_name": " Ada ", "last_name": ""}, {"@type": "Person", "name": "Ada", "givenName": "Ada"}),
        (
            {"first_name": None, "last_name": "Lovelace"},
            {"@type": "Person", "name": "Lovelace", "familyName": "Lovelace"},
        ),
    ],
)
def test_get_schema_org_json_creator_omits_empty_name_parts(rf, publication, author, expected):
    publication.value = valid_base_meta(institution="", authors=[author])
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))
    assert schema["creator"] == [expected]


def test_get_schema_org_json_dataset_id_is_landing_page_url(rf, publication):
    """The Dataset @id is the landing page URL, DOI or not."""
    request = make_request(rf)
    schema = get_schema_org_json(publication, publication.project_id, request)
    assert schema["@id"] == schema["url"] == get_landing_page_url(publication.project_id, publication.version, request)


def test_get_schema_org_json_affiliation_is_the_publication_institution(rf, publication):
    """Every author gets the publication-level institution; their own is ignored."""
    request = make_request(rf)
    publication.value = valid_base_meta(
        institution="  Hosting University  ",
        authors=[
            {**full_author(), "institution": "Analytical Engine Society"},
            {"first_name": "Grace", "last_name": "Hopper"},
        ],
    )
    publication.save()

    creators = get_schema_org_json(publication, publication.project_id, request)["creator"]

    assert [creator["affiliation"] for creator in creators] == [
        {"@type": "Organization", "name": "Hosting University"}
    ] * 2


@pytest.mark.parametrize("institution", [None, "", "   "])
def test_get_schema_org_json_omits_affiliation_without_publication_institution(rf, publication, institution):
    publication.value = valid_base_meta(
        institution=institution,
        authors=[{**full_author(), "institution": "Analytical Engine Society"}],
    )
    publication.save()

    creator = get_schema_org_json(publication, publication.project_id, make_request(rf))["creator"][0]
    assert "affiliation" not in creator


@pytest.mark.parametrize(
    "nameless_author",
    [{}, {"first_name": "", "last_name": ""}, {"first_name": None, "last_name": None}, {"first_name": "  "}],
)
@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_leaves_out_author_with_no_name(mock_logger, rf, publication, nameless_author):
    """A nameless author is left out and logged (an empty Person name is invalid)."""
    request = make_request(rf)
    publication.value = valid_base_meta(authors=[nameless_author, {"first_name": "Ada", "last_name": "Lovelace"}])
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)

    assert [creator["name"] for creator in schema["creator"]] == ["Ada Lovelace"]
    assert any("has an author with no name" in call.args[0] for call in mock_logger.warning.call_args_list)


@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_only_nameless_authors_drops_creator(mock_logger, rf, publication):
    """No named authors means no `creator`, so no `conformsTo`."""
    request = make_request(rf)
    publication.value = valid_base_meta(authors=[{"first_name": "", "last_name": ""}])
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)

    assert "creator" not in schema
    assert "conformsTo" not in schema


def test_get_schema_org_json_drops_empty_optional_fields(rf, publication):
    request = make_request(rf)
    publication.value = valid_base_meta(keywords="", relatedPublications=[])
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)
    assert "keywords" not in schema
    assert "citation" not in schema


@pytest.mark.parametrize("length", [49, 5001])
@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_warns_on_description_outside_google_length_range(mock_logger, rf, publication, length):
    """Outside Google's 50-5000 characters, the Dataset is still emitted, with a warning."""
    request = make_request(rf)
    publication.value = valid_base_meta(description="x" * length)
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, request)

    assert schema["description"] == "x" * length
    assert any(f"{length}-character description" in call.args[0] for call in mock_logger.warning.call_args_list)


@pytest.mark.parametrize("length", [50, 5000])
@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_no_warning_for_description_within_google_length_range(
    mock_logger, rf, publication, length
):
    request = make_request(rf)
    publication.value = valid_base_meta(description="x" * length)
    publication.save()

    get_schema_org_json(publication, publication.project_id, request)

    assert not any("character description" in call.args[0] for call in mock_logger.warning.call_args_list)


# --- get_citation_context ---


def test_get_citation_context(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    citation_meta, schema_org_json, pub_title = get_citation_context(publication, request)

    assert pub_title == "Test Dataset"
    assert citation_meta["keywords"] == "alpha, beta"
    entity = citation_meta["entities"][0]
    assert entity["title"] == "Test Dataset"
    assert entity["doi"] == "10.1234/test-doi"
    assert entity["identifier"] == schema_org_json["identifier"]
    assert entity["license"] == schema_org_json["license"]
    assert entity["dc_creators"] == ["Ada Lovelace"]
    assert entity["citation_authors"] == [{"name": "Lovelace, Ada", "institution": "Test University"}]
    assert entity["citation_date"] == "2024/05/01"
    assert entity["abstract_url"] == schema_org_json["url"]
    assert citation_meta["cover_image_url"] is None  # PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME unset


def test_get_citation_context_normalizes_doi(rf, publication):
    publication.value = valid_base_meta(doi="https://doi.org/10.1234/test-doi")
    citation_meta, _, _ = get_citation_context(publication, make_request(rf))

    entity = citation_meta["entities"][0]
    assert entity["doi"] == "10.1234/test-doi"
    assert entity["doi_url"] == "https://doi.org/10.1234/test-doi"
    assert entity["apa_citation"].endswith(" https://doi.org/10.1234/test-doi")


def test_get_citation_context_collects_file_objects_once(rf, publication):
    """The JSON-LD distribution and citation_pdf_url share one walk of the publication's files."""
    publication.value = valid_base_meta(
        fileObjs=[{"type": "file", "name": "paper.pdf", "path": "/paper.pdf", "sha256": "abc123"}]
    )
    publication.save()

    with patch(
        "portal.apps.public_data.schema_org.get_unique_publication_file_objs", wraps=get_unique_publication_file_objs
    ) as mock_file_objs:
        citation_meta, schema, _ = get_citation_context(publication, make_request(rf))

    mock_file_objs.assert_called_once_with(publication)
    assert schema["distribution"][0]["name"] == "paper.pdf"
    assert citation_meta["entities"][0]["pdf_url"] == schema["distribution"][0]["contentUrl"]


@pytest.mark.parametrize(
    "author,expected",
    [
        ({"first_name": None, "last_name": "Lovelace"}, ["Lovelace"]),
        ({"first_name": "Ada", "last_name": None}, ["Ada"]),
        ({"first_name": None, "last_name": None}, []),
    ],
)
def test_get_citation_context_dc_creators_treat_null_name_parts_as_missing(rf, publication, author, expected):
    """A name part stored as null is left out, never rendered as the string "None"."""
    request = make_request(rf)
    publication.value = valid_base_meta(authors=[author])
    publication.save()

    citation_meta, _, _ = get_citation_context(publication, request)

    assert citation_meta["entities"][0]["dc_creators"] == expected


def test_get_citation_context_keywords_list_is_joined(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    publication.value = valid_base_meta(keywords=["alpha", "beta", "gamma"])
    publication.save()

    citation_meta, _, _ = get_citation_context(publication, request)
    assert citation_meta["keywords"] == "alpha, beta, gamma"


@pytest.mark.parametrize("keywords", [["one", " two", "three ", "  "], " one,two ,  three, "])
def test_get_citation_context_trims_keywords_in_json_ld_and_meta_tag(rf, settings, publication, keywords):
    """Keywords are trimmed and blanks dropped, as for DataCite, whether stored as a list or a string."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    request = make_request(rf)
    publication.value = valid_base_meta(keywords=keywords)
    publication.save()

    citation_meta, schema_org_json, _ = get_citation_context(publication, request)
    assert schema_org_json["keywords"] == ["one", "two", "three"]
    assert citation_meta["keywords"] == "one, two, three"


def test_index_view_renders_trimmed_keywords_meta_tag(client, publication):
    publication.value = valid_base_meta(keywords=["one", " two"])
    publication.save()

    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert "<meta name=\"keywords\" content='one, two'>" in body
    assert '"keywords": ["one", "two"]' in body


def test_get_citation_context_cover_image_url_when_configured(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    request = make_request(rf)

    citation_meta, schema_org_json, _ = get_citation_context(publication, request)
    cover_image_url = "http://testserver/published-datasets/test.project.published.test.project-1/cover-image"
    assert citation_meta["cover_image_url"] == cover_image_url
    assert schema_org_json["image"] == cover_image_url


def test_get_citation_context_no_image_without_cover_image(rf, settings, publication):
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    settings.PORTAL_PROJECTS_PUBLISHED_ROOT_SYSTEM_NAME = "root.system"
    publication.value = {**publication.value, "coverImage": None}
    request = make_request(rf)

    citation_meta, schema_org_json, _ = get_citation_context(publication, request)
    assert citation_meta["cover_image_url"] is None
    assert "image" not in schema_org_json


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


def _react_root(body):
    match = re.search(r'<div id="react-root">(.*?)</div>', body, re.S)
    assert match is not None
    return match.group(1)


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


ENTITY_ID = "0b6a2a8e-6f1d-4c7e-9a3b-2f5d8c1e4a90"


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


class _HeadParser(HTMLParser):
    """Collects <meta> tags, <title>, <h1> and each JSON-LD <script>. Like a browser, a <script> ends at the first
    "</script", so a breakout shows up as extra scripts."""

    def __init__(self):
        super().__init__()
        self.meta = {}
        self.json_ld = []
        self.text = {}
        self._capture = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and ("name" in attrs or "property" in attrs):
            self.meta[attrs.get("name") or attrs["property"]] = attrs.get("content")
        elif tag == "script" and attrs.get("type") == "application/ld+json":
            self.json_ld.append("")
            self._capture = "json_ld"
        elif tag in ("title", "h1"):
            self.text[tag] = ""
            self._capture = tag

    def handle_endtag(self, tag):
        self._capture = None

    def handle_data(self, data):
        if self._capture == "json_ld":
            self.json_ld[-1] += data
        elif self._capture:
            self.text[self._capture] += data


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


WORKBENCH_TEMPLATES = Path(__file__).resolve().parents[1] / "workbench/templates/portal/apps/workbench"
_TEMPLATE_BLOCKS = re.compile(r"{%\s*block\s+(\w+)\s*%}")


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


ROBOTS_META = re.compile(r'<meta name="robots" content="([^"]*)">')


def test_index_view_app_shell_has_no_robots_tag_unless_portal_opts_in(client, settings):
    """Only portals that set PORTAL_NOINDEX_APP_SHELL (DPMP) mark the app shell noindex."""
    settings.PORTAL_NOINDEX_APP_SHELL = False

    assert ROBOTS_META.search(client.get("/public-data/").content.decode()) is None


def test_index_view_landing_page_is_indexable_without_portal_opt_in(client, settings, publication):
    settings.PORTAL_NOINDEX_APP_SHELL = False
    body = client.get(get_landing_page_path(publication.project_id, publication.version)).content.decode()

    assert ROBOTS_META.findall(body) == ["index, follow, max-image-preview:large"]


SHARE_CARD_META = re.compile(r'<meta (?:property="og:|name="twitter:)')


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


SITEMAP_NS = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _create_publications(count):
    return [
        Publication.objects.create(project_id=f"test.project-{n}", value=valid_base_meta(), tree={}, is_published=True)
        for n in range(1, count + 1)
    ]


def _sitemap_locs(response):
    root = ElementTree.fromstring(response.content)
    child = "sm:url" if root.tag == f"{{{SITEMAP_NS['sm']}}}urlset" else "sm:sitemap"
    return [element.findtext("sm:loc", namespaces=SITEMAP_NS) for element in root.findall(child, SITEMAP_NS)]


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


# --- Croissant conformance (mlcroissant) ---


def test_get_schema_org_json_passes_mlcroissant_validation(rf, settings, publication, tmp_path):
    """The `conformsTo` document passes mlcroissant validation with no errors or warnings. Skipped only without the
    dev dependency group."""

    mlc = pytest.importorskip("mlcroissant")
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(
        fileObjs=[
            {
                "type": "file",
                "name": "data.csv",
                "path": "/data.csv",
                "length": 2048,
                "sha256": "a" * 64,
                "columns": [{"name": "porosity", "dataType": "sc:Float"}, {"name": "sample"}],
            },
            {"type": "file", "name": "scan.raw", "path": "/scans/scan.raw", "length": 123456789, "sha256": "b" * 64},
            {"type": "dir", "name": "raw", "path": "/raw"},
        ]
    )
    publication.tree = sample_tree(
        {"geographicalLocation": "Austin, TX", "dateOfCollection": "2019-06-01"},
        {"geographicalLocation": "Houston, TX", "dateOfCollection": "2020-03"},
    )
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))
    assert schema["conformsTo"] == "http://mlcommons.org/croissant/1.1"
    assert schema["spatialCoverage"]
    assert schema["temporalCoverage"]
    assert schema["recordSet"]
    # No ZIP here, so the directory is left out; the archived test above covers FileSets.
    assert not any(_has_type(entry, "cr:FileSet") for entry in schema["distribution"])

    jsonld_path = tmp_path / "croissant.json"
    jsonld_path.write_text(json.dumps(schema))
    # Raises mlcroissant.ValidationError on errors.
    issues = mlc.Dataset(jsonld=jsonld_path).metadata.ctx.issues
    assert not issues.errors
    assert not issues.warnings


# --- datePublished ---


@pytest.mark.parametrize(
    "stored,expected",
    [
        ("2024-05-01", "2024-05-01"),
        # publish_project stores a full timestamp with no timezone.
        ("2024-05-01T12:34:56.789", "2024-05-01"),
        ("2024-05-01T12:34:56+00:00", "2024-05-01"),
    ],
)
def test_get_schema_org_json_date_published_is_date_only(rf, settings, publication, stored, expected):
    """datePublished is the date alone, as for DataCite's Issued date."""
    settings.PORTAL_PUBLICATION_PUBLISHER = "Test Publisher"
    publication.value = valid_base_meta(publicationDate=stored)
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["datePublished"] == expected
    tree = nx.DiGraph()
    tree.add_node("NODE_ROOT", value={**publication.value, "projectId": "x"})
    datacite_json = get_datacite_json(tree, publication.project_id, publication.version)
    assert datacite_json["dates"] == [{"date": expected, "dateType": "Issued"}]


def test_get_schema_org_json_date_published_reads_snake_case_key(rf, publication):
    publication.value = valid_base_meta(publicationDate=None, publication_date="2023-01-02T00:00:00")
    publication.save()

    assert get_schema_org_json(publication, publication.project_id, make_request(rf))["datePublished"] == "2023-01-02"


@patch("portal.apps.public_data.schema_org.logger")
def test_get_schema_org_json_non_iso_date_published_is_passed_through_and_logged(mock_logger, rf, publication):
    """An unrecognized date is kept (dropping it would withhold conformsTo)."""
    publication.value = valid_base_meta(publicationDate="October 2014")
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["datePublished"] == "October 2014"
    assert "conformsTo" in schema
    assert "isn't an ISO date: 'October 2014'" in mock_logger.warning.call_args.args[0]


# --- Catalog page (/published-datasets/) ---

CATALOG_PATH = "/published-datasets/"


def _catalog_links(body):
    return re.findall(r'<li><a href="([^"]*)">([^<]*)</a></li>', _react_root(body))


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


# --- spatialCoverage / temporalCoverage ---


def sample_tree(*sample_values):
    """A `tree` with the root and one sample node per value, stored camelCase as publish_project does."""

    nodes = [{"id": "NODE_ROOT", "value": valid_base_meta()}]
    nodes += [
        {"id": f"sample-{index}", "value": {"name": f"Sample {index}", "dataType": "sample", **value}}
        for index, value in enumerate(sample_values)
    ]
    return {"nodes": nodes}


def test_get_schema_org_json_spatial_coverage_is_a_name_only_place_per_distinct_location(rf, publication):
    publication.tree = sample_tree(
        {"geographicalLocation": " Austin, TX ", "geographicOrigin": "Earth"},
        # No geographical_location, so the coarser geographic_origin.
        {"geographicOrigin": "Mars"},
        {"geographicalLocation": "Austin, TX"},
        {"geographicalLocation": "   "},
        {},
    )
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["spatialCoverage"] == [
        {"@type": "Place", "name": "Austin, TX"},
        {"@type": "Place", "name": "Mars"},
    ]


@pytest.mark.parametrize(
    "dates,expected",
    [
        (["2019-06-01"], "2019-06-01"),
        (["2019-06-01T10:30:00Z"], "2019-06-01T10:30:00Z"),
        (["2019"], "2019"),
        (["2019-06"], "2019-06"),
        (["2018/2019-06"], "2018/2019-06"),
        (["2019-06-01", "2018-02-03", "2019-01-01"], "2018-02-03/2019-06-01"),
        # A year runs from its first day to its last, so it spans any date within it.
        (["2019-06-01", "2019"], "2019"),
        (["2019-06-01", "2019-06-01/2020"], "2019-06-01/2020"),
        (["2019-06-01", "2019-06-01"], "2019-06-01"),
        # Only the ISO 8601 ones.
        (["June 2019", "2020-01-02", "n/a"], "2020-01-02"),
    ],
)
def test_get_schema_org_json_temporal_coverage_spans_iso_8601_collection_dates(rf, publication, dates, expected):
    publication.tree = sample_tree(*({"dateOfCollection": date} for date in dates))
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert schema["temporalCoverage"] == expected


def test_get_schema_org_json_temporal_coverage_ignores_date_of_creation(rf, publication):
    publication.tree = sample_tree({"dateOfCreation": "2019-06-01"})
    publication.save()

    assert "temporalCoverage" not in get_schema_org_json(publication, publication.project_id, make_request(rf))


@pytest.mark.parametrize(
    "tree",
    [
        {},
        {"nodes": [{"id": "NODE_ROOT"}, {"id": "x", "value": None}]},
        sample_tree({"geographicalLocation": "", "dateOfCollection": "last summer"}),
    ],
)
def test_get_schema_org_json_omits_coverage_without_usable_sample_metadata(rf, publication, tree):
    publication.tree = tree
    publication.save()

    schema = get_schema_org_json(publication, publication.project_id, make_request(rf))

    assert "spatialCoverage" not in schema
    assert "temporalCoverage" not in schema


@pytest.mark.parametrize(
    "text",
    [
        "",
        "June 2019",
        "06/01/2019",
        "2019-13",
        "2019-02-30",
        "2019-06-01 10:30",
        "2020/2019",
        "2019/",
        "2018/2019/2020",
        "0000",
    ],
)
def test_get_iso_8601_coverage_rejects_non_iso_8601_text(text):
    assert _get_iso_8601_coverage(text) is None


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
