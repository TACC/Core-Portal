"""Landing-page metadata: schema.org/Croissant JSON-LD and Dublin Core/Google Scholar tags."""

import calendar
import copy
import datetime
import json
import logging
import mimetypes
import re
from urllib.parse import quote

from django.conf import settings
from django.urls import reverse

from portal.apps.projects.schema_models.doi import doi_url, normalize_doi
from portal.apps.projects.schema_models.keywords import normalize_keywords
from portal.apps.projects.schema_models.license_urls import resolve_license_url
from portal.apps.projects.schema_models.orcid import orcid_url
from portal.apps.public_data.citations import (
    format_citation_author,
    format_citation_date,
    get_apa_citation,
    get_bibtex_citation,
    get_citation_pdf_url,
    get_citations,
)
from portal.apps.public_data.links import (
    get_catalog_url,
    get_cover_image_url,
    get_croissant_url,
    get_landing_page_url,
    get_publication_file_url,
    get_publication_origin,
    get_static_croissant_url,
)
from portal.apps.publications.utils import (
    get_archive_zip_path,
    get_landing_namespace,
    get_publication_date,
    get_publication_file_objs,
    get_published_workspace_id,
    get_publisher_name,
)

logger = logging.getLogger(__name__)

# Google Dataset Search's only hard requirements. If either is missing get_schema_org_json raises, leaving the page
# noindex, without JSON-LD and out of the sitemap.
REQUIRED_DATASET_FIELDS = ("name", "description")

# Google's allowed `description` length. Outside it the Dataset is still emitted; get_schema_org_json only warns.
GOOGLE_DATASET_DESCRIPTION_LENGTH = (50, 5000)

# Extra fields Croissant requires. If any is missing, the plain schema.org Dataset is still emitted (still valid for
# Dataset Search) but without `conformsTo`. `url`/`identifier` are also required but always present (see
# get_schema_org_json).
REQUIRED_CROISSANT_FIELDS = ("license", "creator", "datePublished", "distribution")

# Croissant requires one of these checksums on every cr:FileObject; any unhashed file also drops `conformsTo`.
CROISSANT_FILE_CHECKSUM_FIELDS = ("md5", "sha256")

# Caps per-file `distribution` entries on the landing page so large publications don't bloat renders. The ZIP is
# still listed, and croissant.json lists every file.
LANDING_PAGE_MAX_FILE_OBJECTS = 100

CROISSANT_1_1 = "http://mlcommons.org/croissant/1.1"

# PublicationCroissantView's media type, per the spec.
CROISSANT_1_1_MEDIA_TYPE = f'application/ld+json; profile="{CROISSANT_1_1}"'

# The Croissant 1.1 @context (spec Appendix 1), but with https://schema.org/ (mlcroissant rejects a @vocab that
# doesn't resolve to https://schema.org/Dataset), plus path/repeated/replace/samplingRate from mlcroissant's own
# context. Every cr: term emitted here needs a mapping, or it resolves to a nonexistent https://schema.org/<term>.
CROISSANT_1_1_CONTEXT = {
    "@language": "en",
    "@vocab": "https://schema.org/",
    "sc": "https://schema.org/",
    "cr": "http://mlcommons.org/croissant/",
    "rai": "http://mlcommons.org/croissant/RAI/",
    "dct": "http://purl.org/dc/terms/",
    "annotation": "cr:annotation",
    "arrayShape": "cr:arrayShape",
    "citeAs": "cr:citeAs",
    "column": "cr:column",
    "conformsTo": "dct:conformsTo",
    "containedIn": "cr:containedIn",
    "data": {"@id": "cr:data", "@type": "@json"},
    "dataType": {"@id": "cr:dataType", "@type": "@vocab"},
    "equivalentProperty": "cr:equivalentProperty",
    "examples": {"@id": "cr:examples", "@type": "@json"},
    "excludes": "cr:excludes",
    "extract": "cr:extract",
    "field": "cr:field",
    "fileProperty": "cr:fileProperty",
    "fileObject": "cr:fileObject",
    "fileSet": "cr:fileSet",
    "format": "cr:format",
    "includes": "cr:includes",
    "isArray": "cr:isArray",
    "isLiveDataset": "cr:isLiveDataset",
    "jsonPath": "cr:jsonPath",
    "key": "cr:key",
    "md5": "cr:md5",
    "parentField": "cr:parentField",
    "path": "cr:path",
    "recordSet": "cr:recordSet",
    "references": "cr:references",
    "regex": "cr:regex",
    "readLines": "cr:readLines",
    "repeated": "cr:repeated",
    "replace": "cr:replace",
    "samplingRate": "cr:samplingRate",
    "sdVersion": "cr:sdVersion",
    "separator": "cr:separator",
    "source": "cr:source",
    "subField": "cr:subField",
    "transform": "cr:transform",
    "unArchive": "cr:unArchive",
    "value": "cr:value",
}

