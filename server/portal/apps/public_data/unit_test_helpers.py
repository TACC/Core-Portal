"""Helpers and constants shared by the public_data unit tests."""

import re
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from portal.apps.publications.models import Publication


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
                "columns": [{"name": "col1"}],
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


WEB_BASE_URL = "https://web.example.org/published"


ARCHIVE_URL = "http://testserver/published-datasets/test.project.published.test.project-1/archive.zip"


ARCHIVE_SHA256 = "e" * 64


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


# The static croissant.json on the web mirror, under v3's workspace.
STATIC_CROISSANT_URL = "https://web.example.org/published/archive/test.project-1v3/croissant.json"


def _react_root(body):
    match = re.search(r'<div id="react-root">(.*?)</div>', body, re.S)
    assert match is not None
    return match.group(1)


ENTITY_ID = "0b6a2a8e-6f1d-4c7e-9a3b-2f5d8c1e4a90"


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


WORKBENCH_TEMPLATES = Path(__file__).resolve().parents[1] / "workbench/templates/portal/apps/workbench"


_TEMPLATE_BLOCKS = re.compile(r"{%\s*block\s+(\w+)\s*%}")


ROBOTS_META = re.compile(r'<meta name="robots" content="([^"]*)">')


SHARE_CARD_META = re.compile(r'<meta (?:property="og:|name="twitter:)')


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


CATALOG_PATH = "/published-datasets/"


def _catalog_links(body):
    return re.findall(r'<li><a href="([^"]*)">([^<]*)</a></li>', _react_root(body))


def sample_tree(*sample_values):
    """A `tree` with the root and one sample node per value, stored camelCase as publish_project does."""

    nodes = [{"id": "NODE_ROOT", "value": valid_base_meta()}]
    nodes += [
        {"id": f"sample-{index}", "value": {"name": f"Sample {index}", "dataType": "sample", **value}}
        for index, value in enumerate(sample_values)
    ]
    return {"nodes": nodes}
