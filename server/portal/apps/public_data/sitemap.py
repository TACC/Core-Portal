"""The published-datasets XML sitemap served by SitemapView: which pages it lists, and the documents listing them."""

import logging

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

# The protocol's per-file URL limit (and sitemaps per index); beyond it, an index of numbered files is served.
SITEMAP_MAX_URLS = 50_000

_SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def build_sitemap_entries(request):
    """(escaped <loc>, <lastmod> or None) for the catalog page and each indexable publication."""

    entries = []
    if get_landing_namespace() == "publications":
        # No <lastmod>: withdrawals change it but aren't recorded.
        entries.append((escape(get_catalog_url(request)), None))

    publications = Publication.objects.filter(is_published=True, is_indexable=True).order_by("project_id")
    for pub in publications:
        try:
            get_citation_context(pub, request)
        except Exception:
            logger.exception(
                f"Sitemap omitted publication {pub.project_id}: its landing-page metadata failed "
                "to build, so the page renders noindex with no JSON-LD. Fix the publication's "
                "metadata to restore it to search."
            )
            continue
        loc = escape(get_landing_page_url(pub.project_id, pub.version, request))
        entries.append((loc, pub.last_updated or pub.created))
    return entries


def render_sitemap(request, entries, page=None):
    """Sitemap XML: one <urlset>, a <sitemapindex> past SITEMAP_MAX_URLS, or numbered file `page`. Http404 for a page
    out of range.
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
    """A <sitemapindex> of the numbered files, each with its newest entry's <lastmod>."""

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
