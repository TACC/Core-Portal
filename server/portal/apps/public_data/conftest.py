"""Fixtures shared by the public_data unit tests."""

import pytest
from django.core.cache import cache
from django.test import RequestFactory

from portal.apps.public_data.unit_test_helpers import (
    ARCHIVE_SHA256,
    WEB_BASE_URL,
    entity_tree,
    valid_base_meta,
)
from portal.apps.publications.models import Publication


# SitemapView caches its body, so a sitemap built by one test mustn't be served to the next.
@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def rf():
    return RequestFactory()


@pytest.fixture
def publication(db):
    return Publication.objects.create(
        project_id="test.project-1",
        value=valid_base_meta(),
        tree={},
        version=3,
    )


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