# The only formats Croissant defines `extract.column` for, so the only ones that get a recordSet.
CROISSANT_TABULAR_FORMATS = ("text/csv", "text/tab-separated-values")

# Django's `json_script` escapes: keeps title/description text from closing the <script type="application/ld+json">
# tag, which index.html renders with `|safe`.
_JSON_LD_HTML_ESCAPES = {
    ord("<"): "\\u003c",
    ord(">"): "\\u003e",
    ord("&"): "\\u0026",
}


class SchemaOrgValidationError(Exception):
    """Metadata can't satisfy the schema.org/Croissant fields get_schema_org_json emits."""


def _get_license(base_meta, project_id):
    """Resolve the stored license to its canonical deed URL, as schema.org/Croissant require a URL.

    URLs pass through. Other values must be mapped (license_urls.py or PORTAL_PUBLICATION_LICENSE_URLS); an unmapped
    one raises rather than silently shipping a non-conformant label when a form option is added without a mapping.
    """

    license_value = base_meta.get("license")
    if not license_value:
        return license_value
    resolved = resolve_license_url(license_value)
    if resolved is None:
        raise SchemaOrgValidationError(
            f"Publication {project_id} has license {license_value!r}, which has no license-deed "
            "URL (projects/schema_models/license_urls.py or PORTAL_PUBLICATION_LICENSE_URLS) and "
            "isn't itself a URL. schema.org/Croissant require `license` to be a URL, not free "
            f"text -- add a URL for {license_value!r} to PORTAL_PUBLICATION_LICENSE_URLS."
        )
    return resolved


def _get_orcid_same_as(author):
    """The author's canonical ORCID URL for `sameAs`, or None. Uses the same normalizer (orcid.py) as DataCite's
    `nameIdentifiers` so both agree. Unlike `license`, a bad ORCID is just left out rather than failing the page.
    """

    return orcid_url(author.get("orcid_id"))


def _get_date_published(base_meta, project_id):
    """`datePublished` as "YYYY-MM-DD" (the same date as DataCite's Issued). A non-ISO value is passed through and
    logged rather than dropped, since dropping it would also withhold `conformsTo`.
    """

    date_published = get_publication_date(base_meta)
    if date_published:
        return date_published
    stored = base_meta.get("publicationDate") or base_meta.get("publication_date")
    if stored:
        logger.warning(f"Publication {project_id} has a publication date that isn't an ISO date: {stored!r}.")
    return stored


def _get_entity_values(pub):
    """The `value` of every node in `pub.tree` (project root and each entity)."""

    return [node.get("value") or {} for node in (pub.tree or {}).get("nodes", [])]


def _get_text(value, key):
    """An entity value's trimmed text field, or "" if unset or not a string."""

    text = value.get(key)
    return text.strip() if isinstance(text, str) else ""


def _get_spatial_coverage(entity_values):
    """A name-only Place per distinct location, for `spatialCoverage`. DPMP samples store free text without
    coordinates: `geographical_location`, else the coarser `geographic_origin`.
    """

    names = []
    for value in entity_values:
        name = _get_text(value, "geographicalLocation") or _get_text(value, "geographicOrigin")
        if name and name not in names:
            names.append(name)
    return [{"@type": "Place", "name": name} for name in names]


def _get_iso_8601_date_bounds(text):
    """First and last day an ISO 8601 year, year-month, date or date-time covers, or None."""

    # fromisoformat accepts a space before the time; ISO 8601 doesn't.
    if not text or any(char.isspace() for char in text):
        return None
    try:
        if re.fullmatch(r"\d{4}", text):
            year = int(text)
            return datetime.date(year, 1, 1), datetime.date(year, 12, 31)
        if re.fullmatch(r"\d{4}-\d{2}", text):
            year, month = (int(part) for part in text.split("-"))
            return datetime.date(year, month, 1), datetime.date(year, month, calendar.monthrange(year, month)[1])
        day = datetime.datetime.fromisoformat(text).date()
    except ValueError:
        return None
    return day, day


