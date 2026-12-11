"""Landing-page citations: APA/BibTeX for the dataset, recommended related works, and Google Scholar tag values."""

import mimetypes
import re
import unicodedata

from portal.apps.projects.schema_models.doi import doi_url, normalize_doi
from portal.apps.public_data.links import get_landing_page_url, get_publication_file_url
from portal.apps.publications.utils import get_publisher_name

# TeX-special characters escaped in BibTeX values, so e.g. "&" or "%" can't break the entry.
_BIBTEX_ESCAPES = str.maketrans(
    {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
)


def _format_apa_author(author):
    """One author as "Family, G." (DataCite's APA form), with hyphenated initials ("Jean-Paul" -> "J.-P.")."""

    initials = [
        "-".join(f"{part[0]}." for part in name.split("-") if part) for name in (author.get("first_name") or "").split()
    ]
    initials = " ".join(initial for initial in initials if initial)
    return f"{author['last_name'].strip()}, {initials}" if initials else author["last_name"].strip()


def _end_sentence(text):
    """`text` ending in exactly one sentence-ending mark."""

    return text if text.endswith((".", "?", "!")) else f"{text}."


def get_apa_citation(base_meta, doi, project_id, version, request):
    """Plain-text APA citation (DataCite's format: Creators (Year). Title. Publisher. Identifier) for the visible
    summary, built from stored metadata so it can't go stale. Authors without a last name are left out.
    """

    author_names = [
        _format_apa_author(author) for author in base_meta.get("authors", []) if (author.get("last_name") or "").strip()
    ]
    if len(author_names) > 1:
        author_names = [f"{', '.join(author_names[:-1])}, & {author_names[-1]}"]

    publication_date = base_meta.get("publicationDate") or base_meta.get("publication_date") or ""
    year = publication_date[:4] if publication_date else ""

    identifier = doi_url(doi) or get_landing_page_url(project_id, version, request)

    creator_and_year = " ".join([*author_names, *([f"({year})"] if year else [])])
    sentences = [creator_and_year, base_meta.get("title"), get_publisher_name()]
    # The identifier is a URL, so no trailing period.
    return " ".join([*(_end_sentence(part.strip()) for part in sentences if part and part.strip()), identifier])


def _bibtex_value(text):
    """`text` as a BibTeX value: whitespace collapsed and TeX characters escaped."""

    return " ".join(str(text).split()).translate(_BIBTEX_ESCAPES)


def _bibtex_verbatim(text):
    """`text` (DOI or URL) as a verbatim BibTeX field: unescaped, but braces, backslashes and whitespace (which would
    end the field) removed. None occur in real DOIs or our URLs."""

    return re.sub(r"[{}\\\s]", "", text)


def _get_bibtex_key(base_meta, project_id):
    """A "lastnameYEAR" citation key from the first author with a last name, ASCII alphanumerics only; falls back to
    the project id."""

    last_names = [
        (author.get("last_name") or "").strip()
        for author in base_meta.get("authors", [])
        if (author.get("last_name") or "").strip()
    ]
    publication_date = base_meta.get("publicationDate") or base_meta.get("publication_date") or ""
    if last_names:
        ascii_name = unicodedata.normalize("NFKD", last_names[0]).encode("ascii", "ignore").decode()
        key = re.sub(r"[^A-Za-z0-9]", "", ascii_name).lower() + re.sub(r"[^0-9]", "", publication_date[:4])
        if key and key[0].isalpha():
            return key
    return re.sub(r"[^A-Za-z0-9]", "", project_id)


def get_bibtex_citation(base_meta, doi, project_id, version, request):
    """BibTeX @misc entry (as DataCite exports datasets) for Croissant's `citeAs`, with the APA citation's parts:
    "Family, Given" authors joined by "and", title, publisher, year, and the DOI or else the landing page URL.
    Missing parts are omitted.
    """

    authors = [
        _bibtex_value(format_citation_author(author))
        for author in base_meta.get("authors", [])
        if (author.get("last_name") or "").strip()
    ]
    publication_date = base_meta.get("publicationDate") or base_meta.get("publication_date") or ""
    fields = [
        ("author", " and ".join(authors)),
        ("title", _bibtex_value(base_meta.get("title") or "")),
        ("publisher", _bibtex_value(get_publisher_name() or "")),
        ("year", re.sub(r"[^0-9]", "", publication_date[:4])),
        ("doi", _bibtex_verbatim(normalize_doi(doi) or "")),
        ("url", _bibtex_verbatim(doi_url(doi) or get_landing_page_url(project_id, version, request))),
    ]
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields if value)
    return f"@misc{{{_get_bibtex_key(base_meta, project_id)},\n{body}\n}}"


def get_citations(base_meta):
    """schema.org `citation`: CreativeWorks the provider recommends citing alongside the dataset, from
    `relatedPublications`. Unlike `citeAs` (how to cite this dataset), these are other works.

    Only "context" and "linked_dataset" entries (DataCite IsDocumentedBy/IsPartOf) are used; "cited_by" entries
    cite this dataset, so aren't recommendations.
    """

    citations = []
    for r_data in base_meta.get("relatedPublications", []):
        if r_data.get("publicationType") not in ("context", "linked_dataset"):
            continue
        title = r_data.get("publicationTitle")
        if not title:
            continue

        # Google wants a Person/Organization; the form has one untyped name, so Person is assumed.
        author = r_data.get("publicationAuthor")

        citation = {
            "@type": "CreativeWork",
            "name": title,
            "author": {"@type": "Person", "name": author} if author else None,
            "datePublished": r_data.get("publicationDateOfPublication"),
            "url": r_data.get("publicationLink"),
            # Prefer the normalized DOI URL (more stable than a link); non-DOI values are left out.
            "identifier": doi_url(r_data.get("publicationDoi")),
        }
        if r_data.get("publicationPublisher"):
            citation["publisher"] = {"@type": "Organization", "name": r_data["publicationPublisher"]}
        citations.append({k: v for k, v in citation.items() if v not in (None, "")})

    return citations


def format_citation_author(author):
    """One author as "Last, First" for citation_author, per Google Scholar. Falls back to whichever part exists, or
    "" (filtered by the caller).
    """

    last_name = (author.get("last_name") or "").strip()
    first_name = (author.get("first_name") or "").strip()
    if last_name and first_name:
        return f"{last_name}, {first_name}"
    return last_name or first_name


def format_citation_date(date_value):
    """Reformat an ISO-ish date as Scholar's "YYYY/MM/DD" (or "YYYY/MM"/"YYYY"). Unrecognized values pass through,
    since a malformed date beats none.
    """

    if not date_value:
        return None
    date_part = date_value[:10]
    if re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", date_part):
        return date_part.replace("-", "/")
    return date_value


def get_citation_pdf_url(file_objs, project_id, request):
    """The publication's PDF for citation_pdf_url, only if there's exactly one (including entity-node files).

    citation_pdf_url claims the article's full text, and with several PDFs any pick could be wrong. The URL uses the
    same route as `contentUrl`, which keeps it in the landing page's subdirectory (as Scholar requires) and serves
    PDFs from the portal host even with a web mirror.
    """

    pdf_paths = []
    for file_obj in file_objs:
        if file_obj.get("type") != "file":
            continue
        name = file_obj.get("name")
        path = (file_obj.get("path") or "").lstrip("/")
        if not name or not path:
            continue
        encoding_format, _ = mimetypes.guess_type(name)
        if encoding_format == "application/pdf":
            pdf_paths.append(path)

    if len(pdf_paths) != 1:
        return None
    return get_publication_file_url(project_id, pdf_paths[0], request)
