"""The published-datasets XML sitemap served by SitemapView: which pages it lists, and the documents listing them."""

import logging

from django.core.cache import cache
from django.http import Http404
from django.urls import reverse
from django.utils.html import escape

from portal.apps.public_data.links import get_catalog_url, get_landing_page_url, get_publication_origin
from portal.apps.public_data.schema_org import get_citation_context
from portal.apps.publications.models import Publication
from portal.apps.publications.utils import get_landing_namespace

logger = logging.getLogger(__name__)

# Sitemap entry cache lifetime; publishes and withdrawals appear within it.
SITEMAP_CACHE_SECONDS = 5 * 60

# Per-publication (version, last_updated) cache of whether metadata builds, so rebuilds only build changed ones.
# Settings changes affecting it (e.g. PORTAL_PUBLICATION_LICENSE_URLS) appear within this window.
METADATA_BUILDS_CACHE_SECONDS = 24 * 60 * 60

# The protocol's per-file URL limit (and sitemaps per index); beyond it, an index of numbered files is served.
SITEMAP_MAX_URLS = 50_000

_SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def build_sitemap_entries(request):
    """(escaped <loc>, <lastmod> or None) for each listed page: the catalog page first (if indexable), then each
    publication by project_id. Only publications that will be indexable are listed: published, not mid first
    publish, and with metadata that builds (failures render noindex, so are omitted and logged).
    """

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
    """{project_id: whether metadata builds} for `publications` (loaded with minimal fields). Cached per
    publication, so only uncached ones are fully loaded and built, and failures are logged once. Works uncached if
    the cache is down.
    """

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


def render_sitemap(request, entries, page=None):
    """Sitemap XML for `entries`: without `page`, one <urlset> or (past SITEMAP_MAX_URLS) a <sitemapindex>; with
    `page`, that file's <urlset>. Http404 for an out-of-range page, or any page when there's no index (it would
    duplicate sitemap.xml).
    """

    page_count = max(1, -(-len(entries) // SITEMAP_MAX_URLS))
    if page is None:
        if page_count == 1:
            return _render_urlset(entries)
        return _render_index(request, entries, page_count)
    if page_count > 1 and 1 <= page <= page_count:
        return _render_urlset(entries[(page - 1) * SITEMAP_MAX_URLS : page * SITEMAP_MAX_URLS])
    raise Http404(f"No sitemap page {page}; there are {page_count}.")


def _format_lastmod(lastmod):
    """A W3C datetime to the second, e.g. "2024-05-01T13:45:00+00:00"."""

    return lastmod.isoformat(timespec="seconds")


def _render_entry(tag, loc, lastmod):
    lastmod_tag = f"\n    <lastmod>{_format_lastmod(lastmod)}</lastmod>" if lastmod else ""
    return f"  <{tag}>\n    <loc>{loc}</loc>{lastmod_tag}\n  </{tag}>"


def _render_urlset(entries):
    return _render("urlset", [_render_entry("url", loc, lastmod) for loc, lastmod in entries])


def _render_index(request, entries, page_count):
    """A <sitemapindex> of the numbered files, each <lastmod> being its newest entry's so crawlers refetch only
    changed files. Over SITEMAP_MAX_URLS files isn't handled.
    """

    origin = get_publication_origin(request)
    sitemaps = []
    for page in range(1, page_count + 1):
        page_entries = entries[(page - 1) * SITEMAP_MAX_URLS : page * SITEMAP_MAX_URLS]
        loc = escape(f"{origin}{reverse('sitemap_page', kwargs={'page': page})}")
        lastmod = max((lastmod for _, lastmod in page_entries if lastmod), default=None)
        sitemaps.append(_render_entry("sitemap", loc, lastmod))
    return _render("sitemapindex", sitemaps)


def _render(root_tag, children):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<{root_tag} xmlns="{_SITEMAP_NAMESPACE}">\n'
        + "\n".join(children)
        + ("\n" if children else "")
        + f"</{root_tag}>\n"
    )