def _get_iso_8601_coverage(text):
    """Parse an ISO 8601 date or "start/end" interval into (first day, last day, start text, end text), or None if
    invalid or the interval ends before it starts."""

    parts = text.split("/")
    if len(parts) > 2:
        return None
    bounds = [_get_iso_8601_date_bounds(part) for part in parts]
    if None in bounds:
        return None
    first_day, last_day = bounds[0][0], bounds[-1][1]
    if first_day > last_day:
        return None
    return first_day, last_day, parts[0], parts[-1]


def _get_temporal_coverage(entity_values):
    """`temporalCoverage` spanning every entity's `date_of_collection`: one date, or an earliest/latest interval.
    Non-ISO free text is skipped without logging (common in legacy DPMP data). `date_of_creation` is ignored: it
    says nothing about the period the data covers.
    """

    coverages = []
    for value in entity_values:
        coverage = _get_iso_8601_coverage(_get_text(value, "dateOfCollection"))
        if coverage:
            coverages.append(coverage)
    if not coverages:
        return None
    start_text = min(coverages, key=lambda coverage: coverage[0])[2]
    end_text = max(coverages, key=lambda coverage: coverage[1])[3]
    return start_text if start_text == end_text else f"{start_text}/{end_text}"


def _named_node(node_type, name, url):
    """An Organization/DataCatalog node, omitting an empty `name`."""

    return {"@type": node_type, **({"name": name} if name else {}), "url": url}


def _format_content_size(num_bytes):
    """Format bytes for `contentSize` in a scaled decimal unit (1 KB = 1000 B), as schema.org/Croissant examples do.

    Scales on the display-rounded mantissa, so 999,999 bytes is "1.0 MB", not "1000.0 KB".
    """

    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if unit == "B":
            if size < 1000:
                return f"{int(size)} B"
        elif round(size, 1) < 1000 or unit == "TB":
            return f"{size:.1f} {unit}"
        size /= 1000


# Every cr:FileObject is also a DataDownload. The Croissant type must come first: mlcroissant reads only the first
# `@type`.
_FILE_OBJECT_TYPES = ("cr:FileObject", "DataDownload")


def _has_type(entry, type_name):
    """Whether a node's `@type` (single or list) includes `type_name`."""

    types = entry.get("@type")
    return type_name in (types if isinstance(types, list) else [types])


def _get_archive_file_object(pub, request):
    """The whole-publication ZIP's `distribution` entry, or None if it has no stored sha256 (Croissant requires one;
    written by archive app 0.0.3+) or there's no web mirror to redirect to. Dual-typed like other entries.
    """

    if not pub.archive_sha256 or not settings.PORTAL_PROJECTS_PUBLISHED_WEB_BASE_URL:
        return None
    url_path = reverse(f"{get_landing_namespace()}:archive", kwargs={"project_id": pub.project_id})
    url = f"{get_publication_origin(request)}{url_path}"
    archive = {
        "@type": list(_FILE_OBJECT_TYPES),
        "@id": url,
        "name": get_archive_zip_path(get_published_workspace_id(pub.project_id, pub.version)).rsplit("/", 1)[-1],
        "contentUrl": url,
        "encodingFormat": "application/zip",
    }
    if pub.archive_size is not None:
        archive["contentSize"] = _format_content_size(pub.archive_size)
    archive["sha256"] = pub.archive_sha256
    return archive


