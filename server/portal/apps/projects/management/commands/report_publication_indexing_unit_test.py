from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.utils import timezone

from portal.apps.publications.models import Publication

pytestmark = pytest.mark.django_db

H1 = "a" * 64


def base_meta(**overrides):
    meta = {
        "title": "Test Dataset",
        "description": "A dataset description long enough for Google Dataset Search's minimum length.",
        "license": "ODC-BY 1.0",
        "authors": [{"first_name": "Ada", "last_name": "Lovelace"}],
        "publicationDate": "2024-05-01",
        "doi": "10.1234/test",
        "fileObjs": [{"type": "file", "name": "data.csv", "path": "/data.csv", "sha256": H1}],
    }
    return {**meta, **overrides}


def create(project_id, **fields):
    fields.setdefault("value", base_meta())
    return Publication.objects.create(project_id=project_id, tree={}, **fields)


def run(*args):
    out = StringIO()
    call_command("report_publication_indexing", *args, stdout=out)
    return out.getvalue()


def test_conformant_publication_is_ok():
    create("test.project-1")

    assert run() == "test.project-1 v1: OK\n1 publication(s) checked, 0 with problems.\n"


def test_problems_only_leaves_out_ok_publications():
    create("test.project-1")
    create("test.project-2", value=base_meta(license=""))

    output = run("--problems-only")

    assert "test.project-1" not in output
    assert "test.project-2 v1:\n  - No license" in output
    assert output.endswith("2 publication(s) checked, 1 with problems.\n")


def test_withdrawn_publications_are_not_reported():
    create("test.project-1", is_published=False, value=base_meta(license=""))

    assert run() == "0 publication(s) checked, 0 with problems.\n"


def test_reports_unhashed_files_with_the_backfill_command():
    create("test.project-1", value=base_meta(fileObjs=[{"type": "file", "name": "a.bin", "path": "/a.bin"}]))

    assert "1 file(s) have no checksum" in run()
    assert "`compute_publication_checksums test.project-1`" in run()


def test_reports_an_unmapped_license():
    create("test.project-1", value=base_meta(license="Some Other License"))

    assert "License 'Some Other License' has no URL" in run()


def test_reports_metadata_that_fails_to_build():
    create("test.project-1", value=base_meta(title=""))

    assert "Metadata fails to build" in run()


def test_reports_a_first_publish_stuck_past_the_limit():
    create("test.project-1", is_indexable=False)
    Publication.objects.filter(project_id="test.project-1").update(last_updated=timezone.now() - timedelta(hours=30))

    output = run()

    assert "Not indexable" in output
    assert "re-queue publish_publication_doi" in output


def test_a_first_publish_within_the_limit_is_ok():
    create("test.project-1", is_indexable=False)

    assert "test.project-1 v1: OK" in run("--stuck-hours", "1")


def test_reports_a_missing_zip_checksum_when_there_is_a_web_mirror(settings):
    settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL = "https://mirror.test/dpmp"
    create("test.project-1")

    output = run()

    assert "No ZIP checksum" in output
    assert "--hash-archive test.project-1" in output


def test_without_an_origin_setting_it_stops(settings):
    settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX = "/published-datasets"
    settings.VANITY_BASE_URL = ""
    create("test.project-1")

    with pytest.raises(CommandError, match="VANITY_BASE_URL"):
        run()


def test_reports_only_the_named_publications():
    create("test.project-1")
    create("test.project-2", value=base_meta(license=""))

    assert run("test.project-1") == "test.project-1 v1: OK\n1 publication(s) checked, 0 with problems.\n"


def test_reports_a_fileless_publication_without_croissant_conformance():
    create("test.project-1", value=base_meta(fileObjs=[]))

    assert "No files, so no Croissant conformance." in run()


def test_reports_a_missing_croissant_field_by_name():
    create("test.project-1", value=base_meta(authors=[]))

    assert "No Croissant conformance: missing required field(s) creator." in run()


def test_tells_a_page_cut_to_100_files_apart_from_non_conformance():
    files = [{"type": "file", "name": f"f{i}.bin", "path": f"/f{i}.bin", "sha256": H1} for i in range(101)]
    create("test.project-1", value=base_meta(fileObjs=files))

    output = run()

    assert "The landing page lists 100 of 101 files and no ZIP" in output
    assert "croissant.json conforms" in output
    assert "No Croissant conformance" not in output
