"""The published-datasets XML sitemap (https://www.sitemaps.org/protocol.html) that SitemapView
(public_data/views.py) serves: which pages it lists, and the <urlset>/<sitemapindex> documents that
list them.
"""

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

# SitemapView's entries are cached for this long. A publish or withdrawal shows up in the sitemap
# within this window.
SITEMAP_CACHE_SECONDS = 5 * 60

# Whether a publication's metadata builds is cached for this long per version and last_updated, so a
# sitemap rebuild only builds the metadata of publications that changed. A settings change that fixes
# or breaks a publication's metadata (e.g. PORTAL_PUBLICATION_LICENSE_URLS) shows up within this window.
METADATA_BUILDS_CACHE_SECONDS = 24 * 60 * 60

# The sitemap protocol's limit on URLs in one sitemap file (and on sitemaps in one index). Past it,
# SitemapView serves a sitemap index pointing at numbered sitemap files of up to this many URLs each.
SITEMAP_MAX_URLS = 50_000

_SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def build_sitemap_entries(request):
    """Every listed page's (escaped <loc>, <lastmod> datetime or None) pair: the published-datasets
    catalog page first, when it's indexable (IndexView._is_catalog_page), then every listed
    publication in project_id order.

    Only publications whose landing page will actually be indexable are listed: published, not mid
    first publish, and with metadata that builds -- one whose get_citation_context fails renders as
    IndexView's generic noindex shell, so it's left out (and logged).
    """

    entries = []
    if get_landing_namespace() == "publications":
        # No <lastmod>: the catalog also changes when a dataset is withdrawn, which nothing records.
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
    """{project_id: whether its landing-page metadata builds} for `publications` (loaded with only
    the fields build_sitemap_entries needs). Cached per publication (METADATA_BUILDS_CACHE_SECONDS),
    so only the publications without a cached result are loaded in full and built -- and a failure
    is logged when it's built, not on every sitemap rebuild. Works uncached if the cache is down.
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
    # A publication withdrawn between the two queries isn't listed.
    return {project_id: builds.get(project_id, False) for project_id in keys}


def render_sitemap(request, entries, page=None):
    """The sitemap XML for `entries` (build_sitemap_entries' list): with no `page`, one <urlset>
    listing them all, or past SITEMAP_MAX_URLS a <sitemapindex> of numbered sitemap files; with a
    `page`, that numbered file's <urlset>. Raises Http404 for a page out of range, and for any page
    while there's no index to list them -- a sitemap-1.xml then would duplicate sitemap.xml.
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
    """A <sitemapindex> with one <sitemap> per numbered file. Each <lastmod> is the newest
    <lastmod> in that file, so a crawler only refetches the files that changed. More than
    SITEMAP_MAX_URLS files (2.5 billion publications) isn't handled.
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