def _get_distribution(file_objs, project_id, request, archive=None, archive_root=None, file_sets=False):
    """Build `distribution`: a cr:FileObject per published file (root and entity files alike, all served by the
    PublicationFileDownloadView allow-list) and, with `file_sets`, a cr:FileSet per directory. `contentUrl` points at
    that view, which returns the file's bytes rather than the datafiles app's JSON postit envelope.

    Entries are also typed DataDownload, since Google's validators reject FileObjects in `distribution` otherwise.

    The `archive` ZIP entry is listed last. Directories are listed only with both `archive` and `file_sets`, as
    FileSets `containedIn` the ZIP and `includes` their path under `archive_root` (enumerating them would need a Tapis
    call per render); otherwise they're omitted. `file_sets` is only for croissant.json: Google requires a
    `contentUrl` per DataDownload, and a directory's only one would be the ZIP repeated.
    """

    distribution = []
    for file_obj in file_objs:
        file_type = file_obj.get("type")
        if file_type not in ("file", "dir"):
            continue
        name = file_obj.get("name")
        path = (file_obj.get("path") or "").strip("/")
        if not name or not path:
            continue

        content_url = get_publication_file_url(project_id, path, request)
        if content_url is None:
            continue
        if file_type == "dir":
            if archive and file_sets:
                distribution.append(_get_file_set(name, content_url, archive["@id"], f"{archive_root}/{path}"))
            continue
        file_object = {
            "@type": list(_FILE_OBJECT_TYPES),
            # Absolute, not relative: relative `@id`s resolve against base.html's `<base href="/">`, so the same
            # filename in two publications would collide.
            "@id": content_url,
            "name": name,
            "contentUrl": content_url,
        }

        # Croissant requires encodingFormat; fall back to octet-stream for unknown extensions.
        encoding_format, _ = mimetypes.guess_type(name)
        file_object["encodingFormat"] = encoding_format or "application/octet-stream"
        if file_obj.get("length") is not None:
            file_object["contentSize"] = _format_content_size(file_obj["length"])
        # Set only by publish-time hashing; computing it here would download every file per request.
        if file_obj.get("sha256"):
            file_object["sha256"] = file_obj["sha256"]

        distribution.append(file_object)

    if archive:
        distribution.append(archive)
    return distribution


def _get_file_set(name, dir_url, archive_url, archive_dir):
    """A cr:FileSet for the directory at `dir_url`, `containedIn` the ZIP at `archive_url` and `includes` everything
    under `archive_dir`.

    No `contentUrl` or DataDownload type (Croissant defines neither for a FileSet), and no checksum (only FileObjects
    need one). `containedIn` must be mapped in the @context or mlcroissant drops it. The trailing "/" keeps the `@id`
    distinct from FileObject `@id`s. `encodingFormat` is required but unknowable, so it gets the generic fallback.
    """

    return {
        "@type": "cr:FileSet",
        "@id": f"{dir_url}/",
        "name": name,
        "encodingFormat": "application/octet-stream",
        "containedIn": {"@id": archive_url},
        "includes": f"{archive_dir}/**",
    }


def _get_record_sets(file_objs, project_id, request):
    """Build `recordSet` (a cr:RecordSet per CSV/TSV with stored `columns`) from the same `file_objs` as
    `distribution`, so each `source.fileObject` resolves. Uses only stored metadata (no file I/O per request).
    `recordSet` is optional in Croissant.
    """

    record_sets = []
    for file_obj in file_objs:
        columns = file_obj.get("columns")
        path = (file_obj.get("path") or "").lstrip("/")
        if not columns or not path:
            continue

        # Any other format would advertise a recordSet nobody can read.
        encoding_format, _ = mimetypes.guess_type(file_obj.get("name") or path)
        if encoding_format not in CROISSANT_TABULAR_FORMATS:
            continue

        named_columns = [column for column in columns if column.get("name")]
        column_names = [column["name"] for column in named_columns]
        # Duplicate headers would make field @ids non-unique and `extract.column` ambiguous.
        if len(column_names) != len(set(column_names)):
            logger.warning(
                f"Publication {project_id} file {path} has duplicate column names, so it's emitted without a recordSet."
            )
            continue

        # Same URL as this file's `distribution` @id. No URL means no entry to reference, so no recordSet.
        file_url = get_publication_file_url(project_id, path, request)
        if file_url is None:
            continue
        # "#records" can't collide: paths and column names encode "#" as %23 (unlike "/records", which could match a
        # column named "records"). Field @ids are prefixed by the recordSet's; safe="" keeps each suffix one segment.
        record_set_id = f"{file_url}#records"
        record_sets.append(
            {
                "@type": "cr:RecordSet",
                "@id": record_set_id,
                "name": file_obj.get("name"),
                "field": [
                    {
                        "@type": "cr:Field",
                        "@id": f"{record_set_id}/{quote(column['name'], safe='')}",
                        "name": column["name"],
                        "dataType": column.get("dataType", "sc:Text"),
                        "source": {
                            # The file's `distribution` @id.
                            "fileObject": {"@id": file_url},
                            "extract": {"column": column["name"]},
                        },
                    }
                    for column in named_columns
                ],
            }
        )

    return record_sets


