from io import StringIO

import pytest
from django.core.management import CommandError, call_command

from portal.apps.projects.management.publications import get_publications
from portal.apps.publications.models import Publication

pytestmark = pytest.mark.django_db

# Commands that take project ids or --all, and only act on published publications.
SELECTION_COMMANDS = ["backfill_project_license", "compute_publication_checksums", "update_datacite_metadata"]


@pytest.fixture
def publications():
    Publication.objects.create(project_id="test.project-2", version=1, value={}, tree={})
    Publication.objects.create(project_id="test.project-1", version=1, value={}, tree={})
    Publication.objects.create(project_id="test.project-9", version=1, value={}, tree={}, is_published=False)


def run(command, *args):
    call_command(command, *args, stdout=StringIO(), stderr=StringIO())


@pytest.mark.parametrize("command", SELECTION_COMMANDS)
@pytest.mark.parametrize("args", [(), ("test.project-1", "--all")])
def test_commands_require_exactly_one_of_ids_or_all(publications, command, args):
    with pytest.raises(CommandError, match="either one or more project ids, or --all"):
        run(command, *args)


@pytest.mark.parametrize("command", [*SELECTION_COMMANDS, "report_publication_indexing"])
def test_commands_reject_unknown_or_unpublished_ids(publications, command):
    with pytest.raises(CommandError, match="No published publication found for: test.project-404, test.project-9"):
        run(command, "test.project-1", "test.project-404", "test.project-9")


def test_get_publications_orders_published_publications_by_id(publications):
    selected = get_publications({"project_ids": [], "all": True})
    assert [publication.project_id for publication in selected] == ["test.project-1", "test.project-2"]


def test_get_publications_without_required_selection_defaults_to_every_published_one(publications):
    selected = get_publications({"project_ids": []}, require_selection=False)
    assert [publication.project_id for publication in selected] == ["test.project-1", "test.project-2"]


def test_get_publications_can_include_unpublished_ones(publications):
    selected = get_publications({"project_ids": ["test.project-9"]}, require_selection=False, published_only=False)
    assert [publication.project_id for publication in selected] == ["test.project-9"]

    with pytest.raises(CommandError, match="No publication found for: test.project-404"):
        get_publications({"project_ids": ["test.project-404"]}, require_selection=False, published_only=False)
