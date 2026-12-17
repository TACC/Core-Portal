"""Past SITEMAP_MAX_URLS, sitemap.xml is a <sitemapindex> of numbered sitemap-<n>.xml files."""

from django.http import Http404
from django.urls import reverse
from django.utils.html import escape

from portal.apps.public_data.links import get_publication_origin
from portal.apps.public_data.sitemap import _SITEMAP_NAMESPACE, render_sitemap

# The protocol's per-file URL limit (and sitemaps per index). When merging this branch, put (-[0-9]+)? back into DPMP's
# cache-map sitemap pattern (Core-Portal-Deployments) so the numbered files are cached too.
SITEMAP_MAX_URLS = 50_000


def render_sitemap_page(request, entries, page=None):
    """sitemap.xml (one <urlset>, or a <sitemapindex> past SITEMAP_MAX_URLS) or numbered file `page`. Http404 for
    a page out of range.
    """

    page_count = max(1, -(-len(entries) // SITEMAP_MAX_URLS))
    if page is None:
        return render_sitemap(entries) if page_count == 1 else _render_index(request, entries, page_count)
    if page_count > 1 and 1 <= page <= page_count:
        return render_sitemap(_page_entries(entries, page))
    raise Http404(f"No sitemap page {page}; there are {page_count}.")


def _page_entries(entries, page):
    return entries[(page - 1) * SITEMAP_MAX_URLS : page * SITEMAP_MAX_URLS]


def _render_index(request, entries, page_count):
    """A <sitemapindex> of the numbered files, each with its newest entry's <lastmod>."""

    origin = get_publication_origin(request)
    sitemaps = []
    for page in range(1, page_count + 1):
        loc = escape(f"{origin}{reverse('sitemap_page', kwargs={'page': page})}")
        lastmod = max((lastmod for _, lastmod in _page_entries(entries, page) if lastmod), default=None)
        lastmod_tag = f"\n    <lastmod>{lastmod.isoformat(timespec='seconds')}</lastmod>" if lastmod else ""
        sitemaps.append(f"  <sitemap>\n    <loc>{loc}</loc>{lastmod_tag}\n  </sitemap>\n")
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="{_SITEMAP_NAMESPACE}">\n'
        f"{''.join(sitemaps)}</sitemapindex>\n"
    )
