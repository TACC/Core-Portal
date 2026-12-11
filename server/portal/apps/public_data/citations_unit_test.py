import pytest

from portal.apps.public_data.citations import (
    format_citation_author,
    format_citation_date,
    get_apa_citation,
    get_bibtex_citation,
    get_citation_pdf_url,
    get_citations,
)
from portal.apps.public_data.links import (
    get_landing_page_url,
    get_publication_file_url,
)
from portal.apps.public_data.unit_test_helpers import (
    full_author,
    make_request,
)

pytestmark = pytest.mark.django_db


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
