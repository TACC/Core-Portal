import json
import logging

import networkx as nx
import requests
from django.conf import settings

from portal.apps.projects.schema_models.doi import normalize_doi
from portal.apps.projects.schema_models.keywords import normalize_keywords
from portal.apps.projects.schema_models.license_urls import (
    SPDX_SCHEME_URI,
    resolve_license_spdx_id,
    resolve_license_url,
)
from portal.apps.projects.schema_models.orcid import ORCID_URL_PREFIX, orcid_url
from portal.apps.public_data.origin import get_configured_origin
from portal.apps.publications.utils import (
    get_landing_page_path,
    get_publication_date,
    get_published_workspace_id,
    get_publisher_name,
)

logger = logging.getLogger(__name__)

# Stated explicitly (rather than DataCite's default) because the payload uses 4.x-only fields, e.g. rightsIdentifier.
DATACITE_SCHEMA_VERSION = "http://datacite.org/schema/kernel-4"


class DataCiteError(Exception):
    """DataCite rejected a request or returned a non-JSON/non-success body.

    `status_code` is the HTTP status; `errors` is DataCite's JSON:API `errors` array, or [] if none.
    """

    def __init__(self, message, status_code=None, errors=None):
        super().__init__(message)
        self.status_code = status_code
        self.errors = errors or []


def is_doi_under_shoulder(doi: str) -> bool:
    """Whether `doi` is under this portal's PORTAL_PUBLICATION_DATACITE_SHOULDER (case-insensitive), so its account
    can update it. True when no shoulder is set.

    pprd copies prod's database (prod DOIs) but uses DataCite's test prefix, so sending them fails and would be
    retried. Callers skip DataCite for DOIs this rejects.
    """

    shoulder = (settings.PORTAL_PUBLICATION_DATACITE_SHOULDER or "").strip().lower()
    if not shoulder:
        return True
    bare_doi = normalize_doi(doi)
    return bool(bare_doi) and bare_doi.split("/", 1)[0].lower() == shoulder


def _check_datacite_response(res, action):
    """Return a DataCite response's JSON body, or raise DataCiteError.

    Failures are a non-2xx with a JSON:API `errors` array (e.g. a 422 when `publish` enforces full schema
    validation that drafts don't), which must not pass as success or the DOI silently stays a draft. An `errors`
    array on a 2xx, or a non-JSON body (e.g. a proxy error page), also fails.
    """

    try:
        body = res.json()
    except ValueError:
        body = None

    errors = body.get("errors") if isinstance(body, dict) else None
    if res.ok and body is not None and not errors:
        return body

    if errors and not isinstance(errors, list):
        errors = [errors]
    if errors:
        detail = "; ".join(
            (
                ": ".join(str(part) for part in (error.get("source"), error.get("title")) if part)
                if isinstance(error, dict)
                else ""
            )
            or json.dumps(error)
            for error in errors
        )
    elif body is None:
        detail = f"non-JSON response: {res.text[:200]!r}"
    else:
        detail = json.dumps(body)[:200]
    raise DataCiteError(
        f"DataCite {action} failed (HTTP {res.status_code}): {detail}",
        status_code=res.status_code,
        errors=errors,
    )


def _get_subjects(base_meta):
    """DataCite `subjects` from the publication's `keywords`, normalized as for the landing page."""

    return [{"subject": keyword} for keyword in normalize_keywords(base_meta.get("keywords"))]


def _get_rights_list(base_meta, project_id):
    """DataCite `rightsList` from the stored license, using the same mapping as the landing page's `license` so
    they never disagree.

    An unset license (older publications, or portals that don't require one) just means no entry; the landing page
    then makes no Croissant claim. An unmapped label is logged and omitted rather than failing the mint, since
    Core-Portal is shared and other portals may offer labels this one doesn't know.
    """

    license_value = base_meta.get("license")
    if not license_value:
        return []
    license_url = resolve_license_url(license_value)
    if license_url is None:
        logger.error(
            f"Publication {project_id} has license {license_value!r}, which has no "
            "license-deed URL (projects/schema_models/license_urls.py or "
            "PORTAL_PUBLICATION_LICENSE_URLS) and isn't itself a URL, so it's left "
            f"out of DataCite's rightsList. Add a URL for {license_value!r} to "
            "PORTAL_PUBLICATION_LICENSE_URLS."
        )
        return []
    rights = {"rights": license_value, "rightsUri": license_url}
    # DataCite's recommended machine-readable id, when there's an SPDX one.
    spdx_id = resolve_license_spdx_id(license_value)
    if spdx_id:
        rights.update(
            rightsIdentifier=spdx_id,
            rightsIdentifierScheme="SPDX",
            schemeUri=SPDX_SCHEME_URI,
        )
    return [rights]