def get_unique_publication_file_objs(pub):
    """Every file object in the publication, deduplicated by path.

    Files attach to their folder's graph node (the root or an entity), so `pub.value["fileObjs"]` covers only
    root-level files; entity nodes in `pub.tree` hold the rest.
    """

    by_path = {}
    for file_obj in get_publication_file_objs(pub):
        path = (file_obj.get("path") or "").strip("/")
        if path:
            by_path.setdefault(path, file_obj)
    return list(by_path.values())


def _cap_file_objects(schema_org_json, archive, max_file_objects):
    """Keep the first `max_file_objects` file entries plus the ZIP, and drop recordSets whose file was cut. Returns
    whether anything was cut.
    """

    archive_id = archive["@id"] if archive else None
    files = [entry for entry in schema_org_json.get("distribution", []) if entry.get("@id") != archive_id]
    if len(files) <= max_file_objects:
        return False
    kept = files[:max_file_objects] + ([archive] if archive else [])
    schema_org_json["distribution"] = kept
    kept_ids = {entry["@id"] for entry in kept}
    record_sets = [
        record_set
        for record_set in schema_org_json.get("recordSet", [])
        if all(field["source"]["fileObject"]["@id"] in kept_ids for field in record_set["field"])
    ]
    if record_sets:
        schema_org_json["recordSet"] = record_sets
    else:
        schema_org_json.pop("recordSet", None)
    return True


