"""The published-datasets XML sitemap served by SitemapView: which pages it lists, and the documents listing them."""

import logging

from django.core.cache import cache
from django.utils.html import escape

from portal.apps.public_data.links import get_catalog_url, get_landing_page_url
from portal.apps.public_data.schema_org import get_citation_context
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_landing_namespace

logger = logging.getLogger(__name__)

# Sitemap entry cache lifetime; publishes and withdrawals appear within it.
SITEMAP_CACHE_SECONDS = 5 * 60

# Per-publication cache of whether metadata builds, so rebuilds only build changed ones.
METADATA_BUILDS_CACHE_SECONDS = 24 * 60 * 60

_SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def build_sitemap_entries(request):
    """(escaped <loc>, <lastmod> or None) for the catalog page and each indexable publication."""

    entries = []
    if get_landing_namespace() == "publications":
        # No <lastmod>: withdrawals change it but aren't recorded.
        entries.append((escape(get_catalog_url(request)), None))

    publications = list(
        Publication.objects.filter(is_published=True, is_indexable=True)
        .order_by("project_id")
        .only("project_id", "version", "created", "last_updated")
    )
    builds = _get_metadata_builds(publications, request)
    for pub in publications:
        if builds[pub.project_id]:
            loc = escape(get_landing_page_url(pub.project_id, pub.version, request))
            entries.append((loc, pub.last_updated or pub.created))
    return entries


def _metadata_builds_key(pub):
    stamp = (pub.last_updated or pub.created).timestamp()
    return f"public_data:metadata_builds:{pub.project_id}:{pub.version}:{stamp}"


def _get_metadata_builds(publications, request):
    """{project_id: whether metadata builds}, cached per publication; works uncached if the cache is down."""

    keys = {pub.project_id: _metadata_builds_key(pub) for pub in publications}
    try:
        cached = cache.get_many(list(keys.values()))
    except Exception:
        logger.warning("Sitemap metadata cache read failed; building every publication's metadata.", exc_info=True)
        cached = {}

    builds = {project_id: cached[key] for project_id, key in keys.items() if key in cached}
    uncached = [project_id for project_id in keys if project_id not in builds]
    built = {}
    for pub in Publication.objects.filter(project_id__in=uncached).order_by("project_id"):
        try:
            get_citation_context(pub, request)
            builds[pub.project_id] = True
        except Exception:
            logger.exception(
                f"Sitemap omitted publication {pub.project_id}: its landing-page metadata failed "
                "to build, so the page renders noindex with no JSON-LD. Fix the publication's "
                "metadata to restore it to search."
            )
            builds[pub.project_id] = False
        built[keys[pub.project_id]] = builds[pub.project_id]

    if built:
        try:
            cache.set_many(built, METADATA_BUILDS_CACHE_SECONDS)
        except Exception:
            logger.warning("Sitemap metadata cache write failed.", exc_info=True)
    # Withdrawn between the two queries: not listed.
    return {project_id: builds.get(project_id, False) for project_id in keys}


def render_sitemap(entries):
    """Sitemap XML: one <urlset> of `entries`."""

    urls = []
    for loc, lastmod in entries:
        lastmod_tag = f"\n    <lastmod>{lastmod.isoformat(timespec='seconds')}</lastmod>" if lastmod else ""
        urls.append(f"  <url>\n    <loc>{loc}</loc>{lastmod_tag}\n  </url>\n")
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="{_SITEMAP_NAMESPACE}">\n{"".join(urls)}</urlset>\n'