def _get_issued_date(base_meta):
    """The publication's "YYYY-MM-DD" issue date for DataCite `dates` (and `publicationYear`).

    publish_project writes it into the tree first: the stored first-publish date on a republish, else the published
    project's `created`. Parsed like the landing page's `datePublished`. Returns None if unusable rather than
    guessing today, which would overwrite an older DOI's real Issued date.
    """

    return get_publication_date(base_meta)


def get_datacite_url(project_id: str, version: int | None = None):
    """The landing-page URL a DOI resolves to: the version's system id under PORTAL_PUBLICATION_DATACITE_URL_PREFIX
    if that's absolute (DPMP's canonical URL; other portals unchanged), else the landing page path on
    VANITY_BASE_URL, since Celery tasks have no `request`.
    """

    prefix = settings.PORTAL_PUBLICATION_DATACITE_URL_PREFIX
    if get_configured_origin():
        workspace_id = get_published_workspace_id(project_id, version)
        return f"{prefix.rstrip('/')}/{settings.PORTAL_PROJECTS_PUBLISHED_SYSTEM_PREFIX}.{workspace_id}"

    origin = settings.VANITY_BASE_URL
    if not origin:
        raise ValueError(
            "Neither PORTAL_PUBLICATION_DATACITE_URL_PREFIX (as an absolute URL) "
            "nor VANITY_BASE_URL is configured -- refusing to mint a DataCite "
            "DOI without a real landing-page URL to register it against."
        )
    # A republish's DOI points at its canonical `vN` URL.
    return f"{origin}{get_landing_page_path(project_id, version)}"