def get_schema_org_json(pub, project_id, request, file_objs=None, file_sets=False):
    """Build the schema.org Dataset JSON-LD for the page's <script type="application/ld+json"> tag.

    `file_objs` is get_unique_publication_file_objs(pub), if the caller has it. `file_sets` adds directories as
    FileSets for croissant.json; it never affects `conformsTo`. All files are listed; get_citation_context trims.
    """

    base_meta = pub.value
    doi = base_meta.get("doi")
    if file_objs is None:
        file_objs = get_unique_publication_file_objs(pub)
    entity_values = _get_entity_values(pub)

    # A publication with no files is legitimate (never a Croissant candidate); files that never reach `distribution`
    # are a data bug, warned about below.
    has_files = any(file_obj.get("type") in ("file", "dir") for file_obj in file_objs)
    archive = _get_archive_file_object(pub, request) if has_files else None
    # Directories are listed only via the ZIP, so a directory-only publication without one isn't a data bug.
    lists_files = archive is not None or any(file_obj.get("type") == "file" for file_obj in file_objs)

    # An unmapped license is logged, not fatal: the Dataset is emitted without `license` (and so without `conformsTo`).
    try:
        license_url = _get_license(base_meta, project_id)
    except SchemaOrgValidationError as e:
        logger.error(f"{e} Emitting this publication's Dataset without `license` or `conformsTo` meanwhile.")
        license_url = None

    # Whitespace-only counts as unset, as in DataCite.
    institution = (base_meta.get("institution") or "").strip()
    creators = []
    for author in base_meta.get("authors", []):
        given_name = (author.get("first_name") or "").strip()
        family_name = (author.get("last_name") or "").strip()
        name = f"{given_name} {family_name}".strip()
        # A nameless Person is invalid schema.org.
        if not name:
            logger.warning(f"Publication {project_id} has an author with no name; leaving them out of `creator`.")
            continue
        creator = {"@type": "Person", "name": name}
        # Name parts as DataCite sends them; each omitted when empty.
        if given_name:
            creator["givenName"] = given_name
        if family_name:
            creator["familyName"] = family_name
        # Authors use the publication-level `institution`, as in DataCite; an author's own is ignored.
        if institution:
            creator["affiliation"] = {"@type": "Organization", "name": institution}
        same_as = _get_orcid_same_as(author)
        if same_as:
            creator["sameAs"] = same_as
        creators.append(creator)

    landing_page_url = get_landing_page_url(project_id, pub.version, request)
    publisher_name = get_publisher_name()
    schema_org_json = {
        "@context": copy.deepcopy(CROISSANT_1_1_CONTEXT),
        "@type": "Dataset",
        # The landing page (not the DOI, already in `identifier`/`sameAs`), so the node isn't blank.
        "@id": landing_page_url,
        "name": base_meta.get("title"),
        # Provisional: removed below unless all REQUIRED_CROISSANT_FIELDS are present. Set here to fix its position.
        "conformsTo": CROISSANT_1_1,
        "description": base_meta.get("description"),
        "citeAs": get_bibtex_citation(base_meta, doi, project_id, pub.version, request),
        # Optional, unlike `citeAs` (see get_citations); dropped below if empty.
        "citation": get_citations(base_meta),
        "license": license_url,
        # Every publication is served via a public, unauthenticated route; there's no embargo concept.
        "isAccessibleForFree": True,
        "url": landing_page_url,
        # Same cover image as og:image.
        "image": get_cover_image_url(base_meta, project_id, request),
        "identifier": doi_url(doi) or landing_page_url,
        # The DOI URL; dropped below if there's no DOI.
        "sameAs": doi_url(doi),
        "creator": creators,
        # The publisher is this portal, so its URL is the site root.
        "publisher": _named_node("Organization", publisher_name, f"{get_publication_origin(request)}/"),
        # Same trimmed list as DataCite's `subjects`.
        "keywords": normalize_keywords(base_meta.get("keywords")),
        # The dataset's language (the context's `@language` only tags this document's strings). Matches DC.language,
        # citation_language and DataCite.
        "inLanguage": "en",
        # From the entities' metadata (DPMP samples), not the project's.
        "spatialCoverage": _get_spatial_coverage(entity_values),
        "temporalCoverage": _get_temporal_coverage(entity_values),
        # Date only, as in DataCite and citation_publication_date.
        "datePublished": _get_date_published(base_meta, project_id),
        # Also the sitemap's <lastmod>, so it tracks every republish.
        "dateModified": pub.last_updated.isoformat() if pub.last_updated else None,
        # Not the URL's `vN`: only the latest version is stored, and stale `vN` URLs 301 to it.
        "version": str(pub.version),
        "includedInDataCatalog": _named_node("DataCatalog", publisher_name, get_catalog_url(request)),
        "distribution": _get_distribution(
            file_objs,
            project_id,
            request,
            archive=archive,
            archive_root=get_published_workspace_id(project_id, pub.version),
            file_sets=file_sets,
        ),
        "recordSet": _get_record_sets(file_objs, project_id, request),
    }

    # Drop empty/unset fields
    schema_org_json = {k: v for k, v in schema_org_json.items() if v not in (None, [], "")}

    missing = [field for field in REQUIRED_DATASET_FIELDS if field not in schema_org_json]
    if missing:
        fix_hints = {"name": "the publication's title", "description": "the publication's description"}
        raise SchemaOrgValidationError(
            f"Publication {project_id} is missing required schema.org Dataset field(s) "
            f"{', '.join(missing)}; its published Dataset metadata is incomplete. Fix the "
            f"publication's metadata (check {', '.join(fix_hints[field] for field in missing)}) "
            "before this page can be indexed."
        )

    min_length, max_length = GOOGLE_DATASET_DESCRIPTION_LENGTH
    description_length = len(schema_org_json["description"])
    if not min_length <= description_length <= max_length:
        logger.warning(
            f"Publication {project_id} has a {description_length}-character description; Google Dataset "
            f"Search expects {min_length}-{max_length} characters, so it may flag or ignore this Dataset."
        )

    # Claim Croissant conformance only if every required field made it in.
    croissant_missing = [field for field in REQUIRED_CROISSANT_FIELDS if field not in schema_org_json]
    if croissant_missing:
        del schema_org_json["conformsTo"]
        # A fileless publication was never a candidate.
        if lists_files:
            logger.warning(
                f"Publication {project_id} has files but is missing Croissant-required field(s) "
                f"{', '.join(croissant_missing)}, so its Dataset is emitted without conformsTo "
                f"{CROISSANT_1_1}."
            )
    # Every FileObject needs a checksum too. Not logged: pre-0.0.3 archives lack hashes until
    # compute_publication_checksums backfills them, so it would warn on every render.
    elif any(
        _has_type(file_object, "cr:FileObject")
        and not any(file_object.get(field) for field in CROISSANT_FILE_CHECKSUM_FIELDS)
        for file_object in schema_org_json["distribution"]
    ):
        del schema_org_json["conformsTo"]

    # The static croissant.json is written only for published, indexable, conformant publications, so linked only
    # then. In `subjectOf`, not `distribution`: it's metadata, and as a FileObject it would need its own checksum.
    if "conformsTo" in schema_org_json and pub.is_published and pub.is_indexable:
        static_croissant_url = get_static_croissant_url(project_id, pub.version)
        if static_croissant_url:
            schema_org_json["subjectOf"] = {
                "@type": "CreativeWork",
                "@id": static_croissant_url,
                "name": "croissant.json",
                "description": "A static copy of this Dataset's Croissant metadata, stored with its archive.",
                "url": static_croissant_url,
                "encodingFormat": "application/ld+json",
            }

    return schema_org_json


