import json
import re
from unittest.mock import patch

import networkx as nx
import pytest
from django.urls import NoReverseMatch, reverse

from portal.apps.projects.schema_models.license_urls import LICENSE_URLS
from portal.apps.projects.workspace_operations.datacite_operations import get_datacite_json
from portal.apps.public_data.links import (
    get_croissant_url,
    get_landing_page_url,
)
from portal.apps.public_data.schema_org import (
    SchemaOrgValidationError,
    _cap_file_objects,
    _format_content_size,
    _get_archive_file_object,
    _get_distribution,
    _get_iso_8601_coverage,
    _get_license,
    _get_record_sets,
    _has_type,
    dumps_json_ld,
    get_citation_context,
    get_schema_org_json,
    get_unique_publication_file_objs,
)
from portal.apps.public_data.unit_test_helpers import (
    ARCHIVE_SHA256,
    ARCHIVE_URL,
    FILES_URL,
    TEST_DESCRIPTION,
    _many_files,
    entity_tree,
    full_author,
    make_request,
    sample_tree,
    valid_base_meta,
)
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_landing_page_path

pytestmark = pytest.mark.django_db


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
                "columns": [{"name": "col1"}, {"name": ""}, {}],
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
    assert field["dataType"] == "sc:Text"
    assert field["source"] == {"fileObject": {"@id": f"{FILES_URL}data.csv"}, "extract": {"column": "col1"}}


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


# --- Whole-publication ZIP: PublicationArchiveView and its `distribution` entry ---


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
                "columns": [{"name": "porosity"}, {"name": "sample"}],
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


# --- spatialCoverage / temporalCoverage ---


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