def get_datacite_json(pub_graph: nx.DiGraph, project_id: str, version: int | None = None):
    """
    Generate datacite payload for a publishable entity. `pub_graph` is the
    output of either `get_publication_subtree` or `get_publication_full_tree`.

    `project_id` is the bare id (e.g. "PRJ-123"), passed because NODE_ROOT's `projectId` has already been rewritten
    to the published system id by publish. `version` is the republish counter; optional (omitted when None).
    """

    datacite_json = {}

    base_meta_node = "NODE_ROOT"

    base_meta = pub_graph.nodes[base_meta_node]["value"]

    author_attr = []

    # Whitespace-only counts as unset.
    institution = (base_meta.get("institution") or "").strip() or None

    for author in base_meta.get("authors", []):
        first_name = (author.get("first_name") or "").strip()
        last_name = (author.get("last_name") or "").strip()
        # DataCite 422s on an empty `name`, so nameless authors are left out, as on the landing page.
        if not (first_name or last_name):
            logger.warning(f"Publication {project_id} has an author with no name; leaving them out of `creators`.")
            continue
        creator = {
            # Required; "Family, Given" is DataCite's recommended form (as for citation_author).
            "name": ", ".join(part for part in (last_name, first_name) if part),
            "nameType": "Personal",
        }
        # Omitted when empty: unknown, not blank.
        if first_name:
            creator["givenName"] = first_name
        if last_name:
            creator["familyName"] = last_name
        # The publication-level `institution` (also the HostingInstitution contributor); omitted when unset since
        # DataCite rejects a null affiliation name.
        if institution:
            creator["affiliation"] = [{"name": institution}]

        # Normalized as for the landing page's `sameAs`; invalid values are left out.
        author_orcid_url = orcid_url(author.get("orcid_id"))
        if author_orcid_url:
            creator["nameIdentifiers"] = [
                {
                    "nameIdentifier": author_orcid_url,
                    "nameIdentifierScheme": "ORCID",
                    "schemeUri": ORCID_URL_PREFIX.rstrip("/"),
                }
            ]

        author_attr.append(creator)

    if institution:
        datacite_json["contributors"] = [
            {
                "contributorType": "HostingInstitution",
                "nameType": "Organizational",
                "name": institution,
            }
        ]
    datacite_json["creators"] = author_attr
    datacite_json["titles"] = [{"title": base_meta["title"]}]

    datacite_json["descriptions"] = [
        {
            "descriptionType": "Abstract",
            "description": base_meta["description"],
            # BCP-47 code, matching `language`.
            "lang": "en",
        }
    ]

    # With no finer category, DataCite's guidance is to repeat the general type.
    datacite_json["types"] = {"resourceTypeGeneral": "Dataset", "resourceType": "Dataset"}
    # DataCite 422s on a null/blank publisher, so fail here with the cause.
    publisher = get_publisher_name()
    if not publisher:
        raise ValueError(
            "PORTAL_PUBLICATION_PUBLISHER is unset or blank, and DataCite requires a publisher on every "
            f"DOI -- set it before minting or updating a DOI for {project_id}."
        )
    datacite_json["publisher"] = publisher

    # The year comes from the Issued date so they (and citeAs) agree; upsert_datacite_json drops it on update.
    # With no known date both are omitted, keeping DataCite's existing dates.
    issued_date = _get_issued_date(base_meta)
    if issued_date:
        datacite_json["publicationYear"] = int(issued_date[:4])
        datacite_json["dates"] = [{"date": issued_date, "dateType": "Issued"}]
    else:
        logger.warning(f"Publication {project_id} has no publication date; sending DataCite no Issued date.")

    datacite_json["subjects"] = _get_subjects(base_meta)
    datacite_json["rightsList"] = _get_rights_list(base_meta, project_id)
    if version is not None:
        datacite_json["version"] = str(version)

    # Where doi.org redirects.
    datacite_json["url"] = get_datacite_url(project_id, version)
    datacite_json["prefix"] = settings.PORTAL_PUBLICATION_DATACITE_SHOULDER
    # Sent on every create and update.
    datacite_json["schemaVersion"] = DATACITE_SCHEMA_VERSION

    # A BCP-47 / ISO 639-1 code, matching DC.language, citation_language and `inLanguage`.
    datacite_json["language"] = "en"

    datacite_json["identifiers"] = [
        {
            "identifierType": "Project ID",
            "identifier": base_meta["projectId"],
        }
    ]

    # DataCite 422s on an empty relatedIdentifier, so blank links are skipped.
    datacite_json["relatedIdentifiers"] = []
    for r_data in base_meta.get("relatedDatasets", []):
        link = (r_data.get("datasetLink") or "").strip()
        if {"datasetTitle", "datasetDescription"} <= r_data.keys() and link:
            datacite_json["relatedIdentifiers"].append(
                {"relationType": "References", "relatedIdentifier": link, "relatedIdentifierType": "URL"}
            )

    for r_data in base_meta.get("relatedSoftware", []):
        link = (r_data.get("softwareLink") or "").strip()
        if {"softwareTitle", "softwareDescription"} <= r_data.keys() and link:
            datacite_json["relatedIdentifiers"].append(
                {"relationType": "References", "relatedIdentifier": link, "relatedIdentifierType": "URL"}
            )

    relation_mapping = {
        "linked_dataset": "IsPartOf",
        "cited_by": "IsCitedBy",
        "context": "IsDocumentedBy",
    }

    for r_data in base_meta.get("relatedPublications", []):
        identifier = {"relationType": relation_mapping.get(r_data.get("publicationType"), "References")}
        # A bare DOI, as DataCite expects for type "DOI"; otherwise the link, or skip if neither.
        related_doi = normalize_doi(r_data.get("publicationDoi"))
        link = (r_data.get("publicationLink") or "").strip()
        if related_doi:
            identifier.update(relatedIdentifier=related_doi, relatedIdentifierType="DOI")
        elif link:
            identifier.update(relatedIdentifier=link, relatedIdentifierType="URL")
        else:
            continue
        datacite_json["relatedIdentifiers"].append(identifier)

    return datacite_json