def get_citation_context(pub, request):
    """Dublin Core and Google Scholar (Highwire Press citation_*) tags and JSON-LD for a published page's <head>."""

    file_objs = get_unique_publication_file_objs(pub)
    # Built first so its resolved URLs can be reused below.
    schema_org_json = get_schema_org_json(pub, pub.project_id, request, file_objs)
    # Decided before the cut below: croissant.json lists every file, so it conforms either way.
    croissant_conforms = "conformsTo" in schema_org_json
    archive = _get_archive_file_object(pub, request)
    if _cap_file_objects(schema_org_json, archive, LANDING_PAGE_MAX_FILE_OBJECTS) and archive is None:
        # Without a ZIP covering the cut files, the page's copy is incomplete: still a valid Dataset, but
        # croissant.json is the Croissant description.
        schema_org_json.pop("conformsTo", None)

    base_meta = pub.value
    authors = base_meta.get("authors", [])
    publication_date = base_meta.get("publicationDate") or base_meta.get("publication_date")

    citation_meta = {}
    # Stored as a string or list; normalized as for JSON-LD and DataCite.
    citation_meta["keywords"] = ", ".join(normalize_keywords(base_meta.get("keywords")))
    # Page-level og:image/twitter:image, reusing the JSON-LD `image` so they can't disagree.
    citation_meta["cover_image_url"] = schema_org_json.get("image")
    # Linked whenever croissant.json conforms (otherwise it 404s), even if the page's trimmed copy doesn't.
    if croissant_conforms:
        citation_meta["croissant_url"] = get_croissant_url(pub.project_id, request)
    # The web mirror's static copy (see `subjectOf`).
    citation_meta["static_croissant_url"] = (schema_org_json.get("subjectOf") or {}).get("url")
    citation_meta["entities"] = [
        {
            "title": base_meta.get("title"),
            "description": base_meta.get("description"),
            # Bare, as Google Scholar expects.
            "doi": normalize_doi(base_meta.get("doi")),
            # For the visible DOI link.
            "doi_url": doi_url(base_meta.get("doi")),
            "authors": authors,
            # DC.identifier must be a URI; reuse the JSON-LD `identifier` to avoid drift.
            "identifier": schema_org_json.get("identifier"),
            # DC.rights must be a URI; reuse the JSON-LD `license` to avoid drift.
            "license": schema_org_json.get("license"),
            # "First Last" per author; one DC.creator tag each.
            "dc_creators": [
                name
                for name in (
                    f"{author.get('first_name') or ''} {author.get('last_name') or ''}".strip() for author in authors
                )
                if name
            ],
            # "Last, First" per author (one citation_author tag each), with the publication-level institution for
            # citation_author_institution ("" if none).
            "citation_authors": [
                {"name": name, "institution": (base_meta.get("institution") or "").strip()}
                for author, name in ((author, format_citation_author(author)) for author in authors)
                if name
            ],
            # The JSON-LD `datePublished`, not the stored timestamp.
            "publication_date": schema_org_json.get("datePublished"),
            "citation_date": format_citation_date(publication_date),
            "pdf_url": get_citation_pdf_url(file_objs, pub.project_id, request),
            "abstract_url": schema_org_json.get("url"),
            # APA citation, and the same BibTeX as `citeAs`.
            "apa_citation": get_apa_citation(base_meta, base_meta.get("doi"), pub.project_id, pub.version, request),
            "bibtex_citation": schema_org_json.get("citeAs"),
        }
    ]

    pub_title = base_meta["title"]
    return citation_meta, schema_org_json, pub_title


def dumps_json_ld(schema_org_json):
    """Serialize JSON-LD for safe embedding in a `<script>` tag."""

    return json.dumps(schema_org_json).translate(_JSON_LD_HTML_ESCAPES)