# Relation types the portal sends; updates keep any other registered relation (e.g. a pre-portal IsReferencedBy).
_PORTAL_RELATION_TYPES = frozenset({"References", "IsPartOf", "IsCitedBy", "IsDocumentedBy"})


def get_registered_doi_attributes(doi: str) -> dict:
    """DataCite's current `attributes` for `doi` (authenticated, so drafts work). Raises DataCiteError on failure."""

    res = requests.get(
        f"{settings.DATACITE_URL.strip('/')}/dois/{doi}",
        # Affiliations as objects, as sent, not strings.
        params={"affiliation": "true"},
        auth=(settings.DATACITE_USER, settings.DATACITE_PASS),
        timeout=30,
    )
    return _check_datacite_response(res, f"read of {doi}")["data"]["attributes"]


def _creator_key(creator):
    return " ".join((creator.get("name") or "").casefold().split())


# Schema-invalid entries some pre-portal DOIs carry; sending one back would 422 the whole update, so they're dropped.
_INVALID_REGISTERED_ENTRY = {
    "contributors": lambda contributor: (
        not (contributor.get("contributorType") and (contributor.get("name") or "").strip())
    ),
    "relatedIdentifiers": lambda related: (
        not (
            (related.get("relatedIdentifier") or "").strip()
            and related.get("relatedIdentifierType")
            and related.get("relationType")
        )
    ),
}


def merge_registered_metadata(metadata: dict, registered: dict) -> dict:
    """Merge `metadata` (an update payload) with DataCite's registered copy, since DataCite replaces every list sent
    and older or externally edited DOIs carry metadata the portal doesn't collect.

    The portal wins for what it collects. Empty lists aren't sent; registered entries of kinds the portal never
    produces (schemed subjects, non-Abstract descriptions, typed titles, unsent contributor/date/relation types) are
    kept, as is the registered Issued date. A same-named creator keeps its registered ORCID if the portal has none,
    and its affiliation unless that's just the hosting institution. Schema-invalid registered entries are dropped,
    and any list that had one is sent so DataCite's copy is cleaned.
    """

    merged = dict(metadata)
    registered = dict(registered)
    invalid_fields = set()
    for field, is_invalid in _INVALID_REGISTERED_ENTRY.items():
        entries = registered.get(field) or []
        valid = [entry for entry in entries if not is_invalid(entry)]
        if len(valid) < len(entries):
            logger.warning(f"Dropping {len(entries) - len(valid)} invalid registered {field} entries from the update.")
            invalid_fields.add(field)
            registered[field] = valid

    def keep(field, kept):
        if merged.get(field):
            merged[field] = merged[field] + [entry for entry in registered.get(field) or [] if kept(entry)]
        elif field in invalid_fields:
            merged[field] = registered[field]
        else:
            merged.pop(field, None)

    keep("subjects", lambda subject: subject.get("subjectScheme"))
    keep("relatedIdentifiers", lambda related: related.get("relationType") not in _PORTAL_RELATION_TYPES)
    if not merged.get("rightsList"):
        merged.pop("rightsList", None)

    sent_contributor_types = {contributor.get("contributorType") for contributor in merged.get("contributors", [])}
    merged["contributors"] = merged.get("contributors", []) + [
        contributor
        for contributor in registered.get("contributors") or []
        if contributor.get("contributorType") not in sent_contributor_types
    ]
    registered_dates = registered.get("dates") or []
    keeps_issued = any(date.get("dateType") == "Issued" and date.get("date") for date in registered_dates)
    dates = [date for date in merged.get("dates", []) if not (keeps_issued and date.get("dateType") == "Issued")]
    sent_date_types = {date.get("dateType") for date in dates}
    merged["dates"] = dates + [date for date in registered_dates if date.get("dateType") not in sent_date_types]
    merged["descriptions"] = merged.get("descriptions", []) + [
        description
        for description in registered.get("descriptions") or []
        if description.get("descriptionType") != "Abstract"
    ]
    merged["titles"] = merged.get("titles", []) + [
        title for title in registered.get("titles") or [] if title.get("titleType")
    ]
    for field in ("contributors", "dates", "descriptions", "titles"):
        if not merged[field] and field not in invalid_fields:
            del merged[field]

    portal_affiliations = [
        [{"name": contributor.get("name")}]
        for contributor in registered.get("contributors") or []
        if contributor.get("contributorType") == "HostingInstitution"
    ]
    registered_creators = {_creator_key(creator): creator for creator in registered.get("creators") or []}
    creators = []
    for creator in merged.get("creators", []):
        match = registered_creators.get(_creator_key(creator))
        if match:
            creator = dict(creator)
            if match.get("nameIdentifiers") and not creator.get("nameIdentifiers"):
                creator["nameIdentifiers"] = match["nameIdentifiers"]
            affiliation = [{"name": entry.get("name")} for entry in match.get("affiliation") or []]
            if affiliation and affiliation not in portal_affiliations:
                creator["affiliation"] = match["affiliation"]
        creators.append(creator)
    if "creators" in merged:
        merged["creators"] = creators
    return merged


def upsert_datacite_json(datacite_json: dict, doi: str | None = None):
    """
    Create a draft DOI in datacite with the specified metadata. If a DOI is
    specified, the metadata for that DOI is updated instead, merged with DataCite's
    copy (merge_registered_metadata). Raises DataCiteError if rejected.
    """
    if doi:
        datacite_json.pop("publicationYear", None)
        datacite_json = merge_registered_metadata(datacite_json, get_registered_doi_attributes(doi))

    datacite_payload = {
        "data": {
            "type": "dois",
            "relationships": {"client": {"data": {"type": "clients", "id": settings.DATACITE_USER}}},
            "attributes": datacite_json,
        }
    }
    if not doi:
        res = requests.post(
            f"{settings.DATACITE_URL.strip('/')}/dois",
            auth=(settings.DATACITE_USER, settings.DATACITE_PASS),
            data=json.dumps(datacite_payload),
            headers={"Content-Type": "application/vnd.api+json"},
            timeout=30,
        )
    else:
        res = requests.put(
            f"{settings.DATACITE_URL.strip('/')}/dois/{doi}",
            auth=(settings.DATACITE_USER, settings.DATACITE_PASS),
            data=json.dumps(datacite_payload),
            headers={"Content-Type": "application/vnd.api+json"},
            timeout=30,
        )

    return _check_datacite_response(res, f"update of {doi}" if doi else "DOI creation")


def publish_datacite_doi(doi: str, url: str | None = None, metadata: dict | None = None):
    """
    Set a DOI's status to `Findable` in Datacite, and its URL to `url` if given.
    `metadata` is sent in the same request (merged, without publicationYear, as any
    update), so a republish's metadata and URL arrive together. Raises DataCiteError
    if rejected.
    """
    if metadata:
        metadata = merge_registered_metadata(metadata, get_registered_doi_attributes(doi))
    attributes = {**(metadata or {}), "event": "publish"}
    attributes.pop("publicationYear", None)
    if url:
        attributes["url"] = url
    payload = {"data": {"type": "dois", "attributes": attributes}}

    res = requests.put(
        f"{settings.DATACITE_URL.strip('/')}/dois/{doi}",
        auth=(settings.DATACITE_USER, settings.DATACITE_PASS),
        data=json.dumps(payload),
        headers={"Content-Type": "application/vnd.api+json"},
        timeout=30,
    )
    return _check_datacite_response(res, f"publish of {doi}")


def hide_datacite_doi(doi: str):
    """
    Remove a Datacite DOI from public consumption. Raises DataCiteError if rejected.
    """
    payload = {"data": {"type": "dois", "attributes": {"event": "hide"}}}

    res = requests.put(
        f"{settings.DATACITE_URL.strip('/')}/dois/{doi}",
        auth=(settings.DATACITE_USER, settings.DATACITE_PASS),
        data=json.dumps(payload),
        headers={"Content-Type": "application/vnd.api+json"},
        timeout=30,
    )
    return _check_datacite_response(res, f"hide of {doi}")


def get_doi_publication_date(doi: str) -> str:
    """Look up the publication date for a DOI"""
    res = requests.get(f"{settings.DATACITE_URL.strip('/')}/dois/{doi}", timeout=30)
    res.raise_for_status()
    return res.json()["data"]["attributes"]["created"]
